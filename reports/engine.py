"""Line summary for the Reports page, with drill up and down.

Where:  plant  ->  line  ->  shift (1st, 2nd ...)  ->  MO
When:   year   ->  month ->  day  ->  hour        (a week view is available from any day or month)

Everything comes from the suite's own records, the same tables Grafana reads: hmi_ppm (one row per machine per
minute, with the filters made that minute), hmi_downtime, hmi_qc (operator checks), hmi_qc_auto (machine vision),
hmi_mo_runs and hmi_shifts. Crew wages come from the Labor Budget plan (shift leads only).
"""
import calendar as pycal
from datetime import date, datetime, timedelta

from django.db.models import Avg, Count, Q, Sum
from django.utils import timezone

from hmi.models import AutoQC, Downtime, MoRun, PpmReading, QCCheck, ShiftRun
from plant.models import Machine, PlantSettings, Shift

MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]


class BadPeriod(ValueError):
    pass



def _md(d):
    """Mon 3/9 (strftime's %-m is glibc-only: Windows refuses it)."""
    return f"{d.strftime('%a')} {d.month}/{d.day}"

def _aware(d, h=0):
    return timezone.make_aware(datetime(d.year, d.month, d.day, h))


# ------------------------------------------------------------------ when
def parse_period(p):
    """'year:2026' | 'month:2026-10' | 'week:2026-10-26' | 'day:2026-10-29' -> description with its children."""
    try:
        kind, val = str(p).split(":", 1)
        if kind == "year":
            y = int(val)
            a, b = date(y, 1, 1), date(y + 1, 1, 1)
            kids = [(f"month:{y}-{m:02d}", MONTHS[m - 1][:3], _aware(date(y, m, 1)), _aware(date(y + (m == 12), m % 12 + 1, 1))) for m in range(1, 13)]
            return {"key": p, "kind": kind, "label": str(y), "start": _aware(a), "end": _aware(b), "children": kids, "parent": None}
        if kind == "month":
            y, m = (int(x) for x in val.split("-"))
            n = pycal.monthrange(y, m)[1]
            kids = [(f"day:{y}-{m:02d}-{d:02d}", str(d), _aware(date(y, m, d)), _aware(date(y, m, d) + timedelta(days=1))) for d in range(1, n + 1)]
            end = date(y + (m == 12), m % 12 + 1, 1)
            return {"key": p, "kind": kind, "label": f"{MONTHS[m - 1]} {y}", "start": _aware(date(y, m, 1)), "end": _aware(end),
                    "children": kids, "parent": f"year:{y}"}
        if kind == "week":
            d0 = date.fromisoformat(val)
            d0 -= timedelta(days=d0.weekday())  # Monday
            kids = [(f"day:{(d0 + timedelta(days=i)).isoformat()}", _md(d0 + timedelta(days=i)),
                     _aware(d0 + timedelta(days=i)), _aware(d0 + timedelta(days=i + 1))) for i in range(7)]
            return {"key": f"week:{d0.isoformat()}", "kind": kind, "label": f"Week of {d0.strftime('%b')} {d0.day}, {d0.year}",
                    "start": _aware(d0), "end": _aware(d0 + timedelta(days=7)), "children": kids, "parent": f"month:{d0.year}-{d0.month:02d}"}
        if kind == "day":
            d0 = date.fromisoformat(val)
            nxt = d0 + timedelta(days=1)
            kids = []
            for h in range(24):
                a = _aware(d0, h)
                b = _aware(d0, h + 1) if h < 23 else _aware(nxt)
                kids.append((None, f"{h:02d}", a, b))
            return {"key": p, "kind": kind, "label": f"{d0.strftime('%A')} {d0.strftime('%b')} {d0.day}, {d0.year}", "start": _aware(d0),
                    "end": _aware(nxt), "children": kids, "parent": f"month:{d0.year}-{d0.month:02d}", "week": f"week:{d0.isoformat()}"}
    except (ValueError, TypeError) as e:
        raise BadPeriod(f"Unknown period {p!r}") from e
    raise BadPeriod(f"Unknown period {p!r}")


def period_crumbs(per):
    out = []
    cur = per
    while cur:
        out.insert(0, {"key": cur["key"], "label": cur["label"]})
        cur = parse_period(cur["parent"]) if cur.get("parent") else None
    return out


# ------------------------------------------------------------------ where
def parse_scope(s):
    s = str(s or "plant")
    if s == "plant":
        return {"key": "plant", "level": "plant", "label": "All lines"}
    kind, _, rest = s.partition(":")
    parts = rest.split("|")
    if kind == "line" and parts[0]:
        return {"key": s, "level": "line", "label": parts[0], "line": parts[0]}
    if kind == "shift" and len(parts) == 2:
        return {"key": s, "level": "shift", "label": parts[1], "line": parts[0], "shift": parts[1]}
    if kind == "mo" and len(parts) == 3:
        return {"key": s, "level": "mo", "label": f"MO {parts[2]}", "line": parts[0], "shift": parts[1], "mo": parts[2]}
    raise BadPeriod(f"Unknown scope {s!r}")


