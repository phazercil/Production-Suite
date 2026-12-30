"""Corrections to past records (Supervisor › History builder, one page per shift log): shift logs, downtime, QC checks,
changeover pieces, MO runs and roll tags, and adding a stop, MO run, QC check or roll tag to a log by hand. Each change is an engine command (permission "Correct history"), and every field changed is kept in
HistoryEdit with who, when, the old and new value and why."""
from datetime import datetime, timedelta

from django.utils import timezone

from hmi import engine
from hmi.engine import Need, audit, cmd, fmt_t, need
from hmi.models import ChangeoverPiece, Downtime, MoRun, QCCheck, RollTag, ShiftRun
from plant.models import Person
from plant.util import local

from .models import HistoryEdit

PERM = "history.edit"
KINDS = {"log": ShiftRun, "downtime": Downtime, "qc": QCCheck, "co": ChangeoverPiece, "morun": MoRun, "roll": RollTag}
LABEL = {"log": "Shift log", "downtime": "Downtime", "qc": "QC check", "co": "Changeover", "morun": "MO run", "roll": "Roll tag"}


def parse_dt(v, what):
    v = str(v or "").strip()
    try:
        d = datetime.fromisoformat(v)
    except ValueError:
        raise Need(f"Pick the {what} date and time.")
    return timezone.make_aware(d) if timezone.is_naive(d) else d


def keep(v, old, what):
    """A date-time from the form (to the minute): the stored time, seconds and all, when the box wasn't changed."""
    if old is not None and str(v or "").strip() == local(old).strftime("%Y-%m-%dT%H:%M"):
        return old
    return parse_dt(v, what)


def show(v):
    if isinstance(v, datetime):
        return local(v).strftime("%m/%d/%Y %I:%M %p")
    if v is None:
        return ""
    return str(v)


def get(kind, pk):
    need(kind in KINDS, "Unknown record.")
    x = KINDS[kind].objects.filter(pk=pk).first()
    need(x, "That record is no longer on file.")
    return x


def log_of(kind, x):
    if kind == "log":
        return x
    return getattr(x, "shift", None)


def snap(kind, x):
    """What a record adds to the totals the reports, the MOs and the log keep (for follow)."""
    if kind == "qc":
        return {"mo": x.mo, "t": x.t, "scrap": x.scrap or 0, "shift": x.shift_id, "line": x.line}
    if kind == "morun":
        # a run put on a log from the paper log never added to its MO (supervisor/build.py), so changing it moves nothing
        paper = bool(x.pk) and HistoryEdit.objects.filter(kind="morun", obj_id=x.pk, field__startswith="Added from").exists()
        return {"mo": x.mo, "qty": x.qty or 0, "scrap": x.scrap or 0, "a": x.start_time, "b": x.end_time, "shift": x.shift_id, "line": x.line,
                "paper": paper}
    if kind == "downtime":
        return {"a": x.start_time, "b": x.end_time, "shift": x.shift_id, "line": x.line}
    return None


