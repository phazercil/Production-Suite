"""Maintenance › Error log: the error codes the machines reported, how often and where, and the replies saying what
was found and how it was fixed. A code that comes back shows those fixes as the suggestion for fixing it."""
from datetime import timedelta

from hmi.models import ErrorFix, MachineError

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
    qs = MachineError.objects.filter(start__gte=now - timedelta(days=days)).exclude(source="rate").order_by("-start", "-id")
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
    """One row per code in the period: times, lines, last seen, minutes showing, still showing now, replies on file."""
    qs = MachineError.objects.filter(start__gte=now - timedelta(days=days)).exclude(source="rate")
    if machine:
        qs = qs.filter(line=machine)
    rows = {}
    for e in qs.order_by("start"):
        k = key(e)
        r = rows.setdefault(k, {"code": k, "text": "", "n": 0, "lines": set(), "last": None, "mins": 0.0, "now": []})
        r["n"] += 1
        r["lines"].add(e.line)
        r["last"] = e.start
        r["text"] = e.text or r["text"]
        r["mins"] += _mins(e, now)
        if e.end is None:
            r["now"].append(e.line)
    fixes = {}
    for f in ErrorFix.objects.filter(code__in=list(rows)).values_list("code", flat=True):
        fixes[f] = fixes.get(f, 0) + 1
    q = (q or "").strip().lower()
    out = []
    for r in rows.values():
        if q and q not in r["code"].lower() and q not in r["text"].lower():
            continue
        out.append({**r, "lines": sorted(r["lines"]), "mins": round(r["mins"]), "fixes": fixes.get(r["code"], 0)})
    out.sort(key=lambda r: (not r["now"], -r["n"], r["code"]))
    return out


def detail(code, now, days=30, machine=""):
    """Every time the code showed in the period (newest first) and every reply on file for it (newest first)."""
    qs = MachineError.objects.filter(start__gte=now - timedelta(days=days)).exclude(source="rate").order_by("-start")
    if machine:
        qs = qs.filter(line=machine)
    seen = [{"e": e, "mins": round(_mins(e, now)), "fixes": list(e.fixes.all())} for e in qs[:2000] if key(e) == code][:200]
    return {"code": code, "seen": seen, "fixes": list(ErrorFix.objects.filter(code=code).select_related("error")),
            "text": next((x["e"].text for x in seen if x["e"].text), ""),
            "lines": sorted({x["e"].line for x in seen})}


def suggestion(code):
    """The latest reply for a code: what was found and how it was fixed (None if nobody has replied yet)."""
    return ErrorFix.objects.filter(code=code).first()