def scope_crumbs(sc):
    out = [{"key": "plant", "label": "All lines"}]
    if sc["level"] in ("line", "shift", "mo"):
        out.append({"key": f"line:{sc['line']}", "label": sc["line"]})
    if sc["level"] in ("shift", "mo"):
        out.append({"key": f"shift:{sc['line']}|{sc['shift']}", "label": sc["shift"]})
    if sc["level"] == "mo":
        out.append({"key": sc["key"], "label": sc["label"]})
    return out


# which field each record type is filtered and grouped by, at each level
GROUP = {"plant": "line", "line": "shift__shift_name", "shift": "mo", "mo": None}
OPERATOR = "shift__user_name"   # who ran it: every record belongs to a shift log, which names its operator
NOBODY = "Nobody logged in"


def _filters(sc):
    """(filter for readings, filter for everything else) for a scope (and one operator's records, with "who")."""
    f = {}
    if sc.get("who") is not None:
        f[OPERATOR] = "" if sc["who"] == NOBODY else sc["who"]
    if sc["level"] in ("line", "shift", "mo"):
        f["line"] = sc["line"]
    if sc["level"] in ("shift", "mo"):
        f["shift__shift_name"] = sc["shift"]
    g = dict(f)
    if sc["level"] == "mo":
        g["mo"] = sc["mo"]
    return f, g


def _blank():
    return {"planned": 0.0, "obs": 0, "run": 0, "runPlan": 0, "runStart": 0, "units": 0, "ppmAvg": None, "down": 0.0, "qc": 0, "qcFail": 0, "aq": 0, "aqFail": 0, "mos": 0, "moQty": 0,
            "moMin": 0.0, "laborCost": None, "reasons": {}, "speedSum": 0.0, "ratedSum": 0.0, "scrap": 0, "tpUnits": 0, "tpIdeal": 0.0}


def _rated():
    """Each Stage 1 line's rated speed (Maintenance › Machines), in the same unit its minute readings are in."""
    return {m.name: float(m.ppm or 0) for m in Machine.objects.filter(Machine.kiosk_q())}


COVERAGE_MIN = 90   # % of planned production time with minute readings, below which availability is flagged


_windows_cache = {}
_machines = {}   # (line, first day, last day) → that line's not-planned windows; emptied at the start of each report


def _off_windows(m, a, b):
    """A line's not-planned windows over whole local days covering [a, b): worked out once per report for each day
    span and clipped by every bucket inside it (a month report asks for thousands of buckets)."""
    from types import SimpleNamespace

    from hmi.engine import planned_windows
    from plant.util import local
    d0, d1 = local(a).date(), local(b - timedelta(microseconds=1)).date()
    from plant import practice
    key = (practice.on(), m.pk, d0, d1)
    if key not in _windows_cache:
        lo = timezone.make_aware(datetime.combine(d0, datetime.min.time()), timezone.get_current_timezone())
        hi = timezone.make_aware(datetime.combine(d1 + timedelta(days=1), datetime.min.time()), timezone.get_current_timezone())
        if len(_windows_cache) > 2000:
            _windows_cache.clear()
        _windows_cache[key] = sorted(planned_windows(SimpleNamespace(machine=m, machine_id=m.pk, start=min(a, lo), end=max(b, hi))))
    return _windows_cache[key]


def planned_minutes(line, a, b):
    """Planned production time of a line between a and b, in minutes: its shifts on the plant calendar (Schedule),
    less breaks, lunch, the start-up allowance and breaks added for the day. Availability is measured against this,
    so minutes with no readings (a feed that went quiet during a stop) can't make a line look better."""
    m = _machines.get(line) if line in _machines else _machines.setdefault(line, Machine.objects.filter(name=line).first())
    if not m or b <= a:
        return 0.0
    off = _off_windows(m, a, b)
    gone, cur = 0.0, a
    for s0, e0 in off:   # union of the windows, clipped to [a, b)
        s0, e0 = max(s0, cur, a), min(e0, b)
        if e0 > s0:
            gone += (e0 - s0).total_seconds() / 60
            cur = e0
    return max(0.0, (b - a).total_seconds() / 60 - gone)


GAP_MIN = 5   # minutes in a row with no reading, in planned time, before it counts as missing data
GAPS_SHOWN = 8


def missing_data(line, a, b):
    """Where a line's machine data is missing: the stretches of planned production time between a and b with no
    minute readings for GAP_MIN minutes or more. ([{"from", "to", "min", "label"}] the longest GAPS_SHOWN in time
    order, how many more there are)."""
    from hmi.engine import fmt_t
    from plant.util import local, strf
    m = _machines.get(line) if line in _machines else _machines.setdefault(line, Machine.objects.filter(name=line).first())
    if not m or b <= a:
        return [], 0
    planned, cur = [], a   # [a, b) less the not-planned windows
    for s0, e0 in _off_windows(m, a, b):
        s0, e0 = min(max(s0, a), b), min(e0, b)
        if s0 > cur:
            planned.append((cur, s0))
        cur = max(cur, e0)
    if b > cur:
        planned.append((cur, b))
    times = list(PpmReading.objects.filter(line=line, t__gt=a, t__lte=b).order_by("t").values_list("t", flat=True))
    gaps, i, step = [], 0, timedelta(minutes=1)
    for s, e in planned:
        while i < len(times) and times[i] <= s:
            i += 1
        cur = s
        while i < len(times) and times[i] <= e:
            if times[i] - step - cur >= timedelta(minutes=GAP_MIN):
                gaps.append((cur, times[i] - step))
            cur = times[i]
            i += 1
        if e - cur >= timedelta(minutes=GAP_MIN):
            gaps.append((cur, e))
    top = sorted(sorted(gaps, key=lambda g: g[0] - g[1])[:GAPS_SHOWN])
    out = []
    for s, e in top:
        day = strf(local(s), "%a %-m/%-d")
        out.append({"from": s.isoformat(), "to": e.isoformat(), "min": round((e - s).total_seconds() / 60),
                    "label": f"{day} {fmt_t(s)} – {fmt_t(e)}" + ("" if local(e).date() == local(s).date() else f" ({strf(local(e), '%a %-m/%-d')})")})
    return out, len(gaps) - len(out)