def follow(kind, old, new):
    """A record corrected, added or deleted: everything that adds it up follows, so the reports, the MO's totals and
    the log agree with it. old/new are snap()s (None when it's added / deleted).
    - QC check scrap: the MO's scrap, and the finished MO run the check is in (the reports read the runs' scrap).
    - MO run qty and scrap: the MO's produced and scrap; a qty change also scales the run's minute readings (what
      the reports add up) and moves the log's count by the same amount.
    - Downtime: minutes no longer in a stop count as running in the reports, minutes newly in one as stopped."""
    from django.db.models import F, Sum
    from django.db.models.functions import Greatest

    from hmi.models import PpmReading
    from plant.models import MO
    if kind == "qc":
        for s, sign in ((old, -1), (new, 1)):
            if s and s["scrap"] and s["mo"]:
                MO.objects.filter(number=s["mo"]).update(scrap=Greatest(F("scrap") + sign * s["scrap"], 0))
                MoRun.objects.filter(shift_id=s["shift"], mo=s["mo"], start_time__lt=s["t"], end_time__gte=s["t"]).update(
                    scrap=Greatest(F("scrap") + sign * s["scrap"], 0))
    elif kind == "morun":
        from hmi import stagework
        from plant.models import Machine
        for s, sign in ((old, -1), (new, 1)):
            if not (s and s["mo"]) or s.get("paper"):
                continue
            mos = MO.objects.filter(number=s["mo"])
            mos.update(scrap=Greatest(F("scrap") + sign * s["scrap"], 0))
            machine = Machine.objects.filter(name=s["line"]).first()
            for pk in mos.values_list("pk", flat=True):   # (a later-stage machine's go to its stage's progress, not the pleated count)
                stagework.add_made(machine, pk, sign * s["qty"])
        if old and new and new["qty"] != old["qty"] and new["shift"]:
            qs = PpmReading.objects.filter(shift_id=new["shift"], t__gt=new["a"], t__lte=new["b"])
            have = qs.aggregate(n=Sum("units"))["n"] or 0
            if have:
                scale_units(qs, max(0, have + new["qty"] - old["qty"]))
                ShiftRun.objects.filter(pk=new["shift"]).update(count=Greatest(F("count") + new["qty"] - old["qty"], 0))
    elif kind == "downtime":
        sid = (new or old)["shift"]
        if not sid:
            return
        if old:   # minutes it no longer covers, and no other stop does: running
            for r in PpmReading.objects.filter(shift_id=sid, t__gt=old["a"], t__lte=old["b"], run=False):
                if new and new["a"] < r.t <= new["b"]:
                    continue
                if not Downtime.objects.filter(shift_id=sid, start_time__lt=r.t, end_time__gte=r.t).exclude(
                        start_time=old["a"], end_time=old["b"]).exists():
                    PpmReading.objects.filter(pk=r.pk).update(run=True)
        if new:
            PpmReading.objects.filter(shift_id=sid, t__gt=new["a"], t__lte=new["b"]).update(run=False)


def scale_units(qs, count):
    """Scale minute readings' units to total count, keeping their shape (largest remainders first, so it's exact)."""
    rows = list(qs.filter(units__gt=0).only("id", "units"))
    total = sum(r.units for r in rows)
    if not rows or total == count:
        return
    if count == 0:
        for r in rows:
            r.units = 0
    else:
        exact = [(r, r.units * count / total) for r in rows]
        for r, e in exact:
            r.units = int(e)
        left = count - sum(r.units for r, _ in exact)
        for r, e in sorted(exact, key=lambda x: x[1] - int(x[1]), reverse=True)[:left]:
            r.units += 1
    from hmi.models import PpmReading
    PpmReading.objects.bulk_update(rows, ["units"], batch_size=500)


def match_readings(sh, count):
    """Scale a log's minute readings (what the reports, charts and hour-by-hour tables add up) so they total its
    corrected count, keeping their shape across the hours: zero clears them; otherwise each minute keeps its share
    (largest remainders first, so the total is exact). Returns the old total when it changed, else None."""
    from hmi.models import PpmReading
    if not sh.pk:
        return None
    qs = PpmReading.objects.filter(shift=sh)
    total = sum(qs.filter(units__gt=0).values_list("units", flat=True))
    if total == count or not total:
        return None   # (no readings to scale: nothing to show the count against)
    scale_units(qs, count)
    return total


def restat(sh):
    """A closed log's stored downtime and uptime follow its downtime entries after a correction."""
    if not sh or sh.active:
        return
    down = sum(d.minutes or 0 for d in Downtime.objects.filter(shift=sh))
    n = engine.shift_stats(sh)["mins"]
    sh.down_mins = down
    sh.uptime = max(0, min(100, round((n - down) / n * 100))) if n else None   # no minutes to count: shown as —
    sh.save(update_fields=["down_mins", "uptime"])


def note(ctx, kind, x, changes, why):
    line = getattr(x, "line", "") or ""
    for f, old, new in changes:
        HistoryEdit.objects.create(t=ctx.now, by=ctx.by, kind=kind, obj_id=x.pk, line=line, field=f, old=show(old), new=show(new), why=why)
    if changes:
        audit(ctx, f"Corrected {LABEL[kind].lower()} #{x.pk} on {line}: " + "; ".join(f"{f} {show(o) or '—'} → {show(n) or '—'}" for f, o, n in changes)
              + (f" ({why})" if why else ""))


