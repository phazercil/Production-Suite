"""Scheduler › Report: the time each finished MO run saved or lost against the plan, by line, by part and run by run.

Per run (scheduler.engine.history, the same figures as the board's history):
- Planned: filters counted ÷ (planned speed less the line's downtime %), in shift minutes. The planned speed is the one
  rate_for gives now (Filter catalog, cost sheet or the line's rated speed), not the past-runs rate.
- Took: the shift minutes between the run's start and end.
- Saved = planned − took; negative is time lost.
It is split in two, from the machine's minute readings, and the two add up to it:
- From speed: minutes it would have run at the planned speed − minutes it ran.
- From stops: minutes the downtime % allowed − minutes it was stopped.
A run with no readings has no split, and one with no planned speed or no count isn't in the totals (it's listed and
counted as "can't be compared"). A run belongs to the dates it ended in. Changeovers aren't part of a run."""
import csv

from django.db.models import Count, Q
from django.http import HttpResponse
from django.shortcuts import render

from hmi.models import PpmReading
from plant.models import Machine
from plant.util import from_ms, local, ms
from supervisor.views import filters

from .engine import compute, history, load_world
from .s2kview import _gate, _q

MAX_RUNS = 600   # one look at the readings each


def figures(a, b, line=""):
    """The runs that ended between a and b, newest first, each with its split. (rows, how many were left out)."""
    world = load_world()
    cal = compute(world)["cal"]
    ms_by = {m["id"]: m for m in world["cfg"]["machines"]}
    rows = []
    for h in history(world, cal, ms(a), ms(b)):
        m = ms_by[h["machineId"]]
        if h["now"] or not ms(a) < h["end"] <= ms(b) or (line and m["name"] != line):
            continue
        rows.append({**h, "line": m["name"], "startAt": local(from_ms(h["start"])), "endAt": local(from_ms(h["end"])), "speed": None, "stops": None,
                     "dt": min(.95, max(0, float(m["downtime"] or 0) / 100))})
    rows.sort(key=lambda r: -r["end"])
    left = max(0, len(rows) - MAX_RUNS)
    rows = rows[:MAX_RUNS]
    for r in rows:
        if r["savedMin"] is None:
            continue
        n = PpmReading.objects.filter(line=r["line"], t__gt=r["startAt"], t__lte=r["endAt"], planned=False).aggregate(
            all=Count("id"), run=Count("id", filter=Q(run=True)))
        if n["all"]:
            ran = min(n["run"], r["workMin"])
            r["speed"] = round(r["planMin"] * (1 - r["dt"]) - ran)
            r["stops"] = r["savedMin"] - r["speed"]
    return rows, left


def grouped(rows, key):
    """Totals per line or part, the most time lost first."""
    out = {}
    for r in rows:
        g = out.setdefault(r[key], {"name": r[key], "runs": 0, "made": 0, "plan": 0, "took": 0, "saved": 0, "speed": 0, "stops": 0, "split": 0, "none": 0})
        g["runs"] += 1
        if r["savedMin"] is None:
            g["none"] += 1
            continue
        g["made"] += r["gross"]
        g["plan"] += r["planMin"]
        g["took"] += r["workMin"]
        g["saved"] += r["savedMin"]
        if r["speed"] is not None:
            g["split"] += 1
            g["speed"] += r["speed"]
            g["stops"] += r["stops"]
    for g in out.values():
        g["pct"] = round(g["plan"] / g["took"] * 100) if g["took"] and g["plan"] else None
        g["noread"] = g["runs"] - g["none"] - g["split"]
    return sorted(out.values(), key=lambda g: (g["saved"], g["name"]))


def page(request):
    me, denied = _gate(request)
    if denied:
        return denied
    f = filters(request.GET)
    rows, left = figures(f["A"], f["B"], f["line"])
    if request.GET.get("csv") == "1":
        resp = HttpResponse(content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="schedule-report-{f["from"]}-to-{f["to"]}.csv"'
        w = csv.writer(resp)
        w.writerow(["Line", "MO", "Part", "Start", "End", "Made", "Planned min", "Took min", "Saved min (minus: lost)", "From speed", "From stops", "Planned speed"])
        for r in rows:
            w.writerow([r["line"], r["mo"], r["part"], f"{r['startAt']:%Y-%m-%d %H:%M}", f"{r['endAt']:%Y-%m-%d %H:%M}", r["gross"],
                        *("" if r[k] is None else r[k] for k in ("planMin", "workMin", "savedMin", "speed", "stops")), r["basis"]])
        return resp
    total = (grouped([{**r, "all": ""} for r in rows], "all") or [None])[0]
    return render(request, "scheduler/report.html", {
        "mode": "scheduler", "me": me, "f": f, "rows": rows, "left": left, "total": total, "byLine": grouped(rows, "line"),
        "byPart": grouped(rows, "part"), "lines": sorted(Machine.objects.values_list("name", flat=True)), "csv": _q(f, csv="1")})