def oee_level(oee):
    """How an OEE is coloured: "ok" at or above Rules › OEE shown green at, "bad" under OEE shown red below, else
    "warn"; "" when there's no OEE."""
    if oee is None:
        return ""
    from hmi.engine import rules
    r = rules()
    return "ok" if oee >= float(r.get("oeeGood") or 75) else "bad" if oee < float(r.get("oeeRed") or 55) else "warn"


def oee_parts(x):
    """Availability x Performance x Quality (good of made). Performance is throughput: filters made while running
    against the filters the rated speed makes of each part (its pleats per filter, or mm per part); speed (the speed
    while running against the rated speed) is shown beside it, so a slowed-down filter and a filter with more pleats
    can be told apart. Where throughput can't be told (no counter, no pleat count), OEE uses speed and says so.
    Availability is running time against planned production time (the Schedule's shifts less breaks) where that is
    known (the plant and each line); otherwise it is the uptime of the minutes observed, and is labelled so.
    The speed loss is the running time the slow running cost: running minutes x (1 - performance)."""
    perf = min(150.0, 100 * x["speedSum"] / x["ratedSum"]) if x.get("ratedSum") else None
    tput = min(150.0, 100 * x["tpUnits"] / x["tpIdeal"]) if x.get("tpIdeal") else None
    qual = 100 * max(0, x["units"] - x["scrap"]) / x["units"] if x.get("units") else None
    av = x.get("avail") if x.get("avail") is not None else x.get("uptime")
    p = tput if tput is not None else perf
    oee = av * p * qual / 10000 if None not in (av, p, qual) else None
    return {"availBasis": "planned" if x.get("avail") is not None else "observed",
            "perf": round(perf, 1) if perf is not None else None, "tput": round(tput, 1) if tput is not None else None,
            # filters the running minutes fell short of the target speed (the downtime's own are in the Pareto)
            "lostSpeed": round(x["tpIdeal"] - x["tpUnits"]) if x.get("tpIdeal") else None,
            "oeeBasis": "throughput" if tput is not None else "speed",
            "quality": round(qual, 1) if qual is not None else None,
            "oee": round(oee, 1) if oee is not None else None, "oeeLevel": oee_level(oee),
            "speedLossMin": round(x["run"] * max(0.0, 1 - perf / 100), 1) if perf is not None else None}


def _live(g):
    """The running shift logs with an MO, for the report's filters (written for records that reach the log through
    shift__...; a log has those fields itself)."""
    f = {(k[len("shift__"):] if k.startswith("shift__") else k): v for k, v in g.items() if k != "mo"}
    if "mo" in g:
        f["mo__number"] = g["mo"]
    return ShiftRun.objects.filter(active=True, mo__isnull=False, **f).select_related("mo")


def _runs(a, b, g):
    """The MO runs in [a, b): (line, part, start, end, scrap), the finished ones (MoRun) and the ones under way (each
    running log's MO since it started, with the scrap logged in it so far)."""
    from hmi.commands.changeover import run_scrap
    out = [(r["line"], r["item"], r["start_time"], r["end_time"], r["scrap"] or 0)
           for r in MoRun.objects.filter(start_time__lt=b, end_time__gt=a, **g).values("line", "item", "start_time", "end_time", "scrap")]
    upto = min(b, timezone.now())
    for sh in _live(g):
        s = sh.mo_start or sh.start
        if s < upto:
            out.append((sh.line, sh.mo.part, s, upto, run_scrap(sh, sh.mo)))
    return out


def _throughput(qs, a, b, g, grp, total, row):
    """For each MO run: its target speed (the part's own speed in Part data, else the machine's rated speed), and
    throughput, the filters made while running against the filters that speed makes of the part in the same running
    minutes (speed ÷ speed-minutes per filter: the pleats the machine reported that minute, else the part's pleats in
    Part data, or the belt it takes on an mm/s machine). A part with its own speed also moves Speed's target for those minutes."""
    from plant import units
    from plant.util import own_speed, part_spec
    rated, specs, ms = _rated(), {}, {}
    for line, part, s, e, _ in _runs(a, b, g):
        m = ms.setdefault(line, Machine.objects.filter(name=line).first())
        if not m or not rated.get(line):
            continue
        spec = specs.setdefault((part, m.stage), part_spec(part, stage=m.stage))
        target = own_speed(spec, line) or rated[line]
        run = qs.filter(run=True, line=line, t__gte=max(s, a), t__lt=min(e, b))
        keys = ["pleats"] + ([grp] if grp and grp != "mo" else [])
        for r in run.values(*keys).annotate(n=Count("id"), u=Sum("units")):
            n = r["n"] or 0
            parts = [total] + ([row(r[grp])] if grp and grp != "mo" else [])
            if target != rated[line]:
                for x in parts:
                    x["ratedSum"] += n * (target - rated[line])   # Speed against this part's own speed
            pl = r["pleats"] if r["pleats"] and units.unit(m) == "ppm" else None
            if units.unit(m) == "ppm" and not (pl or (spec or {}).get("pleats")):
                continue   # no pleat count: its ideal can't be told (left out, not guessed)
            per = units.per_part(m, spec, pl)
            if not per:
                continue
            for x in parts:
                x["tpUnits"] += r["u"] or 0
                x["tpIdeal"] += n * target / per   # filters per running minute at the target speed