def seen(x, known=None):
    """(MO number, part) of a record as people see them: the S2K MO of its machine's stage (plant.mofamily.shown). `known`: a dict kept by a
    page with many records."""
    from plant.models import Machine
    from plant.mofamily import shown
    known = {} if known is None else known
    k = ("stage of", x.line)
    if k not in known:
        known[k] = Machine.objects.filter(name=x.line).values_list("stage", flat=True).first() if x.line else ""
    return shown(x.mo, getattr(x, "item", "") or "", known[k] or "s1", known)


def mo_typed(v, old):
    """The MO number to keep for one typed as any of its order's numbers. Another number of the order it's on already isn't a change."""
    from plant.mofamily import order_number
    new = order_number(v)[:40]
    return old if old and new and new == order_number(old) else new


def item_typed(v, mo, old):
    """The part to keep, likewise: 1MG3047 is the order's MG3047, and the part it has already isn't a change."""
    from plant.models import part_key
    from plant.mofamily import order_part
    v = str(v or "").strip()[:40]
    return old if old and v and part_key(v) == part_key(old) else order_part(mo, v)


def setf(x, changes, attr, label, new):
    old = getattr(x, attr)
    same = (old or "") == (new or "") if isinstance(new, str) or new is None else old == new
    if not same:
        changes.append((label, old, new))
        setattr(x, attr, new)


# ------------------------------------------------------------------ the fields of each kind
def edit_downtime(x, p, ch):
    reason = str(p.get("reason") or "").strip()[:120]
    setf(x, ch, "reason", "Reason", reason or None)
    setf(x, ch, "notes", "Notes", str(p.get("notes") or "").strip())
    setf(x, ch, "mo", "MO", mo_typed(p.get("mo"), x.mo))
    a, b = keep(p.get("start"), x.start_time, "start"), keep(p.get("end"), x.end_time, "end")
    need(b >= a, "The end is before the start.")
    moved = (a, b) != (x.start_time, x.end_time)
    setf(x, ch, "start_time", "Start", a)
    setf(x, ch, "end_time", "End", b)
    if moved:   # (an untouched stop keeps its minutes as they were counted)
        setf(x, ch, "minutes", "Minutes", round((b - a).total_seconds() / 60))


def shift_names(current=""):
    """The shifts a record can be put on: the plant's shifts, No shift (between shifts), and the one it has now if
    that is an older name, so a pick from the list can't be mistyped."""
    from plant.models import Shift
    return list(dict.fromkeys([*Shift.objects.order_by("sort", "start").values_list("name", flat=True), engine.NO_SHIFT,
                               *([current] if current else [])]))


def pick_shift(x, p):
    v = str(p.get("shift_name") or "").strip()[:60]
    need(v in shift_names(x.shift_name), "Pick the shift from the list.")
    return v


def edit_log(x, p, ch):
    who = str(p.get("operator") or "").strip()[:120]
    if who != (x.user_name or ""):
        person = Person.objects.filter(name=who).first() if who else None
        ch.append(("Operator", x.user_name, who))
        x.user_name, x.person = who, person
    setf(x, ch, "shift_name", "Shift", pick_shift(x, p))
    try:
        count = int(float(p.get("count") or 0))
    except ValueError:
        raise Need("Type the units as a number.")
    need(count >= 0, "Units can't be below 0.")
    setf(x, ch, "count", "Units", count)
    was = match_readings(x, count)   # the reports add up the minute readings: they follow the corrected count
    if was is not None:
        ch.append(("Minute readings' total (reports)", was, count))
    a = keep(p.get("start"), x.start, "start")
    setf(x, ch, "start", "Start", a)
    if not x.active:
        b = keep(p.get("end"), x.end, "end")
        need(b > a, "The end is before the start.")
        need(b <= timezone.now(), "The end hasn't happened yet.")
        setf(x, ch, "end", "End", b)
        if "op_counter" in p:
            setf(x, ch, "op_counter", "Counter at End shift", whole(p.get("op_counter"), "counter at End shift", blank=True))
    setf(x, ch, "issues", "Start-of-shift issue", str(p.get("issues") or "").strip())
    setf(x, ch, "end_issues", "End-of-shift issue", str(p.get("end_issues") or "").strip())


