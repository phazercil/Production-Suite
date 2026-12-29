"""Filters made against the goal, for the Operator Kiosk's run screen (e.g. 580 / 600).

The goal is what the target speed makes of the part in every minute of production time so far: the part's own speed
(Quality › Filter catalog › Speed goal) or else the machine's rated speed (Maintenance › Machines), divided by the speed-minutes one filter
takes (the pleats per filter the machine reported that minute, else the part's pleats; parts per minute and mm/s
machines as in plant/units.py). A minute stopped still counts towards the goal, so downtime and slow running both show
as filters behind; a planned minute (break, lunch, start-up, not scheduled) doesn't, unless the line ran in its
start-up (hmi/startup.py). A stopped changeover minute doesn't
count (the changeover has its own goal), but a minute making filters always does: an inkjet changeover is part of the
new MO's run, and filters made between runs of a full changeover count in the shift's goal. And a minute whose pleats per filter can't be told is left out, not guessed: the same
rules as throughput in the reports (reports/engine.py _throughput)."""
from django.db.models import Q

from plant import units
from plant.util import own_speed, part_spec, strf

from .models import MoRun, PpmReading


def missing_before(sh):
    """{reading's time: minutes with no reading just before it} in a shift log. The counter goes on while no data comes
    (a network outage, a server restart), so the reading after it has all those minutes' filters."""
    out, was = {}, None
    for t in PpmReading.objects.filter(shift=sh).order_by("t").values_list("t", flat=True):
        n = round((t - was).total_seconds() / 60) - 1 if was else 0
        if n > 0:
            out[t] = n
        was = t
    return out


def caught_up(g, units, missing):
    """The goal for a minute that also has the filters of `missing` minutes with no data before it: those are taken as made at
    goal, up to what the goal makes in that time, so an outage is neither time lost nor speed gained."""
    return g + min(max(0.0, (units or 0) - g), g * missing)


def lost(out, g, r):
    """Where a minute's shortfall went: a stopped minute's to downtime, a running minute's to speed (below goal; above
    it, speed gained some back). Together they're the goal less filters made."""
    k = "lostSpeed" if r.get("run") else "lostDown"
    out[k] = out.get(k, 0.0) + g - (r.get("units") or 0)


def lost_words(out):
    """Rounded, with the kiosk's line: 'Lost 410 to downtime, 152 to speed'."""
    d, s = int(round(out.pop("lostDown", 0.0))), int(round(out.pop("lostSpeed", 0.0)))
    out["lostDown"], out["lostSpeed"] = max(0, d), s
    bits = [f"{max(0, d):,} to downtime"] + ([f"{s:,} to speed"] if s > 0 else [f"{-s:,} gained back by speed"] if s < 0 else [])
    out["lostWords"] = "Lost " + ", ".join(bits) if d > 0 or s > 0 else ("Ahead: " + bits[-1] if s < 0 else "")
    return out


def has_goal(machine):
    """Whether filters made are shown against a goal on this machine: every Stage 1 line, and a belt line at any stage
    (John Sr as End Bands: its goal is belt speed over filter size, whatever is done to the filter). Other later-stage
    machines show their share of the order instead."""
    from .machinedata import is_belt
    from .stagework import is_stage
    return bool(machine) and (not is_stage(machine) or is_belt(machine))


