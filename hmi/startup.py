"""Running during start-up. Start-up is planned time at the top of a shift (Plant Calendar), so a stop in it isn't
downtime; but a line that runs in it is making filters, so those minutes count towards the filters goal as normal,
and how many minutes of start-up each line ran is reported (shift report, Reports)."""
from django.db.models import Exists, OuterRef, Q

from .models import PlannedTime


def in_startup():
    """A filter for machine readings: the minute fell in its shift's start-up (start-up windows are the planned
    windows whose kind starts with "Start", as written each minute to hmi_planned)."""
    return Exists(PlannedTime.objects.filter(shift=OuterRef("shift"), kind__istartswith="start",
                                             start__lt=OuterRef("t"), end__gte=OuterRef("t")))


def ran_in_startup():
    """Readings running during start-up: planned minutes the line ran in."""
    return Q(run=True, planned=True) & in_startup()


def summary(sh):
    """For a shift log: {"ran": minutes run in start-up, "of": start-up minutes, "made": filters made in them}, or None
    when it had no start-up."""
    from django.db.models import Count, Sum

    from .models import PpmReading
    win = list(PlannedTime.objects.filter(shift=sh, kind__istartswith="start").values_list("start", "end"))
    if not win:
        return None
    of = round(sum((b - a).total_seconds() for a, b in win) / 60)
    r = PpmReading.objects.filter(shift=sh).filter(ran_in_startup()).aggregate(n=Count("id"), u=Sum("units"))
    return {"ran": r["n"] or 0, "of": of, "made": r["u"] or 0}


def words(s):
    if not s:
        return ""
    if not s["ran"]:
        return f"Start-up: {s['of']} min, not run."
    return f"Ran {s['ran']} of the {s['of']} start-up minutes, making {s['made']:,} filters (counted towards the goal as normal)."