def whole(v, what, blank=False):
    """A whole number of 0 or more from a form box (blank: None when `blank`, else 0)."""
    v = str(v if v is not None else "").strip().replace(",", "")
    if not v:
        return None if blank else 0
    try:
        n = float(v)
    except ValueError:
        raise Need(f"Type the {what} as a whole number.")
    need(n >= 0 and n == int(n), f"The {what} must be a whole number, 0 or more.")
    return int(n)


def edit_qc(x, p, ch):
    import re

    from hmi import qc
    from hmi.commands.floor import scrap_by
    from plant.models import part_key
    stage = x.shift.machine.stage if x.shift and x.shift.machine else ""
    items = qc.items_for_part(stage or "s1", x.item, vals=x.recorded())   # (as the form listed them)
    try:
        vals = qc.parse(items, p)
    except ValueError as e:
        raise Need(str(e))
    scrap_by(p, items, vals)   # scrap by reason, when the plant sorts scrap by reason
    vals["sizesAt"] = stage    # judged again now, against the sizes at its machine's stage (qc.check_spec)
    if "t" in p:
        setf(x, ch, "t", "Time", keep(p.get("t"), x.t, "check"))
    if "mo" in p:
        setf(x, ch, "mo", "MO", mo_typed(p.get("mo"), x.mo))
    item = re.sub(r"\s+", "", str(p.get("item") if p.get("item") is not None else x.item)).upper()[:40]
    need(item, "Enter the part (filter number) the check was for: it's judged against that part's drawing.")
    setf(x, ch, "item", "Part", item)
    engine.refresh_part(item, force=True)   # the drawing as it is now
    ok, fails = qc.judge(items, vals, {**engine.spec_for(part_key(item), stage), "item": item})
    old_vals = dict(x.values or {}) or {k: getattr(x, k) for k in ("len", "wid", "ph", "sbl", "sbr", "glue", "cut", "scrap")}
    for it in items:
        k = it["key"]
        if str(old_vals.get(k, "")) != str(vals.get(k, "")):
            ch.append((it["label"], old_vals.get(k, ""), vals.get(k, "")))
    if (old_vals.get("scrapBy") or {}) != (vals.get("scrapBy") or {}) and "scrapBy" in vals:
        ch.append(("Scrap by reason", ", ".join(f"{k} {v}" for k, v in (old_vals.get("scrapBy") or {}).items()),
                   ", ".join(f"{k} {v}" for k, v in vals["scrapBy"].items())))
    for k in ("len", "wid", "ph", "sbl", "sbr"):
        setattr(x, k, vals.get(k))
    x.glue, x.cut = vals.get("glue", ""), vals.get("cut", "")
    setf(x, ch, "scrap", "Scrap", int(vals.get("scrap") or 0))
    x.values, x.fails = vals, fails
    setf(x, ch, "passed", "Result", ok)
    review = str(p.get("review") or "")
    need(review in ("", "pending", "approved", "disapproved"), "Pick a review status.")
    if not ok and not review:
        review = "pending"
    setf(x, ch, "review", "Review", review)
    setf(x, ch, "by", "Checked by", str(p.get("by") or x.by).strip()[:120])
    setf(x, ch, "late_reason", "Late reason", str(p.get("late_reason") or "").strip())


def edit_co(x, p, ch):
    setf(x, ch, "by", "Who", str(p.get("by") or "").strip()[:120])
    setf(x, ch, "shift_name", "Shift", pick_shift(x, p))
    a, b = keep(p.get("start"), x.start, "start"), keep(p.get("end"), x.end, "end")
    need(b >= a, "The end is before the start.")
    moved = (a, b) != (x.start, x.end)
    setf(x, ch, "start", "Start", a)
    setf(x, ch, "end", "End", b)
    if moved:
        setf(x, ch, "minutes", "Minutes", round((b - a).total_seconds() / 60))
    setf(x, ch, "ended", "How it ended", str(p.get("ended") or "").strip()[:40])
    setf(x, ch, "note", "Note", str(p.get("note") or "").strip())


