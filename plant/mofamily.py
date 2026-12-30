"""S2K's MOs for one order, as the Scheduler sees them.

S2K keeps one MO per stage of an order, with consecutive numbers and the same quantity (or twice it when two stage
units make one finished part):

    312151-030  1MG4107HP  Stage 1, pleating        5000
    312152-030  2MG4107HP  Stage 2, end bands        5000
    312153-030  MG4107HP   packaging, the finished   5000

and gives a number a new revision each time units are posted (306556 → 306556-001 → …), with the quantity still to
make. Here:

* a revision updates the MO already on file (matched on the number without its revision): the revision, what S2K
  says is still to make and the due date. Its quantity, made count and schedule stay;
* the stage MOs of one order are merged into one order MO, the one the Scheduler shows: the finished part's MO when
  there is one. The others hang off it (MO.parent) and keep their own S2K number for the floor to post against. The
  order's stages are the stage MOs it has, and each stage makes what its own MO says (MO.stage_qty).
"""
import re

from django.db import transaction

from .models import MO, part_key
from .util import Catalog, default_ops

NUM = re.compile(r"(\d+)-(\d{1,4})")
PREFIX = {"1": "s1", "2": "eb"}
FAMILY = ("s1", "eb", "pk")
GAP = 3   # the stage MOs of one order have consecutive numbers


def split_number(number):
    """("306556", 5) for 306556-005; (number, 0) for one without a revision."""
    n = str(number or "").strip()
    m = NUM.fullmatch(n)
    return (m.group(1), int(m.group(2))) if m else (n, 0)


def stage_of(part):
    """The stage an S2K MO is for, from its part number: 1MG4062 Stage 1, 2MG4062 end bands, MG4062 packaging."""
    p = str(part or "").strip().upper()
    m = re.match(r"^(\d)(?=[A-Z])", p)
    if not m:
        return "pk"
    return PREFIX.get(m.group(1), "")


def _members(order):
    return [order, *order.stage_mos.all()]


def refresh_order(order, cat=None):
    """An order's stages and quantities from its stage MOs. Arts & Crafts and Glue Bead still come from the cost
    sheet (S2K has no MO for them). The order's own quantity is what Stage 1 makes (the pleater counts to it)."""
    members = _members(order)
    stages = {m.stage: m for m in members if m.stage in FAMILY}
    if not stages:
        return
    cat = cat or Catalog()
    item = (cat.matches(order.part) or [None])[0]
    cs = default_ops(item)
    own = (order.stage_qty or {}).get(order.stage, order.qty)   # the order's own MO quantity (its qty becomes Stage 1's)
    order.stage_qty = {st: (own if m.pk == order.pk else m.qty) for st, m in stages.items()}
    order.ops = {"s1": "s1" in stages, "eb": "eb" in stages, "ac": bool(cs.get("ac")) and "s1" in stages,
                 "gb": bool(cs.get("gb")) and "s1" in stages, "pk": "pk" in stages}
    order.qty = stages["s1"].qty if "s1" in stages else order.stage_qty[order.stage] if order.stage in order.stage_qty else order.qty
    order.save(update_fields=["stage_qty", "ops", "qty"])


def pick_filter(mo, pid):
    """Which filter an order is for, when the number it was ordered under is a base number several filters share
    (plant.specs.shared). `part` becomes that filter's own name in the library, with the stage digit kept (1AQ1251 →
    1AQ1251-Particulate), so every screen and record of the order means that one filter; `ordered_part` keeps S2K's
    number. A blank pid puts the order back as ordered. Past records aren't changed. Raises ValueError with the words."""
    from . import specs
    asked = mo.asked
    if not pid:
        mo.part, mo.ordered_part, mo.item_uid = asked, "", None
        mo.save(update_fields=["part", "ordered_part", "item_uid"])
        return None
    x = next((f for f in specs.shared(asked) if f.pid == pid), None)
    if not x:
        raise ValueError(f"{asked} isn't a base number of that filter any more. Reload the page and pick again.")
    if specs.find(x.part) != x:
        raise ValueError(f"{x.part} is also another filter's number, so it can't tell this one apart. Rename it in the 3D viewer first.")
    name = (asked[0] if asked[:1].isdigit() and part_key(asked) != asked.strip().upper() else "") + x.part
    if len(name) > 40:
        raise ValueError(f"{x.part} is too long for an order (40 characters). Shorten its name in the 3D viewer first.")
    row = next((it for k in specs.customers(x) for it in Catalog().matches(k)), None)   # its own cost sheet row, never the other version's
    mo.ordered_part, mo.part, mo.item_uid = asked, name.upper(), row["uid"] if row else None
    mo.save(update_fields=["part", "ordered_part", "item_uid"])
    return x