def by_part(qs, a, b, g):
    """Each filter number run in the period: [{"part", "lines", "unit", "units", "run" (running minutes), "speed"
    (average running speed), "target" (its speed goal: the filter's own speed on that line, else the machine's
    rated speed), "speedPct", "perHr", "scrap", "lostSpeed" (filters the running minutes fell short of the goal)}],
    most filters first, and the ones running slower than their goal, most filters lost first."""
    from plant import units
    from plant.util import own_speed, part_spec
    rated, specs, ms, out = _rated(), {}, {}, {}
    for line, part, s, e, scrap in _runs(a, b, g):
        m = ms.setdefault(line, Machine.objects.filter(name=line).first())
        if not m or not part:
            continue
        spec = specs.setdefault((part, m.stage), part_spec(part, stage=m.stage))
        target = own_speed(spec, line) or rated.get(line) or 0
        x = out.setdefault(part, {"part": part, "lines": set(), "unit": units.short(m), "units": 0, "run": 0, "speedSum": 0.0,
                                  "targetSum": 0.0, "ideal": 0.0, "tpUnits": 0, "scrap": 0})
        x["lines"].add(line)
        x["scrap"] += scrap or 0
        run = qs.filter(line=line, t__gte=max(s, a), t__lt=min(e, b))
        x["units"] += run.aggregate(u=Sum("units"))["u"] or 0
        for r in run.filter(run=True).values("pleats").annotate(n=Count("id"), u=Sum("units"), sp=Sum("ppm")):
            n = r["n"] or 0
            x["run"] += n
            x["speedSum"] += r["sp"] or 0
            x["targetSum"] += n * target
            pl = r["pleats"] if r["pleats"] and units.unit(m) == "ppm" else None
            per = units.per_part(m, spec, pl) if (units.unit(m) != "ppm" or pl or (spec or {}).get("pleats")) else None
            if per and target:
                x["ideal"] += n * target / per
                x["tpUnits"] += r["u"] or 0
    rows = []
    for x in out.values():
        sp = x["speedSum"] / x["run"] if x["run"] else None
        tg = x["targetSum"] / x["run"] if x["run"] else None
        rows.append({"part": x["part"], "lines": sorted(x["lines"]), "unit": x["unit"], "units": x["units"], "run": x["run"], "scrap": x["scrap"],
                     "speed": round(sp, 1) if sp is not None else None, "target": round(tg, 1) if tg else None,
                     "speedPct": round(100 * sp / tg) if sp is not None and tg else None,
                     "perHr": round(x["units"] / x["run"] * 60) if x["run"] else None,
                     "lostSpeed": round(x["ideal"] - x["tpUnits"]) if x["ideal"] else None})
    rows.sort(key=lambda r: -r["units"])
    slow = sorted((r for r in rows if r["speedPct"] is not None and r["speedPct"] < 100), key=lambda r: -(r["lostSpeed"] or 0))
    return rows[:200], slow[:50]


def _clip(a, b, s, e):
    return max(0.0, (min(b, e) - max(a, s)).total_seconds() / 60)