def edit_morun(x, p, ch):
    from .build import part_of
    was = x.mo
    mo = mo_typed(p.get("mo"), x.mo)
    setf(x, ch, "mo", "MO", mo)
    setf(x, ch, "item", "Item", item_typed(p.get("item"), mo, x.item if mo == was else "") or part_of(mo))
    from hmi import scrapby
    by, by_total = scrapby.from_post(p.get, "scrapBy", "")
    for f, lbl in (("qty", "Qty"), ("scrap", "Scrap")):
        if f == "scrap" and by is not None:
            continue   # by reason: below
        try:
            n = int(float(p.get(f) or 0))
        except ValueError:
            raise Need(f"Type the {lbl.lower()} as a number.")
        need(n >= 0, f"{lbl} can't be below 0.")
        setf(x, ch, f, lbl, n)
    if by is not None and by != {k: v for k, v in (scrapby.of_run(x) if x.pk else {}).items() if k in scrapby.reasons()}:
        old = scrapby.of_run(x) if x.pk else {}
        ch.append(("Scrap by reason", ", ".join(f"{k} {v}" for k, v in old.items()), ", ".join(f"{k} {v}" for k, v in by.items())))
        x.scrap_by = by   # kept with the run from now on (it replaces its QC checks' breakdown in the totals)
        setf(x, ch, "scrap", "Scrap", by_total)
    a, b = keep(p.get("start"), x.start_time, "start"), keep(p.get("end"), x.end_time, "end")
    need(b >= a, "The end is before the start.")
    setf(x, ch, "start_time", "Start", a)
    setf(x, ch, "end_time", "End", b)


def edit_roll(x, p, ch):
    roll = str(p.get("roll") or "").strip()[:80]
    need(roll, "Enter the roll number from the tag.")
    setf(x, ch, "roll", "Roll", roll)
    setf(x, ch, "mo", "MO", mo_typed(p.get("mo"), x.mo))
    for f, lbl, n in (("material", "Material", 120), ("lot", "Lot", 80), ("by", "Loaded by", 120)):
        setf(x, ch, f, lbl, str(p.get(f) or "").strip()[:n])
    setf(x, ch, "feet", "Feet", whole(p.get("feet"), "feet", blank=True))
    a = keep(p.get("t"), x.t, "loaded")
    setf(x, ch, "t", "Loaded", a)
    off = keep(p.get("off_t"), x.off_t, "taken off") if str(p.get("off_t") or "").strip() else None
    need(not off or off >= a, "It was taken off before it was loaded.")
    setf(x, ch, "off_t", "Taken off", off)


EDIT = {"downtime": edit_downtime, "log": edit_log, "qc": edit_qc, "co": edit_co, "morun": edit_morun, "roll": edit_roll}
NEW = ("downtime", "morun", "qc", "roll")   # what can be added to a log by hand


@cmd("histNew", PERM)
def hist_new(p, ctx):
    """Add a stop, MO run, QC check or roll tag to a shift log by hand (the operator missed it). It's kept in the
    history as added, with who, when and why, and the log's downtime and uptime follow."""
    kind = p.get("kind")
    need(kind in NEW, "That can't be added by hand.")
    sh = ShiftRun.objects.select_related("machine", "mo").filter(pk=p.get("shift")).first()
    need(sh, "That shift log is no longer on file.")
    base = {"shift": sh, "line": sh.line}
    mo = sh.mo.number if sh.mo else ""
    x = {"downtime": lambda: Downtime(**base, mo=mo, by=ctx.by, start_time=None, end_time=None, minutes=0),
         "morun": lambda: MoRun(**base, mo="", item="", start_time=None, end_time=None),
         "qc": lambda: QCCheck(**base, mo=mo, item=sh.mo.part if sh.mo else "", by=ctx.by, t=None, passed=True),
         "roll": lambda: RollTag(**base, mo=mo, roll="", by="", t=None)}[kind]()
    ch = []
    EDIT[kind](x, p, ch)
    when = x.t if kind in ("qc", "roll") else x.start_time
    need(when, "Pick the time.")
    end = sh.end or ctx.now
    need(sh.start - timedelta(minutes=1) <= when <= end, f"Pick a time inside this log: {fmt_t(sh.start)} – {fmt_t(end)}.")
    if kind == "morun":
        need(x.mo or x.item, "Enter the MO number (or the part).")
        clash = MoRun.objects.filter(line=sh.line, start_time__lt=x.end_time or end, end_time__gt=x.start_time).first()
        need(not clash, f"{sh.line} already has MO run {clash.mo} {clash.item} {fmt_t(clash.start_time)} – {fmt_t(clash.end_time)} in that "
                        "time (from the kiosk or the Machine operator log). Change that one instead of adding another, so it isn't counted "
                        "twice." if clash else "")
    x.save()
    follow(kind, None, snap(kind, x))
    why = str(p.get("why") or "").strip()
    HistoryEdit.objects.create(t=ctx.now, by=ctx.by, kind=kind, obj_id=x.pk, line=sh.line, field="Added", old="", new=summary(kind, x), why=why)
    audit(ctx, f"Added {LABEL[kind].lower()} #{x.pk} to {sh.line} log #{sh.pk} by hand: {summary(kind, x)}" + (f" ({why})" if why else ""))
    restat(sh)
    return {"msg": f"{LABEL[kind]} added.", "data": {"id": x.pk}}


