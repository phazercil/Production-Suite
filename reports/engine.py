"""Line summary for the Reports page, with drill up and down.

Where:  plant  ->  line  ->  shift (1st, 2nd ...)  ->  MO
When:   year   ->  month ->  day  ->  hour        (a week view is available from any day or month)

Everything comes from the suite's own records, the same tables Grafana reads: hmi_ppm (one row per machine per
minute, with the filters made that minute), hmi_downtime, hmi_qc (operator checks), hmi_qc_auto (machine vision),
hmi_mo_runs and hmi_shifts. Crew wages come from the Labor Budget plan (shift leads only).
"""
import calendar as pycal
import threading
from datetime import date, datetime, timedelta

from django.db.models import Count, Sum
from django.utils import timezone

from hmi.models import AutoQC, Downtime, PpmReading, QCCheck
from plant.models import Machine, PlantSettings, Shift

from .facts import Facts, stretches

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
        if kind == "range":
            return _range(*sorted(date.fromisoformat(x) for x in val.split("..")))
    except (ValueError, TypeError) as e:
        raise BadPeriod(f"Unknown period {p!r}") from e
    raise BadPeriod(f"Unknown period {p!r}")


def _range(d0, d1):
    """Any days, first to last included ('range:2026-12-21..2026-12-30'), in days up to 5 weeks, in weeks up to half a year, else in months. One
    day is that day's report. A week or month that starts before the range or ends after it is cut to it, and opens as the days left of it."""
    if d0 == d1:
        return parse_period(f"day:{d0.isoformat()}")
    if (d1 - d0).days > 366 * 3:
        raise BadPeriod("Pick at most 3 years.")
    end, kids, cur, days = d1 + timedelta(days=1), [], d0, (d1 - d0).days + 1
    while cur < end:
        if days <= 35:
            nxt, key, label = cur + timedelta(days=1), f"day:{cur.isoformat()}", f"{cur.month}/{cur.day}"
        elif days <= 183:
            first = cur - timedelta(days=cur.weekday())
            nxt, key, label = first + timedelta(days=7), f"week:{first.isoformat()}", f"{cur.month}/{cur.day}"
        else:
            first = cur.replace(day=1)
            nxt, key, label = date(cur.year + (cur.month == 12), cur.month % 12 + 1, 1), f"month:{cur.year}-{cur.month:02d}", f"{MONTHS[cur.month - 1][:3]} {cur.year}"
        if days > 35 and (cur > first or nxt > end):
            nxt = min(nxt, end)
            key = f"range:{cur.isoformat()}..{(nxt - timedelta(days=1)).isoformat()}"
        kids.append((key, label, _aware(cur), _aware(nxt)))
        cur = nxt
    word = lambda d, y: f"{d.strftime('%b')} {d.day}" + (f", {d.year}" if y else "")
    return {"key": f"range:{d0.isoformat()}..{d1.isoformat()}", "kind": "range", "label": f"{word(d0, d0.year != d1.year)} – {word(d1, True)}", "start": _aware(d0),
            "end": _aware(end), "children": kids, "parent": None}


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
            "moMin": 0.0, "laborCost": None, "reasons": {}, "speedSum": 0.0, "ratedSum": 0.0, "scrap": 0, "tpUnits": 0, "tpIdeal": 0.0,
            "cos": 0, "coMin": 0}


COVERAGE_MIN = 90   # % of planned production time with minute readings, below which availability is flagged


class _Kept(threading.local):
    """Worked out once per report and emptied at the start of each (each request's own: two reports can run at once)."""

    def __init__(self):
        self.windows, self.machines = {}, {}   # (line, first day, last day) → its not-planned windows; name → machine


_kept = _Kept()


def _machine(line):
    if line not in _kept.machines:
        _kept.machines[line] = Machine.objects.filter(name=line).first()
    return _kept.machines[line]


