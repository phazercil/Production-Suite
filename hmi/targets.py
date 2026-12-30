"""Supervisor › Line status "target so far": what a line should have made by now this shift. Per line (Supervisor › Rules ›
Target so far), from its rated speed and the expected efficiency, from its own average over recent shifts, or from a
filters-per-minute rate that is set. Kept in the plant settings (config "targets"), not on the machine."""
from datetime import timedelta

from django.db.models import Count, Sum

from .models import PpmReading

MODES = [("rated", "Rated speed × efficiency"), ("avg", "Its average (last 30 days)"), ("set", "A rate I set")]
AVG_DAYS = 30


def setting(cfg, line):
    s = (cfg.get("targets") or {}).get(line) or {}
    return {"mode": s.get("mode") if s.get("mode") in dict(MODES) else "rated", "fpm": s.get("fpm")}


def average_fpm(line, now):
    """Filters per scheduled minute over the last 30 days (breaks left out, stops and slow running in): what the line
    usually makes. None with no readings."""
    from plant.oldrecords import since

    from .engine import NO_SHIFT
    a = (PpmReading.objects.filter(line=line, planned=False, shift__isnull=False, t__gte=since(now - timedelta(days=AVG_DAYS)), t__lt=now)
         .exclude(shift__shift_name=NO_SHIFT).aggregate(u=Sum("units"), n=Count("id")))
    return round(a["u"] / a["n"], 2) if a["n"] and a["u"] else None


def target_so_far(sh, m, sched, cfg, now, per, eff):
    """Filters the line should have made in `sched` scheduled minutes, or None when there's nothing to go by."""
    s = setting(cfg, m.name)
    if s["mode"] == "set":
        rate = float(s["fpm"] or 0)
    elif s["mode"] == "avg":
        rate = average_fpm(m.name, now) or 0
    else:
        rate = m.ppm / per * eff / 100 if per > 0 and m.ppm else 0
    return round(sched * rate) if rate > 0 and sched else None