@cmd("histEdit", PERM)
def hist_edit(p, ctx):
    kind = p.get("kind")
    x = get(kind, p.get("id"))
    before = snap(kind, x)
    ch = []
    EDIT[kind](x, p, ch)
    if not ch:
        return {"msg": "Nothing changed."}
    x.save()
    follow(kind, before, snap(kind, x))
    note(ctx, kind, x, ch, str(p.get("why") or "").strip())
    if kind == "log" and any(c[0] in ("Start", "End") for c in ch):
        from .build import planned_rebuild
        planned_rebuild(x)          # its planned time (for Grafana) follows the new start and end
    restat(log_of(kind, x))
    return {"msg": f"{LABEL[kind]} corrected: {len(ch)} change{'s' if len(ch) != 1 else ''}."}


@cmd("histDelete", PERM)
def hist_delete(p, ctx):
    kind = p.get("kind")
    x = get(kind, p.get("id"))
    need(not (kind == "log" and x.active), "That log is still running: end it at the kiosk first.")
    sh = log_of(kind, x)
    why = str(p.get("why") or "").strip()
    HistoryEdit.objects.create(t=ctx.now, by=ctx.by, kind=kind, obj_id=x.pk, line=getattr(x, "line", "") or "", field="Deleted",
                               old=summary(kind, x), new="", why=why)
    audit(ctx, f"Deleted {LABEL[kind].lower()} #{x.pk} on {getattr(x, 'line', '')}: {summary(kind, x)}" + (f" ({why})" if why else ""))
    cleared = 0
    if kind == "co":
        # the line really was stopped then, so the stops stay; they just weren't a changeover: their reason is
        # cleared for someone to give the right one (each change kept in that stop's history)
        for d in Downtime.objects.filter(line=x.line, reason="Changeover", start_time__lt=x.end, end_time__gt=x.start):
            HistoryEdit.objects.create(t=ctx.now, by=ctx.by, kind="downtime", obj_id=d.pk, line=d.line, field="Reason", old="Changeover", new="",
                                       why=f"changeover #{x.pk} deleted" + (f": {why}" if why else ""))
            d.reason = None
            d.save(update_fields=["reason"])
            cleared += 1
    follow(kind, snap(kind, x), None)
    x.delete()
    if kind != "log":
        restat(sh)
    return {"msg": f"{LABEL[kind]} deleted." + (f" {cleared} stop{'s' if cleared != 1 else ''} in its time had Changeover as the reason: "
                                                 "cleared, so the right reason can be given (Downtime › Not entered)." if cleared else "")}


