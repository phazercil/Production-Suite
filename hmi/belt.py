"""Belt lines (Admin › Connections › Machine data › Goal worked out from: Belt), such as John Sr: whole filters ride a belt and are cut
apart at the gap between them, so there are no pleats. Its rate is the belt speed in mm/s:

  goal filters per minute = set speed (mm/s) × 60 ÷ (filter size + maximum gap)

using the maximum acceptable gap, so a line holding any gap in range can reach 100%. Set speed and filter size come
from the machine's recipe (its report table), so no MO or part data is needed. Each minute (called by the ticker):
  - the goal rate in force is kept as a period in the machine errors table (source "rate"), so a past shift's goal
    line can be drawn; no set speed or filter size: no goal, never a guess;
  - the gap: sent only when it changes, so gaps are counted from the filters made while the latest gap is out of
    range. 5 or more in a row out of range warns the operator and opens a period (source "gap", for reports); fewer
    don't (one double-size gap is a missed filter). A gap back in range clears it at once;
  - the filter size the recipe says is checked against the belt travelled per filter, less the gap, over the last
    few minutes (flagged when off by more than the line's setting; blank: off);
  - the biggest step the counter can take this minute: a jump far beyond what the line could make (the logger
    switching counters) isn't counted (hmi/engine.py)."""
from datetime import timedelta

from plant.util import ms

from . import machinedata
from .models import MachineError

RUN_OUT = 5            # filters in a row with the gap out of range before the operator is warned
WINDOW_MIN = 5         # minutes of 10-second reports the filter-size check looks at
MIN_FILTERS = 5        # ... and the fewest filters it needs to say anything
JUMP_FACTOR = 10       # a counter step more than this many times the line's top rate isn't filters made
JUMP_FLOOR = 50        # (and never less than this per minute)


def cfg(m):
    return {"on": False, "minGap": 15.0, "maxGap": 20.0, "sizeTol": None, **(((m.feed_src or {}).get("belt")) or {})}


def num(v):
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return n if n == n else None


def rate_of(set_speed, filter_mm, max_gap):
    """Goal filters per minute, or None when set speed or filter size is missing."""
    if not set_speed or set_speed <= 0 or not filter_mm or filter_mm <= 0:
        return None
    return set_speed * 60 / (filter_mm + (max_gap or 0))


def _open(m, source):
    return MachineError.objects.filter(line=m.name, source=source, end__isnull=True).order_by("-start").first()


def _keep_rate(m, rate, words, t):
    cur = _open(m, "rate")
    if cur and rate is not None and abs(float(cur.code or 0) - rate) < 1e-6:
        return
    if cur:
        cur.end = t
        cur.save(update_fields=["end"])
    if rate is not None:
        MachineError.objects.create(machine=m, line=m.name, start=t, code=f"{rate:.6f}", text=words, source="rate")


def collect(m, s, prev, t):
    """One minute of a belt line. s: the minute's sample (None when the feed is down). prev: what was kept last
    minute. Returns (state to keep, what the screens show). Adds s["countCap"]."""
    c = cfg(m)
    x = dict(prev or {})
    if s is None:
        return x, x.get("show") or {}
    ex = s.get("extra") or {}
    set_speed, filter_mm = num(ex.get("setSpeed")), num(ex.get("filterMm"))
    lo, hi = float(c["minGap"]), float(c["maxGap"])
    rate = rate_of(set_speed, filter_mm, hi)
    _keep_rate(m, rate, f"{set_speed:g} mm/s ÷ ({filter_mm:g} mm filter + {hi:g} mm gap)" if rate else "", t)

    # the counter can't go up by more than the line could make since it was last read
    elapsed = max(1.0, (ms(t) - x["cntAt"]) / 60000) if x.get("cntAt") else 1.0
    top = (set_speed * 60 / filter_mm) if set_speed and filter_mm else None
    if top:
        s["countCap"] = max(JUMP_FLOOR, JUMP_FACTOR * top) * elapsed
    x["cntAt"] = ms(t)

    # the reports since last minute, in the order they came: gap changes, filters made, seconds in cycle, belt speed
    events = []
    for slot in ("gap", "made", "runSec", "ppm"):
        if slot not in machinedata.slot_fields(m):
            continue
        rows, mark = machinedata.rows_since(m, slot, _mark(x.get(slot + "Mark")))
        x[slot + "Mark"] = _keep(mark)
        events += [(r[0], r[1], slot, r[2]) for r in rows]
    if x.get("gap") is None and "gap" in machinedata.slot_fields(m):
        x["gap"] = num(machinedata.newest(m, "gap"))
    events.sort(key=lambda e: e[0])   # one newest-row column for every input: its values order them all
    speed = num(x.get("speed")) or num(s.get("ppm"))
    dist = made = 0.0
    for _, when, slot, v in events:
        n = num(v)
        if n is None:
            continue
        when = when or t
        if slot == "ppm":
            speed = n
        elif slot == "runSec":
            dist += (speed or 0) * n
        elif slot == "made":
            made += n
            if x.get("gap") is not None and not lo <= x["gap"] <= hi:
                x["outN"] = (x.get("outN") or 0) + n
                if x["outN"] >= RUN_OUT and not _open(m, "gap"):
                    start = from_ms(x.get("outSince")) or when
                    MachineError.objects.create(machine=m, line=m.name, start=start, code=f"{x['gap']:g} mm",
                                                text=_gap_words(x["gap"], lo, hi), source="gap")
        elif slot == "gap":
            was_out = x.get("gap") is not None and not lo <= x["gap"] <= hi
            x["gap"] = n
            if lo <= n <= hi:
                x["outN"], x["outSince"] = 0, None
                cur = _open(m, "gap")
                if cur:
                    cur.end = when
                    cur.save(update_fields=["end"])
            else:
                if not was_out:
                    x["outN"], x["outSince"] = 0, ms(when)
                cur = _open(m, "gap")
                if cur and cur.code != f"{n:g} mm":
                    cur.code, cur.text = f"{n:g} mm", _gap_words(n, lo, hi)
                    cur.save(update_fields=["code", "text"])
    x["speed"] = speed

    # filter size check: belt travelled per filter, less the gap, over the last few minutes
    win = [w for w in (x.get("win") or []) if w[0] > ms(t - timedelta(minutes=WINDOW_MIN))]
    if dist or made:
        win.append([ms(t), dist, made])
    x["win"] = win
    d_sum, m_sum = sum(w[1] for w in win), sum(w[2] for w in win)
    measured = (d_sum / m_sum - (x.get("gap") or 0)) if m_sum >= MIN_FILTERS and d_sum > 0 else None
    tol = num(c.get("sizeTol"))
    size_off = bool(measured is not None and filter_mm and tol is not None and abs(measured - filter_mm) > tol)

    gap = x.get("gap")
    out = gap is not None and not lo <= gap <= hi
    x["show"] = {"gap": gap, "min": lo, "max": hi, "out": out, "outN": int(x.get("outN") or 0) if out else 0,
                 "warn": bool(out and (x.get("outN") or 0) >= RUN_OUT), "rate": round(rate, 2) if rate else None,
                 "set": set_speed, "filterMm": filter_mm, "measured": round(measured) if measured is not None else None,
                 "sizeOff": size_off, "tol": tol}
    return x, x["show"]


