"""Maintenance › Error log: the error codes the machines reported, how often and where, and the replies saying what
was found and how it was fixed. A code that comes back shows those fixes as the suggestion for fixing it."""
from datetime import timedelta

from plant.oldrecords import since
from hmi.machineerrors import HIDDEN, hide_off, off_codes
from hmi.engine import Need, audit, cmd, need
from hmi.models import ErrorFix, MachineError
from plant.models import Machine

DAYS = (7, 30, 90, 365)


def key(e):
    """What groups an error: its code, or its text when the machine sent no code. Periods in alarm and of a belt
    line's gap out of range (hmi/alarms.py, hmi/belt.py) group under their own names."""
    if e.source == "alarm":
        return "In alarm"
    if e.source == "gap":
        return "Gap out of range"
    if e.source == "setup":   # a setup check that didn't match (hmi/setupchecks.py): its name
        return "Setup: " + e.code.split("|", 1)[-1]
    return (e.code or "").strip() or (e.text or "").strip()[:80] or "(no code)"


def in_order(now, days=30, machine="", q=""):
    """The log in time order, newest first: every alarm and error with its line, code, description and how long."""
    qs = hide_off(MachineError.objects.filter(start__gte=since(now - timedelta(days=days))).exclude(source__in=HIDDEN)).order_by("-start", "-id")
    if machine:
        qs = qs.filter(line=machine)
    q = (q or "").strip().lower()
    out = []
    for e in qs[:3000]:
        k = key(e)
        if q and q not in k.lower() and q not in (e.text or "").lower():
            continue
        out.append({"e": e, "key": k, "mins": round(_mins(e, now)) if e.source != "log" else None,
                    "text": "" if e.source == "alarm" else e.text})
        if len(out) >= 500:
            break
    return out


def _mins(e, now):
    return max(0.0, ((e.end or now) - e.start).total_seconds() / 60)


def codes(now, days=30, machine="", q=""):
    """One row per line and code in the period (the same code can mean something else on another line): times, last seen,
    minutes showing, still showing now, replies on file for it (that line's, and those for no one line)."""
    qs = hide_off(MachineError.objects.filter(start__gte=since(now - timedelta(days=days))).exclude(source__in=HIDDEN))
    if machine:
        qs = qs.filter(line=machine)
    rows = {}
    for e in qs.order_by("start"):
        k = key(e)
        r = rows.setdefault((e.line, k), {"code": k, "line": e.line, "text": "", "n": 0, "lines": set(), "last": None, "mins": 0.0, "now": []})
        r["n"] += 1
        r["lines"].add(e.line)
        r["last"] = e.start
        r["text"] = e.text or r["text"]
        r["mins"] += _mins(e, now)
        if e.end is None:
            r["now"].append(e.line)
    fixes = {}
    for f in ErrorFix.objects.filter(code__in={k for _, k in rows}).values_list("line", "code"):
        fixes[f] = fixes.get(f, 0) + 1
    q = (q or "").strip().lower()
    out = []
    for r in rows.values():
        if q and q not in r["code"].lower() and q not in r["text"].lower():
            continue
        out.append({**r, "lines": sorted(r["lines"]), "mins": round(r["mins"]), "fixes": fixes.get((r["line"], r["code"]), 0) + fixes.get(("", r["code"]), 0)})
    out.sort(key=lambda r: (not r["now"], -r["n"], r["code"], r["line"]))
    return out


def detail(code, now, days=30, machine=""):
    """Every time the code showed in the period (newest first) and every reply on file for it (newest first). machine: on
    that line only; replies about the same code on other lines are kept apart ("other"): it can mean something else there."""
    replies = list(ErrorFix.objects.filter(code=code).select_related("error"))
    mine = [f for f in replies if not machine or f.line in ("", machine)]
    qs = MachineError.objects.filter(start__gte=since(now - timedelta(days=days))).exclude(source__in=HIDDEN).order_by("-start")
    if machine:
        qs = qs.filter(line=machine)
    seen = [{"e": e, "mins": round(_mins(e, now)), "fixes": list(e.fixes.all())} for e in qs[:2000] if key(e) == code][:200]
    return {"code": code, "seen": seen, "line": machine, "fixes": mine, "other": [f for f in replies if f not in mine],
            "text": next((x["e"].text for x in seen if x["e"].text), ""),
            "lines": sorted({x["e"].line for x in seen})}