@cmd("recipeRename", PERM)
def recipe_rename(p, ctx):
    """Correct a recipe name in the logs: the machine reported it under a wrong name for a while. Every minute one line
    recorded under the old name (between two times, when given) takes the right one; counts, times and MOs stay as they
    are. The old name, the minutes and the dates are kept in HistoryEdit. The machine itself isn't touched: while it
    still reports the old name, new minutes still get it. A shift running now that took the fix for a change of recipe
    gets the filters held since back on its MO."""
    from django.db.models import Count, Max, Min

    from hmi import stagework
    from hmi.models import PpmReading
    from plant.models import Machine
    line, old, new = (str(p.get(k) or "").strip() for k in ("line", "old", "new"))
    m = Machine.objects.filter(name=line).first()
    need(m, "Pick the line.")
    need(old, "Pick the recipe name that's wrong.")
    need(new, "Enter the right recipe name.")
    need(len(new) <= 80, "A recipe name can be up to 80 characters.")
    need(new != old, "That's the name it already has.")
    qs = PpmReading.objects.filter(line=line, recipe=old)
    if str(p.get("from") or "").strip():
        qs = qs.filter(t__gte=parse_dt(p["from"], "from"))
    if str(p.get("to") or "").strip():
        qs = qs.filter(t__lte=parse_dt(p["to"], "to"))
    was = qs.aggregate(n=Count("id"), a=Min("t"), b=Max("t"))
    need(was["n"], f"{line} has nothing recorded under {old} in that time.")
    qs.update(recipe=new)
    back = 0
    sh = ShiftRun.objects.select_for_update().filter(active=True, line=line).first()
    rx = dict((sh.rx if sh else None) or {})
    if rx.get("recipe") == old:
        rx["recipe"] = new
        if rx.get("off") and rx.get("to") == new and not rx.get("ink") and sh.mo_id:
            back = int(rx.get("held") or 0)
            stagework.add_made(sh.machine, sh.mo_id, back)
            sh.mo_count += back
            rx = {"mo": sh.mo_id, "recipe": new}
        sh.rx = rx
        sh.save(update_fields=["rx", "mo_count"])
    span = " – ".join(f"{local(t):%m/%d/%Y} {fmt_t(t)}" for t in (was["a"], was["b"]))
    HistoryEdit.objects.create(t=ctx.now, by=ctx.by, kind="recipe", obj_id=m.pk, line=line, field="Recipe name", old=old,
                               new=f"{new} ({was['n']:,} minutes, {span})", why=str(p.get("why") or "").strip())
    audit(ctx, f"{line}: recipe {old} renamed to {new} in the logs, {was['n']:,} minutes, {span}")
    now_on = PpmReading.objects.filter(line=line).exclude(recipe="").order_by("-t").values_list("recipe", "t").first()
    still = not qs.exists() and now_on and now_on[0] == new and was["b"] > ctx.now - timedelta(minutes=5)
    return {"msg": f"{was['n']:,} minutes on {line} now say {new} instead of {old}."
                   + (f" {back:,} filters held as a recipe change went back to the MO." if back else "")
                   + (f" {line} was still running it a moment ago: fix the name on the machine too, or new minutes get {old} again." if still else "")}