def _off_windows(m, a, b):
    """A line's not-planned windows over whole local days covering [a, b): worked out once per report for each day
    span and clipped by every bucket inside it (a month report asks for thousands of buckets)."""
    from types import SimpleNamespace

    from hmi.engine import planned_windows
    from plant.util import local
    d0, d1 = local(a).date(), local(b - timedelta(microseconds=1)).date()
    from plant import practice
    key = (practice.on(), m.pk, d0, d1)
    for (on, pk, x0, x1), got in _kept.windows.items():   # a longer span that has these days in it: the same windows
        if (on, pk) == key[:2] and x0 <= d0 and d1 <= x1:
            return got
    if key not in _kept.windows:
        lo = timezone.make_aware(datetime.combine(d0, datetime.min.time()), timezone.get_current_timezone())
        hi = timezone.make_aware(datetime.combine(d1 + timedelta(days=1), datetime.min.time()), timezone.get_current_timezone())
        if len(_kept.windows) > 2000:
            _kept.windows.clear()
        _kept.windows[key] = sorted(planned_windows(SimpleNamespace(machine=m, machine_id=m.pk, start=min(a, lo), end=max(b, hi))))
    return _kept.windows[key]


def planned_minutes(line, a, b):
    """Planned production time of a line between a and b, in minutes: its shifts on the plant calendar (Schedule),
    less breaks, lunch, the start-up allowance and breaks added for the day. Availability is measured against this,
    so minutes with no readings (a feed that went quiet during a stop) can't make a line look better."""
    m = _machine(line)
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


def missing_data(line, a, b, covered=None, known=()):
    """Where a line's machine data is missing: the stretches of planned production time between a and b with no
    minute readings for GAP_MIN minutes or more. ([{"from", "to", "min", "label"}] the longest GAPS_SHOWN in time
    order, how many more there are). covered: the stretches the line's readings in [a, b) cover, when they've been read
    already (Facts.covered). known: [(start, end)] someone has accounted for (known_spans), left out."""
    from hmi.engine import fmt_t, minus_planned
    from plant.util import local, strf
    m = _machine(line)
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
    qs = PpmReading.objects.filter(line=line).order_by("t")
    if covered is None:
        covered = stretches(qs.filter(t__gt=a, t__lte=b).values_list("t", flat=True))
    elif qs.filter(t=b).exists():   # (a reading is about the minute before it, so the one at the end belongs here too)
        covered = [*covered, [b, b]]
    # the holes between the stretches, each cut to the planned time it's in
    gaps, step, least = [], timedelta(minutes=1), timedelta(minutes=GAP_MIN)
    holes = list(zip([None, *(q for _, q in covered)], [*(p for p, _ in covered), None]))
    i = 0
    for s, e in planned:
        while i < len(holes) and holes[i][1] is not None and holes[i][1] <= s:
            i += 1
        for p, t in holes[i:]:
            if p is not None and p >= e:
                break
            frm, to = max(s, p) if p is not None else s, t - step if t is not None and t <= e else e
            if to - frm >= least:
                gaps.append((frm, to))
    if known:
        gaps = [x for s, e in gaps for x in minus_planned(s, e, known) if x[1] - x[0] >= least]
    top = sorted(sorted(gaps, key=lambda g: g[0] - g[1])[:GAPS_SHOWN])
    out = []
    for s, e in top:
        day = strf(local(s), "%a %-m/%-d")
        out.append({"from": s.isoformat(), "to": e.isoformat(), "min": round((e - s).total_seconds() / 60),
                    "label": f"{day} {fmt_t(s)} – {fmt_t(e)}" + ("" if local(e).date() == local(s).date() else f" ({strf(local(e), '%a %-m/%-d')})")})
    return out, len(gaps) - len(out)


def known_spans(line, a, b, stops):
    """[(start, end)] when a line's data is missing for a reason someone gave: a logged stop, or a dropout that was ignored."""
    from hmi.dropouts import ignored
    return sorted([(max(d["start_time"], a), min(d["end_time"], b)) for d in stops if d["line"] == line and d["start_time"] < b and d["end_time"] > a]
                  + [(max(s, a), min(e, b)) for s, e in ignored(line, a, b)])


def accounted(line, a, b, covered, spans):
    """Minutes of planned time in those spans with no reading: they count as known, so they don't make the readings incomplete."""
    from hmi.engine import minus_planned
    left, m = 0.0, _machine(line)
    cur = a
    for s, e in spans:   # each minute once, when spans overlap
        if m and e > max(s, cur):
            left += sum((q - p).total_seconds() for p, q in minus_planned(max(s, cur), e, [*_off_windows(m, a, b), *covered], shortest=0)) / 60
        cur = max(cur, e)
    return left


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