def filter_goal(sh, now):
    """{"made", "goal", "behind", "moMade", "moGoal", "moBehind", "perMin", "series"} for a running shift log (None when there's
    no rated speed or nothing to measure yet: see why_no_goal). perMin is the current MO's goal in filters per minute.
    With no MO all shift the line is still producing: the shift's goal is counted at the pleats per filter the machine
    reports."""
    m = sh.machine
    from . import belt, machinedata
    if m and machinedata.is_belt(m):   # a belt line: set speed ÷ (filter + maximum gap), no pleats or part data
        return belt.goal(sh, now)
    rated = float(m.ppm or 0) if m else 0.0
    if not rated:
        return None
    runs = [(r.start_time, r.end_time, r.item, False) for r in MoRun.objects.filter(shift=sh)]
    if sh.mo:
        runs.append((sh.mo_start or sh.start, now, sh.mo.part, True))
    no_mo = not runs and not sh.co   # running with no MO all shift: still production, counted at the machine's pleats
    try:
        override = float((sh.override or {}).get("pleats") or 0) or None   # pleats per filter typed on the kiosk for this run
    except (TypeError, ValueError):
        override = None
    ppm = units.unit(m) == "ppm"
    specs, out, last, seen = {}, {"made": 0, "goal": 0.0, "moMade": 0, "moGoal": 0.0, "perMin": None, "series": []}, None, None

    def per_min(part, pleats):
        if part not in specs:   # looked up once, not again for every minute of the shift
            specs[part] = (part_spec(part, stage=m.stage if m else None) if part else None) or {}
        spec = specs[part]
        if ppm and not (pleats or spec.get("pleats")):
            return None   # no pleat count: no goal for this minute
        per = units.per_part(m, spec, pleats)
        return (own_speed(spec, m.name) or rated) / per if per else None

    since = min([a for a, _, _, _ in runs] or [sh.start])
    if ppm and m:   # a machine that sends its pleats per filter only when it changes: the count it sent last still holds
        seen = last_pleats(m, since)
    from .startup import ran_in_startup
    missing = missing_before(sh)
    qs = PpmReading.objects.filter(shift=sh, t__gt=since)
    for r in qs.filter(Q(planned=False) | ran_in_startup()).order_by("t").values("t", "units", "pleats", "run"):   # running in start-up counts
        if r["pleats"] and ppm:
            seen = r["pleats"]   # the pleats per filter the machine reported last (a stopped minute keeps it)
        hit = next((x for x in runs if x[0] < r["t"] <= x[1]), None)
        if not hit:
            if not r["units"] and not no_mo:
                continue   # a stopped changeover minute: the changeover has its own goal
            # filters made between two runs (running out the old filter, or the new one before Finish), or running
            # with no MO: they're production, so the shift's goal counts the minute too, at the nearest run's part
            # (with no MO, at the pleats per filter the machine reports; a stopped minute then counts as downtime)
            near = min(runs, key=lambda x: min(abs((x[0] - r["t"]).total_seconds()), abs((x[1] - r["t"]).total_seconds()))) if runs else None
            g = per_min(near[2] if near else None, (r["pleats"] or seen) if ppm else None)
            if g is not None:
                g = caught_up(g, r["units"], missing.get(r["t"], 0))
                out["goal"] += g
                out["made"] += r["units"]
                lost(out, g, r)
                out["series"].append((r["t"], out["made"], out["goal"]))
            continue
        pleats = (override if hit[3] else None) or (r["pleats"] if ppm else None)
        if hit[3]:
            last = pleats
        g = per_min(hit[2], pleats)
        if g is None:
            continue
        g = caught_up(g, r["units"], missing.get(r["t"], 0))
        out["goal"] += g
        out["made"] += r["units"] or 0
        lost(out, g, r)
        if hit[3]:
            out["moGoal"] += g
            out["moMade"] += r["units"] or 0
        out["series"].append((r["t"], out["made"], out["goal"]))   # the shift so far, minute by minute (the kiosk's QTY chart)
    if sh.mo:
        out["perMin"] = per_min(sh.mo.part, override or last)   # at the pleats per filter it's running now
    if not out["goal"]:
        return None
    for k in ("goal", "moGoal"):
        out[k] = int(round(out[k]))
    out["behind"] = max(0, out["goal"] - out["made"])
    out["moBehind"] = max(0, out["moGoal"] - out["moMade"])
    out["perMin"] = round(out["perMin"], 1) if out["perMin"] else None
    return lost_words(out)


def last_pleats(m, before):
    """The pleats per filter the machine reported last before a time (None when it never has)."""
    return PpmReading.objects.filter(machine=m, pleats__isnull=False, t__lte=before).order_by("-t").values_list("pleats", flat=True).first()


def why_no_goal(sh):
    """Why there's no goal to show yet, in the operator's words."""
    m = sh.machine
    from . import belt, machinedata
    if m and machinedata.is_belt(m):
        return belt.why_no_goal(sh)
    if not (m and m.ppm):
        return f"No goal: {sh.line} has no rated speed (Maintenance › Machines)."
    readings = PpmReading.objects.filter(shift=sh)
    if readings.exists() and not readings.filter(planned=False).exists():   # nothing but planned time so far (start-up)
        from django.utils import timezone

        from hmi.engine import planned_for_tick
        from plant.util import local
        now = timezone.now()
        w = next(((b, k) for a, b, k in planned_for_tick(sh, now) if a <= now <= b), None)
        if w:
            return (f"{w[1]} until {strf(local(w[0]), '%-I:%M %p')}: planned time, so the goal starts counting then, "
                    "or as soon as the line runs.")
        return "Planned time so far this shift (start-up, break): the goal starts counting once it ends."
    from hmi.machinedata import is_belt
    if not is_belt(m) and ((m.feed_src or {}).get("fields") or {}).get("filterMm"):   # belt inputs wired, belt goal off
        return (f"No goal yet: {sh.line}'s belt inputs are wired, but its goal is still worked out from pleats. In Admin › "
                f"Connections › Machine data, on {sh.line}'s card set Goal worked out from to Belt: set speed ÷ (filter + maximum gap).")
    if not sh.mo and not MoRun.objects.filter(shift=sh).exists():
        if not PpmReading.objects.filter(machine=m, pleats__isnull=False).exists():
            return (f"No goal yet: scan an MO. {sh.line} doesn't send its pleats per filter, so there's no goal without an MO "
                    "(map its pleats in Admin › Connections › Machine data to count one).")
        return ("No goal yet: scan an MO, or have the machine send its pleats per filter "
                "(Admin › Connections › Machine data) so the goal can be counted without one.")
    return "No goal yet: the filter has no pleats per filter (Quality › Filter catalog), and the machine doesn't send it."