def summarize(sc, a, b, stop_ppm, with_rows=True, labor=None):
    """Totals for scope sc between a and b, and (with_rows) the same per child row."""
    f, g = _filters(sc)
    grp = (OPERATOR if sc.get("by") == "operator" else GROUP[sc["level"]]) if with_rows else None
    rows, total = {}, _blank()

    def row(k):
        k = k if k not in (None, "") else "(none)"
        if k not in rows:
            rows[k] = _blank()
        return rows[k]

    # readings: minutes observed and running, filters made, average speed while running
    readings = None
    if sc["level"] != "mo":
        qs = PpmReading.objects.filter(t__gte=a, t__lt=b, **f)
        readings = qs
        # a minute stopped during a planned break, lunch or start-up is not counted (same as the kiosk and hmi_downtime)
        # "run" is the machine's run signal when it has one, otherwise speed above the stop speed (set each minute)
        # availability counts only the running minutes inside planned time: not between shifts (No shift) and not
        # through a break or lunch, which planned time leaves out
        from hmi.engine import NO_SHIFT
        from hmi.startup import ran_in_startup
        ann = dict(obs=Count("id", filter=Q(run=True) | Q(planned=False)), runMins=Count("id", filter=Q(run=True)), units=Sum("units"),
                   runPlan=Count("id", filter=Q(run=True, planned=False) & ~Q(shift__shift_name=NO_SHIFT)),
                   runStart=Count("id", filter=ran_in_startup()),   # running during start-up (planned time)
                   ppmAvg=Avg("ppm", filter=Q(run=True)))
        tot = qs.aggregate(**ann)
        tot["run"] = tot.pop("runMins")
        for k in ("obs", "run", "runPlan", "runStart", "units"):
            total[k] = tot[k] or 0
        total["ppmAvg"] = round(tot["ppmAvg"], 1) if tot["ppmAvg"] is not None else None
        if with_rows:   # by stage (each line's stage, Maintenance › Machines): filters made and filters per running hour
            total["byStage"] = by_stage(qs)
            total["byRecipe"] = by_recipe(qs)
            total["byPart"], total["slowParts"] = by_part(qs, a, b, g)
        if grp and grp != "mo":
            for r in qs.values(grp).annotate(**ann):
                x = row(r[grp])
                x.update(obs=r["obs"] or 0, run=r["runMins"] or 0, runPlan=r["runPlan"] or 0, runStart=r["runStart"] or 0, units=r["units"] or 0,
                         ppmAvg=round(r["ppmAvg"], 1) if r["ppmAvg"] is not None else None)
        # performance: the speed each running minute ran at, against that line's rated speed
        rated = _rated()
        keys = ["line"] + ([grp] if grp and grp not in ("mo", "line") else [])
        for r in qs.filter(run=True).values(*keys).annotate(s=Sum("ppm"), n=Count("id")):
            rs = rated.get(r["line"], 0) * r["n"]
            total["speedSum"] += r["s"] or 0
            total["ratedSum"] += rs
            if grp and grp != "mo":
                x = row(r[grp])
                x["speedSum"] += r["s"] or 0
                x["ratedSum"] += rs
        _throughput(qs, a, b, g, grp, total, row)
    # downtime, cut to the period
    for d in Downtime.objects.filter(start_time__lt=b, end_time__gt=a, **g).values("start_time", "end_time", "reason", *( [grp] if grp else [])):
        m = _clip(a, b, d["start_time"], d["end_time"])
        reason = d["reason"] or "No reason given"
        total["down"] += m
        total["reasons"][reason] = total["reasons"].get(reason, 0) + m
        if grp:
            x = row(d[grp])
            x["down"] += m
            x["reasons"][reason] = x["reasons"].get(reason, 0) + m
    # operator QC checks and machine vision measurements
    for model, n_key, f_key in ((QCCheck, "qc", "qcFail"), (AutoQC, "aq", "aqFail")):
        qs = model.objects.filter(t__gte=a, t__lt=b, **g)
        ann = dict(n=Count("id"), fails=Count("id", filter=Q(passed=False)))
        tot = qs.aggregate(**ann)
        total[n_key], total[f_key] = tot["n"] or 0, tot["fails"] or 0
        if grp:
            for r in qs.values(grp).annotate(**ann):
                x = row(r[grp])
                x[n_key], x[f_key] = r["n"], r["fails"]
    # MO runs: an MO run counts as finished in the period it ended in; its filters, scrap and time are shared out over
    # the periods it ran in (by time), so a run over two days puts each day's share of its scrap on that day
    for r in MoRun.objects.filter(start_time__lt=b, end_time__gt=a, **g).values("mo", "qty", "scrap", "start_time", "end_time", *([grp] if grp and grp != "mo" else [])):
        mins = max(0.0, (r["end_time"] - r["start_time"]).total_seconds() / 60)
        share = _clip(a, b, r["start_time"], r["end_time"]) / mins if mins else (1.0 if a <= r["end_time"] < b else 0.0)
        ended = a <= r["end_time"] < b
        parts = [total] + ([row(r[grp] if grp != "mo" else r["mo"])] if grp else [])
        for x in parts:
            x["mos"] += 1 if ended else 0
            x["moQty"] += (r["qty"] or 0) * share
            x["moMin"] += mins * share
            x["scrap"] += (r["scrap"] or 0) * share
    # the runs under way: the scrap logged in them so far counts now, not only once the run is closed
    if sc["level"] != "mo":
        from hmi.commands.changeover import run_scrap
        for sh in _live(g):
            n = run_scrap(sh, sh.mo)
            if n and (sh.mo_start or sh.start) < b and timezone.now() >= a:
                total["scrap"] += n
                if grp and grp != "mo":
                    row(getattr(sh, grp[len("shift__"):] if grp.startswith("shift__") else grp, ""))["scrap"] += n
    if sc["level"] == "mo" or grp == "mo":
        # an MO's own filters made = what its runs recorded; its time = how long they ran
        if sc["level"] == "mo":
            total["units"], total["obs"] = total["moQty"], round(total["moMin"])
        for k, x in rows.items():
            x["units"], x["obs"] = x["moQty"], round(x["moMin"])
    if labor is not None:
        _labor(sc, a, b, f, total, rows, grp, labor)
    # planned production time (plant and line scopes): availability against it, and how much of it had readings
    if sc["level"] in ("plant", "line") and sc.get("who") is None:   # (a person's share of a line's planned time isn't known)
        lines = [sc["line"]] if sc["level"] == "line" else list(PpmReading.objects.filter(t__gte=a, t__lt=b).values_list("line", flat=True).distinct())
        upto = min(b, timezone.now())   # a period still under way: only its planned time so far (not the hours to come)
        planned = {ln: planned_minutes(ln, a, upto) for ln in lines}
        total["planned"] = round(sum(planned.values()), 1)
        if grp == "line":
            for ln, pm in planned.items():
                row(ln)["planned"] = round(pm, 1)
    k_line = {id(x): ln for ln, x in rows.items()} if grp == "line" else {}   # the line each row is, for where its data is missing
    if sc["level"] == "line":
        k_line[id(total)] = sc["line"]
    from plant.units import short
    lines = set(readings.values_list("line", flat=True).distinct()) if readings is not None else set()
    speed_units = {m.name: short(m) for m in Machine.objects.filter(name__in=lines)}
    scope_unit = next(iter(set(speed_units.values()))) if len(set(speed_units.values())) == 1 else ""
    row_key = {id(v): k for k, v in rows.items()}
    for x in [total, *rows.values()]:
        x["down"] = round(x["down"], 1)
        x["scrap"] = round(x["scrap"])
        x["moQty"] = round(x["moQty"])
        per_mo = sc["level"] == "mo" or (x is not total and grp == "mo")  # MOs have run time, not minute readings
        x["uptime"] = round(100 * x["run"] / x["obs"], 1) if x["obs"] and not per_mo else None
        x["fpm"] = round(x["units"] / x["run"], 2) if x["run"] and not per_mo else None   # filters per running minute
        x["fph"] = round(x["units"] * 60 / x["run"]) if x["run"] and not per_mo else None   # filters per running hour (throughput)
        # the average speed in the machine's own unit (P/m, mm/s); lines in different units can't be averaged together
        su = speed_units.get(row_key.get(id(x))) if x is not total and grp == "line" else scope_unit
        x["speedUnit"] = su or ""
        if not su:
            x["ppmAvg"] = None
        if x.get("planned"):
            x["avail"] = round(min(100.0, 100 * x["runPlan"] / x["planned"]), 1)
            x["runOut"] = max(0, x["run"] - x["runPlan"])   # running between shifts or through breaks: not in availability
            x["coverage"] = round(min(100.0, 100 * x["obs"] / x["planned"]), 1)
            x["lowCoverage"] = x["coverage"] < COVERAGE_MIN
            line = k_line.get(id(x))
            if x["lowCoverage"] and line:
                x["gaps"], x["gapsMore"] = missing_data(line, a, min(b, timezone.now()))
        else:
            x["avail"] = x["coverage"] = None
            x["lowCoverage"] = False
        x["qcPass"] = round(100 * (x["qc"] - x["qcFail"]) / x["qc"], 1) if x["qc"] else None
        x["aqPass"] = round(100 * (x["aq"] - x["aqFail"]) / x["aq"], 1) if x["aq"] else None
        x.update(oee_parts(x) if not per_mo else {"perf": None, "tput": None, "quality": round(100 * max(0, x["units"] - x["scrap"]) / x["units"], 1)
                                                  if x["units"] else None, "oee": None, "speedLossMin": None})
        x["reasons"] = sorted(({"reason": k, "min": round(v, 1)} for k, v in x["reasons"].items()), key=lambda r: -r["min"])[:5]
        if x["laborCost"] is not None:
            x["laborPerUnit"] = round(x["laborCost"] / x["units"], 4) if x["units"] else None
    return total, rows