def _alike(cells, *keys):
    """The cells added up by the fields named: {(values): [readings, filters made, speeds added up]}."""
    out = {}
    for c in cells:
        x = out.setdefault(tuple(getattr(c, k) for k in keys), [0, 0, 0])
        x[0] += c.n
        x[1] += c.units
        x[2] += c.speed
    return out


def _throughput(facts, a, b, grp, total, row):
    """For each MO run: its target speed (the part's own speed in Part data, else the machine's rated speed), and
    throughput, the filters made while running against the filters that speed makes of the part in the same running
    minutes (speed ÷ speed-minutes per filter: the pleats the machine reported that minute, else the part's pleats in
    Part data, or the belt it takes on an mm/s machine). A part with its own speed also moves Speed's target for those minutes."""
    from plant import units
    from plant.util import own_speed
    rated, by_row = facts.rated, bool(grp and grp != "mo")
    for r in facts.runs(a, b):
        m = facts.machines.get(r.line)
        if not m or not rated.get(r.line):
            continue
        spec = facts.spec(r.part, m)
        target = own_speed(spec, r.line) or rated[r.line]
        run = [c for c in facts.cells(max(r.start, a), min(r.end, b), r.line) if c.run]
        for k, (n, u, _) in _alike(run, "pleats", *([grp] if by_row else [])).items():
            parts = [total] + ([row(k[1])] if by_row else [])
            if target != rated[r.line]:
                for x in parts:
                    x["ratedSum"] += n * (target - rated[r.line])   # Speed against this part's own speed
            pl = k[0] if k[0] and units.unit(m) == "ppm" else None
            if units.unit(m) == "ppm" and not (pl or (spec or {}).get("pleats")):
                continue   # no pleat count: its ideal can't be told (left out, not guessed)
            per = units.per_part(m, spec, pl)
            if not per:
                continue
            for x in parts:
                x["tpUnits"] += u
                x["tpIdeal"] += n * target / per   # filters per running minute at the target speed


def by_part(facts, a, b):
    """Each filter number run in the period: [{"part", "lines", "unit", "units", "run" (running minutes), "speed"
    (average running speed), "target" (its speed goal: the filter's own speed on that line, else the machine's
    rated speed), "speedPct", "perHr", "scrap", "lostSpeed" (filters the running minutes fell short of the goal)}],
    most filters first, and the ones running slower than their goal, most filters lost first."""
    from plant import units
    from plant.util import own_speed
    rated, out = facts.rated, {}
    for line, part, s, e, scrap in facts.runs(a, b):
        m = facts.machines.get(line)
        if not m or not part:
            continue
        spec = facts.spec(part, m)
        target = own_speed(spec, line) or rated.get(line) or 0
        x = out.setdefault(part, {"part": part, "lines": set(), "unit": units.short(m), "units": 0, "run": 0, "speedSum": 0.0,
                                  "targetSum": 0.0, "ideal": 0.0, "tpUnits": 0, "scrap": 0})
        x["lines"].add(line)
        x["scrap"] += scrap or 0
        cells = facts.cells(max(s, a), min(e, b), line)
        x["units"] += sum(c.units for c in cells)
        for (pleats,), (n, u, sp) in _alike([c for c in cells if c.run], "pleats").items():
            x["run"] += n
            x["speedSum"] += sp
            x["targetSum"] += n * target
            pl = pleats if pleats and units.unit(m) == "ppm" else None
            per = units.per_part(m, spec, pl) if (units.unit(m) != "ppm" or pl or (spec or {}).get("pleats")) else None
            if per and target:
                x["ideal"] += n * target / per
                x["tpUnits"] += u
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


def _counts(cells):
    """What a set of readings adds up to. A minute stopped during a planned break, lunch or start-up is not counted (same as
    the kiosk and hmi_downtime). "run" is the machine's run signal when it has one, otherwise speed above the stop speed
    (set each minute). runPlan: only the running minutes inside planned time, not between shifts (No shift) and not
    through a break or lunch, which planned time leaves out. runStart: running during start-up (planned time)."""
    from hmi.engine import NO_SHIFT
    x, speed = dict(obs=0, run=0, runPlan=0, runStart=0, units=0), 0
    for c in cells:
        x["units"] += c.units
        if c.run or not c.planned:
            x["obs"] += c.n
        if c.run:
            x["run"] += c.n
            speed += c.speed
            if not c.planned and c.shift__shift_name != NO_SHIFT:
                x["runPlan"] += c.n
            if c.startup:
                x["runStart"] += c.n
    return {**x, "ppmAvg": round(speed / x["run"], 1) if x["run"] else None}