def suggestion(code, line=""):
    """The latest reply for a code on a line, or for no one line: what was found and how it was fixed (None if nobody
    has replied yet). Never another line's: the same code can mean something else there."""
    qs = ErrorFix.objects.filter(code=code)
    return (qs.filter(line__in=("", line)) if line else qs).first()


def master(machine=""):
    """Every code each machine has reported, ever, as they come in: {line: [{"code", "text", "n", "first", "last",
    "off"}]}, most recent first. Off: switched off (still recorded; not on downtime or any screen)."""
    from django.db.models import Count, Max, Min, Q
    qs = MachineError.objects.filter(source__in=("feed", "log", "db")).exclude(code="")
    if machine:
        qs = qs.filter(line=machine)
    off = off_codes()
    out = {}
    rows = list(qs.values("line", "code").annotate(n=Count("id"), first=Min("start"), last=Max("start"), said=Max("id", filter=~Q(text=""))).order_by("line", "-last"))
    words = dict(MachineError.objects.filter(pk__in=[r["said"] for r in rows if r["said"]]).values_list("pk", "text"))   # as last described
    for r in rows:
        out.setdefault(r["line"], []).append({**r, "text": words.get(r["said"], ""), "off": r["code"] in off.get(r["line"], [])})
    return out


# ------------------------------------------------------------------ parts that fix a code
def parts_for(code, line=""):
    """The parts that fix a code on this machine: the ones for that machine, and the ones for any machine (a machine's
    own wins when both list the same part). [{"p", "item", "inStock", "enough"}]."""
    from .models import ErrorPart
    rows = {}
    for x in ErrorPart.objects.filter(code=code).select_related("item").order_by("line"):
        if x.line and line and x.line != line:
            continue
        if x.item_id not in rows or x.line:
            rows[x.item_id] = x
    return [{"p": x, "item": x.item, "inStock": x.item.qty, "enough": x.item.qty >= x.qty} for x in rows.values()]


def parts_now(line, codes):
    """For the kiosk: each code the machine shows now that has parts: [{"code", "parts"}]."""
    out = []
    for c in dict.fromkeys(str(c).strip() for c in codes if str(c).strip()):
        ps = parts_for(c, line)
        if ps:
            out.append({"code": c, "parts": ps})
    return out


@cmd("errorPartSet", "tickets.work")
def error_part_set(p, ctx):
    """Add a part that fixes a code (or change how many / the note of one already listed)."""
    from .models import ErrorPart, InventoryItem
    code = str(p.get("code") or "").strip()[:80]
    need(code, "Pick the error code.")
    item = InventoryItem.objects.filter(pk=p.get("item") or 0).first()
    need(item, "Pick the part from the parts list (Maintenance › Parts).")
    line = str(p.get("line") or "").strip()[:60]
    need(not line or Machine.objects.filter(name=line).exists(), "Pick the machine, or Any machine.")
    try:
        qty = float(str(p.get("qty") or "1").replace(",", "."))
    except ValueError:
        raise Need("How many: a number.")
    need(0 < qty <= 10000, "How many: a number above 0.")
    x, made = ErrorPart.objects.get_or_create(code=code, line=line, item=item, defaults={"qty": qty, "by": ctx.by, "t": ctx.now})
    x.qty, x.note = qty, str(p.get("note") or "").strip()[:200]
    x.by, x.t = ctx.by, ctx.now
    x.save()
    audit(ctx, f"Error log: {'listed' if made else 'changed'} {qty:g} × {item.name} for code {code}" + (f" on {line}" if line else " on any machine"))
    return {"msg": f"{item.name} {'listed' if made else 'changed'} for {code}."}


@cmd("errorPartRemove", "tickets.work")
def error_part_remove(p, ctx):
    from .models import ErrorPart
    x = ErrorPart.objects.filter(pk=p.get("id") or 0).select_related("item").first()
    need(x, "That part is no longer listed for the code.")
    audit(ctx, f"Error log: took {x.item.name} off code {x.code}" + (f" on {x.line}" if x.line else ""))
    x.delete()
    return {"msg": f"{x.item.name} taken off {x.code}."}