REPEAT = 3   # the same reason this many times on one line in the period is a repeat


def downtime_intel(sc, a, b, labor=None):
    """Downtime › Pareto (every reason, longest first, with the running share), repeats (the same reason again and
    again on one line), the filters the stops cost (each line's own filters per running minute in the period x its
    downtime) and, for shift leads, the crew wages paid while stopped."""
    f, g = _filters(sc)
    by_reason, by_line_reason, line_down = {}, {}, {}
    rate_of = {}
    plan, nums = labor if labor else (None, None)

    def wage(line, shift_name):
        k = (line, shift_name)
        if k not in rate_of:
            ln = plan.line_for(line) if plan else None
            n = nums.get(shift_name) if nums else None
            rate_of[k] = plan.shift_info(ln, n)["costPerHour"] if ln and n else 0
        return rate_of[k]
    wages = 0.0
    for d in Downtime.objects.filter(start_time__lt=b, end_time__gt=a, **g).values("line", "reason", "start_time", "end_time", "shift__shift_name"):
        m = _clip(a, b, d["start_time"], d["end_time"])
        r = d["reason"] or "No reason given"
        x = by_reason.setdefault(r, {"reason": r, "min": 0.0, "n": 0})
        x["min"] += m
        x["n"] += 1
        y = by_line_reason.setdefault((d["line"], r), {"line": d["line"], "reason": r, "n": 0, "min": 0.0, "last": d["start_time"]})
        y["n"] += 1
        y["min"] += m
        y["last"] = max(y["last"], d["start_time"])
        line_down[d["line"]] = line_down.get(d["line"], 0) + m
        if plan:
            wages += m / 60 * wage(d["line"], d["shift__shift_name"])
    total = sum(x["min"] for x in by_reason.values()) or 0
    pareto, cum = [], 0.0
    for x in sorted(by_reason.values(), key=lambda x: -x["min"]):
        cum += x["min"]
        pareto.append({**x, "min": round(x["min"], 1), "pct": round(100 * x["min"] / total, 1) if total else 0,
                       "cum": round(100 * cum / total, 1) if total else 0})
    lost = 0
    for ln, m in line_down.items():
        agg = PpmReading.objects.filter(t__gte=a, t__lt=b, line=ln, run=True).aggregate(u=Sum("units"), n=Count("id"))
        if agg["n"]:
            lost += m * (agg["u"] or 0) / agg["n"]
    repeats = sorted((dict(y, min=round(y["min"], 1), last=y["last"].isoformat()) for y in by_line_reason.values()
                      if y["n"] >= REPEAT and y["reason"] != "No reason given"), key=lambda y: (-y["n"], -y["min"]))
    return {"pareto": pareto[:20], "repeats": repeats[:20], "lostFilters": round(lost), "total": round(total, 1),
            "wages": round(wages, 2) if plan else None, "repeatAt": REPEAT}