def summarize(sc, a, b, stop_ppm, with_rows=True, labor=None, facts=None):
    """Totals for scope sc between a and b, and (with_rows) the same per child row. facts: the records of a period that
    has [a, b) as one of its parts, when they've been read already (reports/facts.py)."""
    f, g = _filters(sc)
    grp = (OPERATOR if sc.get("by") == "operator" else GROUP[sc["level"]]) if with_rows else None
    if facts is None:   # on its own (the shift report): planned time read fresh
        _kept.windows.clear()
        _kept.machines.clear()
        facts = Facts(f, g, a, b)
    rows, total = {}, _blank()

    def row(k):
        k = k if k not in (None, "") else "(none)"
        if k not in rows:
            rows[k] = _blank()
        return rows[k]

    # readings: minutes observed and running, filters made, average speed while running
    cells = None
    if sc["level"] != "mo":
        cells = facts.cells(a, b)
        total.update(_counts(cells))
        if with_rows:   # by stage (each line's stage, Maintenance › Machines): filters made and filters per running hour
            total["byStage"] = by_stage(facts, cells)
            total["byRecipe"] = by_recipe(cells)
            total["byPart"], total["slowParts"] = by_part(facts, a, b)
        if grp and grp != "mo":
            groups = {}
            for c in cells:
                groups.setdefault(getattr(c, grp) or None, []).append(c)
            for k, x in groups.items():
                row(k).update(_counts(x))
        # performance: the speed each running minute ran at, against that line's rated speed
        rated = facts.rated
        by_row = bool(grp and grp != "mo")
        for k, (n, _, speed) in _alike([c for c in cells if c.run], "line", *([grp] if by_row else [])).items():
            for x in [total] + ([row(k[1])] if by_row else []):
                x["speedSum"] += speed
                x["ratedSum"] += rated.get(k[0], 0) * n
        _throughput(facts, a, b, grp, total, row)
    # downtime, cut to the period
    for d in facts.stops:
        if d["start_time"] >= b or d["end_time"] <= a:
            continue
        m = _clip(a, b, d["start_time"], d["end_time"])
        reason = d["reason"] or "No reason given"
        total["down"] += m
        total["reasons"][reason] = total["reasons"].get(reason, 0) + m
        if grp:
            x = row(d[grp])
            x["down"] += m
            x["reasons"][reason] = x["reasons"].get(reason, 0) + m
    # changeovers, where each one ended (facts.changeovers)
    for c in facts.changeovers:
        if a <= c.end < b:
            for x in [total] + ([row(getattr(c, grp))] if grp else []):
                x["cos"] += 1
                x["coMin"] += c.mins
    if with_rows and sc["level"] in ("plant", "line"):
        total["coGrid"] = co_grid(facts, a, b)
    # operator QC checks and machine vision measurements
    for model, n_key, f_key in ((QCCheck, "qc", "qcFail"), (AutoQC, "aq", "aqFail")):
        for k, n, fails in facts.checks(model, grp, a, b):
            for x in [total] + ([row(k)] if grp else []):
                x[n_key] += n
                x[f_key] += fails
    # MO runs: an MO run counts as finished in the period it ended in; its filters, scrap and time are shared out over
    # the periods it ran in (by time), so a run over two days puts each day's share of its scrap on that day
    for r in facts.mo_runs:
        if r["start_time"] >= b or r["end_time"] <= a:
            continue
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
        for sh, n in facts.live:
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
        _labor(sc, cells, total, rows, grp, labor)
    # planned production time (plant and line scopes): availability against it, and how much of it had readings
    if sc["level"] in ("plant", "line") and sc.get("who") is None:   # (a person's share of a line's planned time isn't known)
        lines = [sc["line"]] if sc["level"] == "line" else sorted({c.line for c in cells})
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
    speed_units = {ln: short(facts.machines[ln]) for ln in {c.line for c in cells or ()} if ln in facts.machines}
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
            line = k_line.get(id(x))
            if x["coverage"] < COVERAGE_MIN:   # minutes with no reading that are in a stop, or in a dropout someone ignored, are accounted for
                known = {ln: known_spans(ln, a, upto, facts.stops) for ln in ([line] if line else planned)}
                more = sum(accounted(ln, a, upto, facts.covered.get(ln, []), k) for ln, k in known.items())
                x["coverage"] = round(min(100.0, 100 * (x["obs"] + more) / x["planned"]), 1)
            x["lowCoverage"] = x["coverage"] < COVERAGE_MIN
            if x["lowCoverage"] and line:
                x["gaps"], x["gapsMore"] = missing_data(line, a, upto, facts.covered.get(line, []), known[line])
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