@cmd("runMove", PERM)
def run_move(p, ctx):
    """Move part of an MO run to another MO (two orders on one recipe, or a changeover nobody pressed): the filters made
    last, by how many, or from a time on. The run is cut there: this MO keeps what was made before, a new run for the
    other MO starts at the cut, and both MOs' made counts follow. The machine's minute readings don't change. Scrap, QC
    checks, stops and roll tags stay as they are."""
    from hmi import stagework
    from hmi.models import PpmReading
    from plant.models import MO, Machine
    x = MoRun.objects.select_for_update().filter(pk=p.get("id")).first()
    need(x, "That record is no longer on file.")
    from plant.mofamily import find_mo
    m = find_mo(p.get("mo"))
    need(m, f"MO {p.get('mo') or ''} isn't on file. Check the number.")
    m = m.parent or m
    now_on = find_mo(x.mo)
    need(m.number != x.mo and (not now_on or (now_on.parent or now_on).pk != m.pk), "That's the MO this run is already on.")
    n = whole(p.get("qty"), "how many to move", blank=True)
    at = parse_dt(p.get("at"), "changed over") if str(p.get("at") or "").strip() else None
    need(n or at, "Enter how many to move, or the time it changed over.")
    need(not at or x.start_time < at < x.end_time, f"Pick a time inside this run: {fmt_t(x.start_time)} – {fmt_t(x.end_time)}.")
    rows = list(PpmReading.objects.filter(line=x.line, t__gt=x.start_time, t__lte=x.end_time).order_by("t").values_list("t", "units"))
    if not n:
        n = sum(u or 0 for t, u in rows if t > at)
        need(n, f"The machine counted nothing after {fmt_t(at)}. Enter how many to move.")
    need(n < x.qty, f"This run has {x.qty:,}, so {n:,} would be all of it. To move the whole run, change its MO instead.")
    if not at:   # the minute the machine's count reached what stays
        left, got = sum(u or 0 for _, u in rows) - n, 0
        for t, u in rows:
            got += u or 0
            if got >= left > 0:
                at = t
                break
        need(at and at < x.end_time, "The machine's count for this run can't tell when that was. Enter the time it changed over too.")
    paper, old_end, old_qty = snap("morun", x)["paper"], x.end_time, x.qty
    y = MoRun.objects.create(shift=x.shift, line=x.line, mo=m.number, item=m.part, qty=n, start_time=at, end_time=old_end)
    x.qty, x.end_time = old_qty - n, at
    x.save(update_fields=["qty", "end_time"])
    why = str(p.get("why") or "").strip()
    if paper:   # a run from the paper log never added to its MO's count, so neither does the part moved
        HistoryEdit.objects.create(t=ctx.now, by=ctx.by, kind="morun", obj_id=y.pk, line=y.line, field="Added from paper log", old="", new="", why=why)
    else:
        machine = Machine.objects.filter(name=x.line).first()
        old = MO.objects.filter(number=x.mo).first()
        if old:
            stagework.add_made(machine, old.pk, -n)
        stagework.add_made(machine, m.pk, n)
    note(ctx, "morun", x, [("Qty", old_qty, x.qty), ("End", old_end, at), ("Moved to MO " + m.number, None, n)], why)
    HistoryEdit.objects.create(t=ctx.now, by=ctx.by, kind="morun", obj_id=y.pk, line=y.line, field=f"Moved from MO {x.mo}"[:60], old="",
                               new=summary("morun", y), why=why)
    engine.refresh_schedule("filters moved to another MO")
    return {"msg": f"Moved {n:,} from MO {seen(x)[0]} to MO {seen(y)[0]}, from {fmt_t(at)} on.", "data": {"id": y.pk}}


@cmd("downSplit", PERM)
def down_split(p, ctx):
    """Split a downtime entry in two at a time (e.g. a stop left open overnight): each part gets its own reason."""
    x = get("downtime", p.get("id"))
    at = parse_dt(p.get("at"), "split")
    need(x.start_time < at < x.end_time, "Pick a time between the stop's start and end.")
    old_end = x.end_time
    x.end_time = at
    x.minutes = round((at - x.start_time).total_seconds() / 60)
    x.save()
    y = Downtime.objects.create(shift=x.shift, line=x.line, mo=x.mo, start_time=at, end_time=old_end,
                                minutes=round((old_end - at).total_seconds() / 60), reason=x.reason, notes=x.notes, by=x.by)
    why = str(p.get("why") or "").strip()
    note(ctx, "downtime", x, [("Split at", None, at), ("End", old_end, at)], why)
    HistoryEdit.objects.create(t=ctx.now, by=ctx.by, kind="downtime", obj_id=y.pk, line=y.line, field="Split from",
                               old=f"#{x.pk}", new=f"{fmt_t(at)} – {fmt_t(old_end)}", why=why)
    restat(x.shift)
    return {"msg": f"Split into {x.minutes} and {y.minutes} min.", "data": {"id": y.pk}}


def summary(kind, x):
    if kind == "downtime":
        return f"{show(x.start_time)} – {show(x.end_time)}, {x.minutes} min, {x.reason or 'no reason'}"
    if kind == "log":
        return f"{x.shift_name} {x.user_name or 'nobody'} {show(x.start)} – {show(x.end)}, {x.count} units"
    if kind == "qc":
        return f"{show(x.t)} {x.mo} {x.item} by {x.by}, {'pass' if x.passed else 'fail'}"
    if kind == "co":
        return f"{x.by or 'nobody'} {show(x.start)} – {show(x.end)}, {x.minutes} min"
    if kind == "roll":
        return f"Roll {x.roll} {x.material} lot {x.lot or '—'} loaded {show(x.t)}" + (f", off {show(x.off_t)}" if x.off_t else "")
    no, part = seen(x)
    return f"MO {no} {part} {x.qty} pcs {show(x.start_time)} – {show(x.end_time)}"
