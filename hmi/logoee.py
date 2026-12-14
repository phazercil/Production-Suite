"""OEE and scrap % for shift logs, for lists of them (Supervisor › Shift logs, its CSV): worked out together in a few
grouped queries.

  OEE   = uptime (kept on the log: running ÷ production minutes) × speed (average running speed ÷ the line's rated
          speed, at most 150%) × good (filters made less scrap ÷ made)
  scrap = scrap logged on QC checks + scrap on MO runs, the shift report's figure; scrap % = scrap ÷ filters made
None when it can't be told (no machine readings, nothing made, no rated speed)."""
from django.db.models import Avg, Q, Sum


def for_logs(logs):
    """{log id: {"oee": % or None, "scrap": n, "scrapPct": % or None}} for shift logs whose uptime is filled in."""
    from .models import MoRun, PpmReading, QCCheck
    ids = [x.pk for x in logs]
    if not ids:
        return {}
    speed = dict(PpmReading.objects.filter(shift_id__in=ids).values("shift_id")
                 .annotate(v=Avg("ppm", filter=Q(run=True))).values_list("shift_id", "v"))
    scrap = {}
    for model in (QCCheck, MoRun):
        for sid, v in model.objects.filter(shift_id__in=ids).values("shift_id").annotate(v=Sum("scrap")).values_list("shift_id", "v"):
            scrap[sid] = scrap.get(sid, 0) + (v or 0)
    out = {}
    for x in logs:
        made, s = int(x.count or 0), scrap.get(x.pk, 0)
        rated = float(x.machine.ppm or 0) if x.machine_id and x.machine else 0
        perf = min(1.5, (speed.get(x.pk) or 0) / rated) if rated and speed.get(x.pk) is not None else None
        good = max(0.0, (made - s) / made) if made else None
        oee = round((x.uptime / 100) * perf * good * 100) if x.uptime is not None and perf is not None and good is not None else None
        out[x.pk] = {"oee": oee, "scrap": s, "scrapPct": round(s / made * 100, 1) if made else None}
    return out