def downtime_intel(sc, a, b, labor=None, facts=None):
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
    for d in facts.stops if facts else Downtime.objects.filter(start_time__lt=b, end_time__gt=a, **g).values(
            "line", "reason", "start_time", "end_time", "shift__shift_name"):
        if d["start_time"] >= b:
            continue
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
    whole = facts and sc["level"] in ("plant", "line") and sc.get("who") is None   # (else the readings on hand are only part of the line's)
    for ln, m in line_down.items():
        ran = [c for c in facts.cells(a, b, ln) if c.run] if whole else []
        agg = {"u": sum(c.units for c in ran), "n": sum(c.n for c in ran)} if whole else PpmReading.objects.filter(t__gte=a, t__lt=b, line=ln, run=True).aggregate(u=Sum("units"), n=Count("id"))
        if agg["n"]:
            lost += m * (agg["u"] or 0) / agg["n"]
    repeats = sorted((dict(y, min=round(y["min"], 1), last=y["last"].isoformat()) for y in by_line_reason.values()
                      if y["n"] >= REPEAT and y["reason"] != "No reason given"), key=lambda y: (-y["n"], -y["min"]))
    return {"pareto": pareto[:20], "repeats": repeats[:20], "lostFilters": round(lost), "total": round(total, 1),
            "wages": round(wages, 2) if plan else None, "repeatAt": REPEAT}


def _labor(sc, cells, total, rows, grp, labor):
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
    for (line, shift), (n, _, _) in _alike(cells, "line", "shift__shift_name").items():
        c = n / 60 * rate(line, shift)
        total["laborCost"] += c
        if grp == "line":
            rows.setdefault(line or "(none)", _blank())
            rows[line or "(none)"]["laborCost"] = (rows[line or "(none)"]["laborCost"] or 0) + c
        elif grp == "shift__shift_name":
            k = shift or "(none)"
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
    _kept.windows.clear()   # planned time read fresh for each report (the schedule may have changed)
    _kept.machines.clear()
    from plant import oldrecords
    whole = parse_period(period)
    sc, per = parse_scope(scope), oldrecords.clip(whole)   # (days before Supervisor › Rules › Old records are left out)
    if by == "operator":
        sc["by"] = "operator"
    if who is not None:
        sc["who"] = str(who)[:120]
    first, last = whole["start"].date(), (whole["end"] - timedelta(hours=12)).date()   # what the From and To boxes show
    stop = PlantSettings.load().config["rules"].get("stopPpm", 5)
    labor = None
    if lead and not sc.get("by") and sc.get("who") is None:   # crew wages are per line and shift, never per person
        from labor.plan import LaborPlanView
        plan = LaborPlanView.current()
        if plan:
            nums = {s.name: i + 1 for i, s in enumerate(Shift.objects.all())}
            labor = (plan, nums)
    f, g = _filters(sc)
    facts = Facts(f, g, per["start"], per["end"], [a for _, _, a, _ in per["children"]])
    total, rows = summarize(sc, per["start"], per["end"], stop, True, labor, facts)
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
        from plant.mofamily import shown   # (by the S2K MO of the machine's stage; the records keep the order's)
        m, known = facts.machines.get(sc["line"]), {}
        for k in sorted(rows):
            out_rows.append({"key": f"mo:{sc['line']}|{sc['shift']}|{k}", "label": f"MO {shown(k, '', m.stage if m else 's1', known)[0]}", **rows[k]})
    # chart: the scope's totals in each part of the period
    buckets = []
    now = timezone.now()
    for key, label, a, b in per["children"]:
        if a > now:
            buckets.append({"key": key, "label": label, "future": True})
            continue
        t, _ = summarize(sc, a, b, stop, False, None, facts)
        buckets.append({"key": key, "label": label, "units": t["units"], "uptime": t["uptime"], "down": t["down"], "obs": t["obs"],
                        "qcFail": t["qcFail"] + t["aqFail"], "oee": t["oee"], "perf": t["perf"], "tput": t["tput"]})
    if not lead:
        total.pop("laborCost", None)
        for r in out_rows:
            r.pop("laborCost", None)
            r.pop("laborPerUnit", None)
    di = downtime_intel(sc, per["start"], min(per["end"], now), labor, facts)
    if not lead:
        di.pop("wages", None)
    return {"downtime": di, "alarms": alarm_intel(sc, per["start"], min(per["end"], now)), "scope": {"key": sc["key"], "level": sc["level"], "label": sc["label"], "crumbs": scope_crumbs(sc),
                                      "by": sc.get("by") or "", "who": sc.get("who")},
            "period": {"key": per["key"], "hidden": per["hidden"].isoformat() if per.get("hidden") else "", "kind": per["kind"], "label": per["label"], "crumbs": period_crumbs(per),
                       "week": per.get("week") or (f"week:{per['start'].date().isoformat()}" if per["kind"] == "day" else None),
                       "from": first.isoformat(), "to": last.isoformat(), "start": per["start"].isoformat(), "end": per["end"].isoformat()},
            "total": total, "rows": out_rows, "buckets": buckets, "labor": bool(labor), "stopPpm": stop,
            "drill": {"rows": sc["level"] != "mo" or sc.get("by") == "operator", "buckets": per["kind"] != "day"}}


