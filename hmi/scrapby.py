"""Scrap by reason (Quality › QC checks › Scrap reasons).

Operators sort scrap by reason on their 30-minute QC checks on the kiosk; each check keeps its breakdown
(QCCheck.values["scrapBy"]). A finished MO run's breakdown is the one entered with it in the History builder
(MoRun.scrap_by: the Machine operator log, from the paper log, or a correction), and otherwise the total of its QC
checks' breakdowns. One owner each time: a run with its own breakdown replaces its QC checks' in the totals, so scrap
is never counted twice."""
from collections import Counter

from .engine import config, need, to_number


def reasons():
    """The plant's scrap reasons, in order ([] when scrap isn't sorted by reason)."""
    return list(config().get("scrapReasons") or [])


def from_post(get, prefix, label):
    """A breakdown typed in boxes named prefix0, prefix1… (one per reason): ({reason: n}, total), or (None, None) when no
    box was posted. Blank and 0 are none; anything else must be a whole number."""
    rs = reasons()
    if not rs or not any(get(f"{prefix}{i}") is not None for i in range(len(rs))):
        return None, None
    by = {}
    for i, r in enumerate(rs):
        raw = str(get(f"{prefix}{i}") or "").strip()
        if raw in ("", "0"):
            continue
        n = to_number(raw)
        need(n is not None and n >= 0 and n == int(n) and n <= 1_000_000, f"{label} scrap for {r}: enter a whole number (0 for none).")
        by[r] = int(n)
    return by, sum(by.values())


def of_checks(checks):
    """The scrap-by-reason total of these QC checks; scrap a check gave no reason for is "No reason given"."""
    out = Counter()
    for vals, n in checks.values_list("values", "scrap"):
        by = (vals or {}).get("scrapBy") or {}
        for k, v in by.items():
            out[k] += int(v or 0)
        rest = (n or 0) - sum(int(v or 0) for v in by.values())
        if rest > 0:
            out["No reason given"] += rest
    return out


def run_checks(run):
    """The QC checks made during this MO run on its log."""
    from .models import QCCheck
    return QCCheck.objects.filter(shift_id=run.shift_id, mo=run.mo, t__gte=run.start_time, t__lte=run.end_time) if run.shift_id else QCCheck.objects.none()


def of_run(run):
    """A finished run's breakdown: its own (entered in the History builder), else its QC checks' ({reason: n})."""
    if run.scrap_by:
        return dict(run.scrap_by)
    return dict(of_checks(run_checks(run).filter(scrap__gt=0)))


def total(checks, runs):
    """Scrap by reason for a report: the QC checks', except those of runs with their own breakdown, plus those runs'."""
    own = [r for r in runs if r.scrap_by]
    out = of_checks(checks.filter(scrap__gt=0))
    for r in own:
        for k, v in of_checks(run_checks(r).filter(scrap__gt=0, pk__in=checks.values("pk"))).items():
            out[k] -= v
        for k, v in r.scrap_by.items():
            out[k] += int(v or 0)
    return Counter({k: v for k, v in out.items() if v > 0})