def pick_by_name(mo):
    """The filter an AQ number means when several share it (the owner's rule, Dec 29 2026): HEPA filters have HP at the
    end of their AQ number, so one without it is the Particulate filter. Picked only when exactly one of the filters
    sharing the number is Particulate; anything else is still asked. An order a planner picked a filter for keeps it.
    Returns the filter picked, or None."""
    from . import specs
    k = part_key(mo.asked)
    if mo.ordered_part or not k.startswith("AQ") or k.endswith("HP"):
        return None
    xs = [x for x in specs.shared(k) if "particulate" in f"{((x.data or {}).get('info') or {}).get('mtype') or ''} {x.part}".lower()]
    if len(xs) != 1:
        return None
    try:
        return pick_filter(mo, xs[0].pid)
    except ValueError:   # (its name can't tell it apart: the planner picks, and is told why)
        return None


def pick_open_by_name():
    """pick_by_name for every open order not running now. Returns how many got their filter."""
    from hmi.models import ShiftRun
    from . import specs
    if not specs.shared_all():
        return 0
    on = set(ShiftRun.objects.filter(active=True, mo__isnull=False).values_list("mo_id", flat=True))
    got = [m.number for m in MO.objects.filter(status="OPEN", ordered_part="", part__contains="AQ") if m.pk not in on and pick_by_name(m)]
    if got:
        from hmi import engine
        engine.audit(engine.Ctx(), f"AQ numbers without HP are Particulate: filter picked for {len(got)} order{'s' if len(got) != 1 else ''} "
                                   f"({', '.join(got[:20])}{'…' if len(got) > 20 else ''})")
    return len(got)


def _movable(order):
    """An order can hand over to its finished-part MO while nothing has been made or started on it."""
    from hmi.models import ShiftRun
    return order.produced == 0 and order.status == "OPEN" and not ShiftRun.objects.filter(active=True, mo=order).exists()


def _take_over(new, old):
    """The finished part's MO becomes the order: the board and the line queue move to it."""
    from scheduler.models import Job
    Job.objects.filter(mo=old).update(mo=new)
    for f in ("line", "seq", "plan_start", "plan_end", "plan_co", "item_uid", "pleats"):
        setattr(new, f, getattr(old, f))
    if old.ordered_part:   # the filter picked for the order goes with it
        new.ordered_part, new.part = new.asked, part_key(old.part)
    new.parent = None
    new.save()
    MO.objects.filter(parent=old).update(parent=new)
    old.qty = (old.stage_qty or {}).get(old.stage, old.qty)   # back to its own MO quantity
    old.parent, old.line, old.seq, old.plan_start, old.plan_end, old.stage_qty = new, None, 0, None, None, {}
    old.save(update_fields=["qty", "parent", "line", "seq", "plan_start", "plan_end", "stage_qty"])


def group(mo, cat=None):
    """Put a new stage MO with the rest of its order (the open stage MOs of the same part numbered next to it).
    Returns the order MO."""
    if mo.stage not in FAMILY or not mo.base.isdigit():
        return mo
    key, n = part_key(mo.asked), int(mo.base)
    order = None
    for c in MO.objects.filter(status="OPEN", stage__in=FAMILY).exclude(pk=mo.pk).select_related("parent"):
        if not c.base.isdigit() or abs(int(c.base) - n) > GAP or part_key(c.asked) != key:
            continue
        o = c.parent or c
        if any(x.stage == mo.stage for x in _members(o)):
            continue   # that order already has this stage: another order of the same part
        order = o
        break
    if not order:
        refresh_order(mo, cat)
        return mo
    if mo.stage == "pk" and order.stage != "pk" and _movable(order):
        _take_over(mo, order)
        order = mo
    else:
        mo.parent = order
        mo.save(update_fields=["parent"])
    refresh_order(order, cat)
    return order


@transaction.atomic
def classify_on_file():
    """Open MOs that were on file before orders went by stage (no `stage` yet): each takes the stage its part number
    says (stage_of: 1MG… Stage 1, 2MG… end bands, MG… the finished part, for packaging) and joins the rest of its
    order, by the rules a new MO follows (group). Run after every update and before every S2K pull or import; an MO
    it has classified is never looked at again.
    Only S2K's MOs: one from an S2K pull or an import, or numbered like one (306900-001). Not one typed in the
    Scheduler, made at the kiosk, or a Pending MO: those have the stages the planner gave them.
    Left as it stands: an MO with filters already made, running now, or with a run on the board. Its work was planned
    and counted under its present stages; it keeps them until it is closed. Returns (classified, left as they stand)."""
    from hmi.models import ShiftRun
    from scheduler.models import Job
    pick_open_by_name()
    todo = [m for m in MO.objects.filter(status="OPEN", stage="", parent__isnull=True).order_by("base", "id")
            if (m.source in ("s2k", "import") or NUM.fullmatch(m.number.strip())) and m.base.isdigit() and stage_of(m.part)]
    if not todo:
        return 0, 0
    busy = set(Job.objects.values_list("mo_id", flat=True)) | set(ShiftRun.objects.filter(active=True, mo__isnull=False).values_list("mo_id", flat=True))
    cat = Catalog()
    done = left = 0
    for mo in todo:
        if mo.produced or mo.pk in busy:
            left += 1
            continue
        mo.stage = stage_of(mo.part)
        mo.save(update_fields=["stage"])
        group(mo, cat)
        done += 1
    return done, left