def _gap_words(gap, lo, hi):
    return f"Gap {gap:g} mm, outside {lo:g}–{hi:g} mm"


def _mark(v):
    """A kept mark back to what the table compares with (times are kept as text)."""
    if isinstance(v, dict) and "t" in v:
        from datetime import datetime
        return datetime.fromisoformat(v["t"])
    return v


def _keep(v):
    """A mark as JSON can keep it."""
    from datetime import datetime
    if isinstance(v, datetime):
        return {"t": v.replace(tzinfo=None).isoformat()}
    return v


def from_ms(v):
    from plant.util import from_ms as f
    return f(v) if v else None


# ------------------------------------------------------------------ the goal line
def rates_between(m, a, b):
    """[(start, end or None, filters per minute)] in force between a and b."""
    return [(r.start, r.end, float(r.code)) for r in MachineError.objects.filter(line=m.name, source="rate", start__lt=b)
            .exclude(end__lte=a).order_by("start")]


def rate_at(rates, t):
    for a, b, r in reversed(rates):
        if a < t and (b is None or t <= b):
            return r
    return None


def goal(sh, now):
    """The filters-made-against-goal figures (as hmi/filtergoal.py's) for a belt line: each production minute's goal is
    the rate in force then; a minute with no rate (no set speed or filter size) is left out, not guessed."""
    from django.db.models import Q

    from .models import PpmReading
    from .startup import ran_in_startup
    m = sh.machine
    rates = rates_between(m, sh.start, now)
    if not rates:
        return None
    mo_since = (sh.mo_start or sh.start) if sh.mo else None
    out = {"made": 0, "goal": 0.0, "moMade": 0, "moGoal": 0.0, "perMin": None, "series": []}
    from .filtergoal import caught_up, missing_before
    missing = missing_before(sh)
    qs = PpmReading.objects.filter(shift=sh, t__gt=sh.start)
    for r in qs.filter(Q(planned=False) | ran_in_startup()).order_by("t").values("t", "units", "run"):
        g = rate_at(rates, r["t"])
        if g is None:
            continue
        g = caught_up(g, r["units"], missing.get(r["t"], 0))
        out["goal"] += g
        out["made"] += r["units"] or 0
        from .filtergoal import lost
        lost(out, g, r)
        if mo_since and r["t"] > mo_since:
            out["moGoal"] += g
            out["moMade"] += r["units"] or 0
        out["series"].append((r["t"], out["made"], out["goal"]))
    if not out["goal"]:
        return None
    cur = rate_at(rates, now) or (rates[-1][2] if rates[-1][1] is None else None)
    for k in ("goal", "moGoal"):
        out[k] = int(round(out[k]))
    out["behind"] = max(0, out["goal"] - out["made"])
    out["moBehind"] = max(0, out["moGoal"] - out["moMade"])
    out["perMin"] = round(cur, 2) if cur else None
    from .filtergoal import lost_words
    return lost_words(out)


def why_no_goal(sh):
    m = sh.machine
    return (f"No goal yet: {m.name} hasn't sent its set speed and filter size (Admin › Integrations › Connector builder: "
            "Belt: set speed, Belt: filter size). The count goes on without a goal.")