def _labor(sc, a, b, f, total, rows, grp, labor):
    """Crew wages: minutes each line ran a shift x that shift's crew cost per hour in the Labor Budget plan."""
    plan, nums = labor
    cost_of = {}

    def rate(line, shift_name):
        key = (line, shift_name)
        if key not in cost_of:
            ln = plan.line_for(line)
            n = nums.get(shift_name)
            cost_of[key] = plan.shift_info(ln, n)["costPerHour"] if ln and n else 0
        return cost_of[key]

    if sc["level"] == "mo":
        total["laborCost"] = round(total["moMin"] / 60 * rate(sc["line"], sc["shift"]), 2)
        return
    total["laborCost"] = 0.0
    for r in PpmReading.objects.filter(t__gte=a, t__lt=b, **f).values("line", "shift__shift_name").annotate(n=Count("id")):
        c = r["n"] / 60 * rate(r["line"], r["shift__shift_name"])
        total["laborCost"] += c
        if grp == "line":
            rows.setdefault(r["line"] or "(none)", _blank())
            rows[r["line"] or "(none)"]["laborCost"] = (rows[r["line"] or "(none)"]["laborCost"] or 0) + c
        elif grp == "shift__shift_name":
            k = r["shift__shift_name"] or "(none)"
            rows.setdefault(k, _blank())
            rows[k]["laborCost"] = (rows[k]["laborCost"] or 0) + c
    if grp == "mo":
        for k, x in rows.items():
            x["laborCost"] = round(x["moMin"] / 60 * rate(sc["line"], sc["shift"]), 2)
    total["laborCost"] = round(total["laborCost"], 2)
    for x in rows.values():
        if x["laborCost"] is not None:
            x["laborCost"] = round(x["laborCost"], 2)


def report(scope, period, lead=False, by=None, who=None):
    """The report for a scope and period. by="operator": its rows are the people who ran it; who: only that
    person's records (both need the "See operators' numbers" permission, checked by the view)."""
    _windows_cache.clear()   # planned time read fresh for each report (the schedule may have changed)
    _machines.clear()
    sc, per = parse_scope(scope), parse_period(period)
    if by == "operator":
        sc["by"] = "operator"
    if who is not None:
        sc["who"] = str(who)[:120]
    stop = PlantSettings.load().config["rules"].get("stopPpm", 5)
    labor = None
    if lead and not sc.get("by") and sc.get("who") is None:   # crew wages are per line and shift, never per person
        from labor.plan import LaborPlanView
        plan = LaborPlanView.current()
        if plan:
            nums = {s.name: i + 1 for i, s in enumerate(Shift.objects.all())}
            labor = (plan, nums)
    total, rows = summarize(sc, per["start"], per["end"], stop, True, labor)
    # child rows: drill target for each
    out_rows = []
    if sc.get("by") == "operator":
        for k in sorted(rows, key=lambda k: (k in ("(none)", ""), -(rows[k]["units"] or 0), k)):
            name = NOBODY if k in ("(none)", "") else k
            out_rows.append({"key": sc["key"], "who": name, "label": name, **rows[k]})
    elif sc["level"] == "plant":
        names = [] if sc.get("who") is not None else list(Machine.objects.filter(Machine.kiosk_q()).values_list("name", flat=True))   # one person: only the lines they ran
        keys = sorted(set(rows) | set(names), key=lambda k: (k not in names, names.index(k) if k in names else 0, k))
        for k in keys:
            out_rows.append({"key": f"line:{k}", "label": k, **(rows.get(k) or _finish(_blank()))})
    elif sc["level"] == "line":
        order = {s.name: i for i, s in enumerate(Shift.objects.all())}
        for k in sorted(rows, key=lambda k: (order.get(k, 99), k)):
            out_rows.append({"key": f"shift:{sc['line']}|{k}", "label": k, **rows[k]})
    elif sc["level"] == "shift":
        for k in sorted(rows):
            out_rows.append({"key": f"mo:{sc['line']}|{sc['shift']}|{k}", "label": f"MO {k}", **rows[k]})
    # chart: the scope's totals in each part of the period
    buckets = []
    now = timezone.now()
    for key, label, a, b in per["children"]:
        if a > now:
            buckets.append({"key": key, "label": label, "future": True})
            continue
        t, _ = summarize(sc, a, b, stop, False, None)
        buckets.append({"key": key, "label": label, "units": t["units"], "uptime": t["uptime"], "down": t["down"], "obs": t["obs"],
                        "qcFail": t["qcFail"] + t["aqFail"], "oee": t["oee"], "perf": t["perf"], "tput": t["tput"]})
    if not lead:
        total.pop("laborCost", None)
        for r in out_rows:
            r.pop("laborCost", None)
            r.pop("laborPerUnit", None)
    di = downtime_intel(sc, per["start"], min(per["end"], now), labor)
    if not lead:
        di.pop("wages", None)
    return {"downtime": di, "alarms": alarm_intel(sc, per["start"], min(per["end"], now)), "scope": {"key": sc["key"], "level": sc["level"], "label": sc["label"], "crumbs": scope_crumbs(sc),
                                      "by": sc.get("by") or "", "who": sc.get("who")},
            "period": {"key": per["key"], "kind": per["kind"], "label": per["label"], "crumbs": period_crumbs(per),
                       "week": per.get("week") or (f"week:{per['start'].date().isoformat()}" if per["kind"] == "day" else None),
                       "start": per["start"].isoformat(), "end": per["end"].isoformat()},
            "total": total, "rows": out_rows, "buckets": buckets, "labor": bool(labor), "stopPpm": stop,
            "drill": {"rows": sc["level"] != "mo" or sc.get("by") == "operator", "buckets": per["kind"] != "day"}}