@transaction.atomic
def upsert(rows, source="s2k", left=None):
    """Open MOs from S2K (or a spreadsheet of them): [{"mo", "item", "qty", "due", "pleats"?}]. New MOs are added
    and merged into their orders; a newer revision of one on file updates it. Returns (added, updated, skipped).
    `left`: a dict that gets the rows left out, by why: "bad" (words: no item, no usable quantity…), "closed" (numbers of MOs
    closed here) and "done" (numbers new to the suite with nothing left to make). Only "bad" is something to fix."""
    left = {} if left is None else left
    left.update(bad=[], closed=[], done=[])
    from hmi.engine import to_number, valid_date
    classify_on_file()   # (MOs from before orders went by stage: a new stage MO can then join them)
    cat = Catalog()
    added = updated = skipped = 0
    for r in rows or []:
        if not isinstance(r, dict) or not r.get("mo"):
            continue
        number, part, qty = str(r["mo"]).strip(), str(r.get("item") or r.get("part") or "").strip(), to_number(r.get("qty"))
        if not number or not part or len(number) > 40 or len(part) > 40 or qty is None or qty < 0:
            skipped += 1
            left["bad"].append(f"MO {number[:40] or '(blank)'}: " + ("no item number" if not part else "the MO number is too long" if len(number) > 40 else
                               "the item number is too long" if len(part) > 40 else f"the quantity is {str(r.get('qty'))[:20]}"
                               if str(r.get("qty") if r.get("qty") is not None else "").strip() else "no quantity"))
            continue
        base, rev = split_number(number)
        due = valid_date(str(r.get("due") or "")[:10] or None)
        mo = MO.objects.filter(base=base).order_by("-rev").first() or MO.objects.filter(number=number).first()
        if mo:
            if mo.status != "OPEN":
                skipped += 1   # closed here: S2K can't reopen or change it
                left["closed"].append(number)
                continue
            if rev < mo.rev:
                continue   # an older revision than the one on file
            fields = []
            if rev > mo.rev:   # MO.number stays as first seen (records name it); s2k_number shows the revision
                mo.rev = rev
                fields.append("rev")
            if mo.remaining != int(qty):
                mo.remaining = int(qty)
                fields.append("remaining")
            if due and due != mo.due:
                mo.due = due
                fields.append("due")
            if r.get("pleats") is not None and mo.pleats != r["pleats"]:
                mo.pleats = r["pleats"]
                fields.append("pleats")
            if fields:
                mo.save(update_fields=fields)
                updated += 1
            continue
        if qty < 1:
            skipped += 1
            left["done"].append(number)
            continue
        item = (cat.matches(part) or [None])[0]
        mo = MO.objects.create(number=number, part=part, qty=int(qty), remaining=int(qty), due=due, base=base, rev=rev,
                               stage=stage_of(part), ops=r.get("ops") or default_ops(item), pleats=r.get("pleats"), source=source)
        pick_by_name(mo)
        group(mo, cat)
        added += 1
    return added, updated, skipped


# ------------------------------------------------------------------ the number a machine's work goes by
# Records keep the order's number (MO.number, the finished part's MO), so everything made for one order adds up. What people see and post
# against is the S2K MO of the machine's own stage: 315522 (1MG3047) on a pleater, not 315523 (MG3047). End bands and foam glue beads
# post to the 2MG… MO (supervisor/s2k.py POSTS_TO).
STAGE_MO = {"gb": "eb"}


def find_mo(number):
    """The MO a number typed or kept on a record means, with or without its revision (None: not on file)."""
    n = re.sub(r"\s+", "", str(number or ""))
    if not n:
        return None
    return (MO.objects.filter(number=n).select_related("parent").first()
            or MO.objects.filter(base=split_number(n)[0]).select_related("parent").order_by("-rev").first())


def order_number(number):
    """The number records keep for an MO typed as any of its order's numbers; as typed when it isn't on file."""
    m = find_mo(number)
    return (m.parent or m).number if m else re.sub(r"\s+", "", str(number or ""))


def order_part(number, part):
    """The part records keep for a part typed as a stage's (1MG3047): the order's own when it's the same filter, else as typed."""
    m = find_mo(number)
    o = (m.parent or m) if m else None
    return o.part if o and part_key(part) in {part_key(o.part), part_key(o.asked)} else part


def shown(number, part, stage, known=None):
    """(MO number, part) as people see a record made on a machine of this stage: its stage's S2K MO when the order has one. A part that isn't
    the order's stays as recorded. `known`: a dict kept by a caller with many records."""
    known = {} if known is None else known
    if number not in known:
        m = find_mo(number)
        known[number] = m, _members(m.parent or m) if m else []
    m, family = known[number]
    if not m:
        return number, part
    o, st = m.parent or m, STAGE_MO.get(stage, stage) or "s1"
    x = next((y for y in family if y.stage == st), None)
    if not x:
        return (o.s2k_number if m.number == number else number), part
    return x.s2k_number, x.asked if not part or part_key(part) in {part_key(o.part), part_key(o.asked), part_key(x.part)} else part