def co_grid(facts, a, b):
    """How many changeovers each machine had on each shift: {"shifts": [names], "rows": [{"line", "n": [one per shift], "total", "mins"}]}."""
    got = [c for c in facts.changeovers if a <= c.end < b]
    names = [s.name for s in Shift.objects.all()]
    of = lambda c: c.shift__shift_name or "No shift"
    names = [n for n in names if any(of(c) == n for c in got)] + sorted({of(c) for c in got} - set(names))
    return {"shifts": names, "rows": [{"line": ln, "n": [sum(1 for c in got if c.line == ln and of(c) == n) for n in names],
                                       "total": sum(1 for c in got if c.line == ln), "mins": sum(c.mins for c in got if c.line == ln)}
                                      for ln in sorted({c.line for c in got})]}


def by_stage(facts, cells):
    """[{"stage", "label", "units", "run" (running minutes), "perHr" (filters per running hour), "lines"}] in stage order,
    from the scope's machine readings."""
    from plant.models import STAGES
    out = {}
    for c in cells:
        m = facts.machines.get(c.line)
        x = out.setdefault((m.stage if m else "") or "s1", {"units": 0, "run": 0, "lines": set()})
        x["units"] += c.units
        x["run"] += c.n if c.run else 0
        x["lines"].add(c.line)
    return [{"stage": k, "label": lbl, "units": out[k]["units"], "run": out[k]["run"], "lines": sorted(out[k]["lines"]),
             "perHr": round(out[k]["units"] / out[k]["run"] * 60) if out[k]["run"] else None}
            for k, lbl in STAGES if k in out]


def by_recipe(cells):
    """[{"line", "recipe", "units", "run" (running minutes), "perHr"}], most filters first: what was made with each
    recipe loaded (the machine's recipe every minute; blank when it doesn't report one)."""
    got = {}
    for c in cells:
        if c.recipe:
            x = got.setdefault((c.line, c.recipe), [0, 0])
            x[0] += c.units
            x[1] += c.n if c.run else 0
    return [{"line": line, "recipe": recipe, "units": u, "run": n, "perHr": round(u / n * 60) if n else None}
            for (line, recipe), (u, n) in sorted(got.items(), key=lambda x: (-x[1][0], x[0]))[:60]]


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
    for line, source, start, end, code, text in qs.order_by("start").values_list("line", "source", "start", "end", "code", "text"):
        x = lines.setdefault(line, {"line": line, "inAlarm": 0.0, "events": 0, "gapMin": 0.0})
        if source == "log":
            if not a <= start < b:
                continue
            x["events"] += 1
            k = code or text[:60] or "(no code)"
            t = top.setdefault((line, k), {"code": k, "text": text, "n": 0, "lines": set()})   # (the same code can mean something else on another line)
            t["n"] += 1
            t["lines"].add(line)
            t["text"] = text or t["text"]   # as last described
            continue
        mins = max(0.0, (min(end or b, b) - max(start, a)).total_seconds() / 60)
        x["inAlarm" if source == "alarm" else "gapMin"] += mins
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