def by_stage(qs):
    """[{"stage", "label", "units", "run" (running minutes), "perHr" (filters per running hour), "lines"}] in stage order,
    from the scope's machine readings."""
    from plant.models import STAGES, Machine
    stage_of = dict(Machine.objects.values_list("name", "stage"))
    out = {}
    for r in qs.values("line").annotate(u=Sum("units"), n=Count("id", filter=Q(run=True))):
        st = stage_of.get(r["line"]) or "s1"
        x = out.setdefault(st, {"units": 0, "run": 0, "lines": []})
        x["units"] += r["u"] or 0
        x["run"] += r["n"] or 0
        x["lines"].append(r["line"])
    return [{"stage": k, "label": lbl, "units": out[k]["units"], "run": out[k]["run"], "lines": sorted(out[k]["lines"]),
             "perHr": round(out[k]["units"] / out[k]["run"] * 60) if out[k]["run"] else None}
            for k, lbl in STAGES if k in out]


def by_recipe(qs):
    """[{"line", "recipe", "units", "run" (running minutes), "perHr"}], most filters first: what was made with each
    recipe loaded (the machine's recipe every minute; blank when it doesn't report one)."""
    out = []
    for r in qs.exclude(recipe="").values("line", "recipe").annotate(u=Sum("units"), n=Count("id", filter=Q(run=True))).order_by("-u")[:60]:
        out.append({"line": r["line"], "recipe": r["recipe"], "units": r["u"] or 0, "run": r["n"] or 0,
                    "perHr": round((r["u"] or 0) / r["n"] * 60) if r["n"] else None})
    return out


def alarm_intel(sc, a, b):
    """Alarms the machines reported in the period (hmi/alarms.py) and a belt line's time with its gap out of range
    (hmi/belt.py): {"inAlarm", "events", "gapMin", "byLine": [...], "top": [code, text, times, lines]}, or None when
    none were. Time is clipped to the period. A line, shift or MO scope counts its line's alarms in the period."""
    from hmi.models import MachineError
    from hmi.machineerrors import hide_off
    qs = hide_off(MachineError.objects.filter(source__in=("alarm", "log", "gap"), start__lt=b).exclude(end__lte=a))
    if sc.get("line"):
        qs = qs.filter(line=sc["line"])
    lines, top = {}, {}
    for e in qs.order_by("start")[:20000]:
        x = lines.setdefault(e.line, {"line": e.line, "inAlarm": 0.0, "events": 0, "gapMin": 0.0})
        if e.source == "log":
            if not a <= e.start < b:
                continue
            x["events"] += 1
            k = e.code or e.text[:60] or "(no code)"
            t = top.setdefault((e.line, k), {"code": k, "text": e.text, "n": 0, "lines": set()})   # (the same code can mean something else on another line)
            t["n"] += 1
            t["lines"].add(e.line)
            t["text"] = e.text or t["text"]   # as last described
            continue
        mins = max(0.0, (min(e.end or b, b) - max(e.start, a)).total_seconds() / 60)
        x["inAlarm" if e.source == "alarm" else "gapMin"] += mins
    if not lines:
        return None
    rows = sorted(({**x, "inAlarm": round(x["inAlarm"]), "gapMin": round(x["gapMin"])} for x in lines.values()), key=lambda x: x["line"])
    return {"inAlarm": sum(r["inAlarm"] for r in rows), "events": sum(r["events"] for r in rows), "gapMin": sum(r["gapMin"] for r in rows),
            "byLine": rows, "top": [{**t, "lines": sorted(t["lines"])} for t in sorted(top.values(), key=lambda t: (-t["n"], t["code"]))[:10]]}


def _finish(x):
    x["uptime"] = None
    x["perf"] = x["tput"] = x["quality"] = x["oee"] = x["speedLossMin"] = None
    x["laborPerUnit"] = None
    x["qcPass"] = x["aqPass"] = None
    x["reasons"] = []
    return x
