"""How long each part really runs, for the Scheduler (Lines & Shifts › "Use how long each part really ran", on by
default): a Stage 1 MO for a filter (every number of one design together: AQ1293 and MG4127) with at least MIN_N runs in the last DAYS days, on any line, is planned at the rate
those runs really made, instead of the line's rated speed less its flat downtime %.

The rate is the filters counted ÷ the production minutes of those runs (planned breaks, lunch and start-up left out;
downtime and slow running left in), so it already carries the runs' OEE. The OEE and speed are shown beside it so the
planner can see why: uptime (minutes running ÷ production minutes) × speed (average running speed ÷ the line's rated
speed) × good (filters made less scrap ÷ made), weighted by minutes. The speed figure is given only when every line
that ran it measures speed the same way (pleats per minute, mm/s …).
"""
from collections import defaultdict
from datetime import timedelta

from django.core.cache import cache
from django.db.models import Avg, Count, Q
from django.utils import timezone

MIN_N, DAYS, MIN_MINUTES = 3, 180, 30
CACHE_SECONDS = 600


def estimates(parts, now=None):
    """{PART_KEY: {"rate": filters/hr, "runs", "minutes", "oee", "speed", "unit", "lines"}} for the parts given that have
    enough history. Worked out once every 10 minutes per part."""
    from plant.models import part_key
    out, todo = {}, []
    for p in {part_key(x) for x in parts if x}:
        hit = cache.get(f"runhist:{p}")
        if hit is None:
            todo.append(p)
        elif hit:
            out[p] = hit
    if todo:
        found = _work_out(todo, now or timezone.now())
        for p in todo:
            cache.set(f"runhist:{p}", found.get(p) or {}, CACHE_SECONDS)
            if found.get(p):
                out[p] = found[p]
    return out


def _family(key):
    """What a part number's runs are gathered under: its filter in the catalog, so an AQ and an MG number of one design
    share their history; a number with no filter (or a base number several share) is on its own."""
    from plant import specs as on_file
    x = on_file.find(key)
    return f"filter:{x.pk}" if x else key


def _work_out(keys, now):
    from hmi.models import MoRun, PpmReading
    from plant.oldrecords import since
    from plant import units
    from plant.models import Machine
    from plant.models import part_key
    lines = {m.name: m for m in Machine.objects.filter(stage="s1")}
    runs, names = defaultdict(list), defaultdict(set)
    of = {}
    wanted = {_family(k) for k in keys}
    for r in (MoRun.objects.filter(end_time__gte=since(now - timedelta(days=DAYS)), end_time__lte=now, qty__gt=0, line__in=list(lines))
              .exclude(start_time=None).order_by("-end_time")[:5000]):
        k = part_key(r.item)
        if k not in of:
            of[k] = _family(k)
        if of[k] in wanted:
            runs[of[k]].append(r)
            names[of[k]].add(k)
    out = {}
    for k, rs in runs.items():
        if len(rs) < MIN_N:
            continue
        made = scrap = 0
        minutes = running = 0
        oee_w = 0.0
        unit_of = set()
        speed_w = 0.0
        by_line = defaultdict(list)
        for r in rs:
            by_line[r.line].append(r)
        for ln, lrs in by_line.items():
            m = lines[ln]
            win = Q()
            for r in lrs:
                win |= Q(t__gt=r.start_time, t__lte=r.end_time)
            a = (PpmReading.objects.filter(line=ln, planned=False).filter(win)
                 .aggregate(n=Count("id"), nrun=Count("id", filter=Q(run=True)), sp=Avg("ppm", filter=Q(run=True))))
            if not a["n"]:
                continue
            q = sum(r.qty for r in lrs)
            s = sum(r.scrap or 0 for r in lrs)
            up = a["nrun"] / a["n"]
            perf = min(1.5, (a["sp"] or 0) / float(m.ppm)) if m.ppm else None
            good = max(0.0, (q - s) / q) if q else None
            if perf is not None and good is not None:
                oee_w += up * perf * good * a["n"]
            made, scrap, minutes, running = made + q, scrap + s, minutes + a["n"], running + a["nrun"]
            unit_of.add(units.short(m))
            speed_w += (a["sp"] or 0) * a["nrun"]
        if minutes < MIN_MINUTES or not made:
            continue
        one_unit = len(unit_of) == 1
        out[k] = {"rate": made / minutes * 60, "runs": len(rs), "minutes": minutes, "oee": round(oee_w / minutes * 100) if oee_w else None,
                  "speed": round(speed_w / running) if one_unit and running else None, "unit": next(iter(unit_of)) if one_unit else "",
                  "lines": sorted(by_line), "parts": sorted(names[k])}
    return {k: out[_family(k)] for k in keys if _family(k) in out}


def words(part, h):
    """'Past runs: 7 runs of MG4062 (Barbara, Salvatore) · OEE 72% · 168 PPM → 412/hr'"""
    bits = [f"Past runs: {h['runs']} runs of {', '.join(h.get('parts') or [part])} ({', '.join(h['lines'])})"]
    if h.get("oee") is not None:
        bits.append(f"OEE {h['oee']}%")
    if h.get("speed"):
        bits.append(f"{h['speed']:,} {h['unit']}")
    return " · ".join(bits) + f" → {h['rate']:,.0f}/hr"
