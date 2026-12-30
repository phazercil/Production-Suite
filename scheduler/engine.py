"""Scheduling engine.

Takes the jobs people placed on the board and works out when each one really runs:
- run time comes from the cost sheet rate for the part on that machine, slowed by the machine's
  downtime %, with extra pieces for its scrap %;
- a changeover is added when the part changes (and before the first run, if set);
- runs only use shift time, pausing through breaks and lunches;
- End Band, Arts & Crafts and Glue Bead may run alongside Stage 1 but are held back just enough
  that their share of the order never passes Stage 1's (they never run out of parts).

After any change, `refresh_floor_queue` writes each Stage 1 machine's run order onto the MOs,
which is what the Operator Kiosk shows as "Up next".
"""
import json
import math

from django.db import transaction

from plant.models import MO, STAGE_ORDER, Machine, PlantSettings, Shift, inkjet_only, part_key
from plant.schedule import book
from plant.util import DAY, HOUR, MIN, Catalog, add_days_ms, at_local_minutes, from_ms, hm, is_lunch, local, ms, now, sod_ms

from .models import Job

STAGE_NAMES = {"s1": "Stage 1", "eb": "End Band", "ac": "Arts & Crafts", "gb": "Glue Bead"}


def fmt_dt(t):
    d = local(from_ms(t))
    return d.strftime("%a ") + f"{d.month}/{d.day} {d:%H:%M}"


def fmt_n(n):
    return f"{round(n):,}"


# ------------------------------------------------------------------ world snapshot
def load_world(jobs_override=None):
    st = PlantSettings.load()
    shifts = []
    for sh in Shift.objects.prefetch_related("breaks", "variants"):
        shifts.append({"id": sh.id, "name": sh.name, "start": sh.start, "end": sh.end, "days": list(sh.days or []),
                       "breaks": [{"label": b.label, "start": b.start, "end": b.end} for b in sh.breaks.all()],
                       "variants": [{"name": v.name, "from": v.date_from.isoformat(), "to": v.date_to.isoformat(), "start": v.start,
                                     "end": v.end, "days": list(v.days or []), "breaks": list(v.breaks or [])} for v in sh.variants.all()]})
    machines = []
    from plant import units
    for m in Machine.objects.prefetch_related("shifts"):
        machines.append({"id": m.id, "name": m.name, "stage": m.stage, "mode": m.speed_mode, "ppm": m.ppm, "rate": m.rate,
                         "scrap": m.scrap_pct, "downtime": m.downtime_pct, "changeover": m.changeover_min, "lunchShifts": list(m.lunch_shifts or []),
                         "shifts": [s.id for s in m.shifts.all()], "active": m.active, "color": m.color, "code": m.code,
                         "unit": m.speed_unit, "mmPerPart": m.mm_per_part, "travel": m.travel_side, "gap": units.gap(m)})
    # Open orders take time on the board. A closed MO has finished Stage 1 at the pleater: it no longer holds a
    # Stage 1 slot, but any End Band / Arts & Crafts / Glue Bead work already on the board stays scheduled.
    from django.db.models import Q
    from plant import specs as on_file
    several = on_file.shared_all()   # a number more than one filter has: the planner says which (plant.mofamily.pick_filter)
    mos = {}
    later = Job.objects.filter(Q(op__in=["eb", "ac", "gb", "pk"]) | Q(part__gt=1)).values("mo_id")   # (or the rest of a split Stage 1)
    # An S2K order's stage MOs (1MG…, 2MG…) are shown as stages of their order MO, not as orders of their own.
    for mo in MO.objects.filter(Q(status="OPEN") | Q(status="CLOSE", pk__in=later), parent__isnull=True).prefetch_related("stage_mos"):
        kids = {c.stage: c for c in mo.stage_mos.all() if c.stage}
        mos[mo.id] = {"id": mo.id, "mo": mo.s2k_number, "part": mo.part, "ordered": mo.ordered_part,
                      "filters": [{"pid": x.pid, "name": x.part, "cust": ", ".join(on_file.customers(x)), "on": bool(mo.ordered_part) and part_key(x.part) == part_key(mo.part)}
                                  for x in several.get(part_key(mo.asked), [])], "qty": mo.qty, "due": ms_from_date(mo.due), "pleats": mo.pleats,
                      "ops": mo.ops or {"s1": True}, "pending": mo.source == "pending", "itemUid": mo.item_uid, "status": mo.status, "produced": mo.produced,
                      "rollsPlan": mo.rolls_plan, "rollsUsed": mo.rolls_used,
                      "scrapped": mo.scrap, "net": max(0, mo.produced - mo.scrap),
                      "example": mo.example, "stageQty": dict(mo.stage_qty or {}),
                      "stageMos": {**{st: {"mo": c.s2k_number, "part": c.part, "left": c.remaining, "closed": c.status != "OPEN"} for st, c in kids.items()},
                                   **({mo.stage: {"mo": mo.s2k_number, "part": mo.asked, "left": mo.remaining}} if mo.stage else {})}}
    if jobs_override is not None:
        jobs = jobs_override
    else:
        jobs = {j.key: {"id": j.key, "moId": j.mo_id, "op": j.op, "machineId": j.machine_id, "reqStart": ms(j.req_start),
                        "part": j.part, "follow": j.follow, "split": {"mode": j.split_mode, "at": ms(j.split_at) if j.split_at else None, "qty": j.split_qty, "base": j.split_base}
                        if j.split_mode else None,
                        "wip": {"started": ms(j.wip_started) if j.wip_started else None, "qty": j.wip_qty,
                                "done": ms(j.wip_done) if j.wip_done else None, "by": j.wip_by,
                                "now": bool(j.wip_lane)} if j.wip_started or j.wip_qty else None}
                for j in Job.objects.all()}
    from hmi.models import ShiftRun  # local import: hmi depends on scheduler
    live = list(ShiftRun.objects.filter(active=True, mo__isnull=False, machine__isnull=False).select_related("machine", "mo"))
    running = {r.mo_id: r.machine_id for r in live if r.machine.stage == "s1"}   # {MO: the pleater it is on}
    cfg = {"shifts": shifts, "machines": machines, "coSamePart": st.planner.get("coSamePart", False),
           "coFirst": st.planner.get("coFirst", True), "useLabor": st.planner.get("useLabor", True) is not False,
           "inkjetBases": list(st.planner.get("inkjetBases") or []), "inkjetMin": float(st.planner.get("inkjetMin") or 0),
           "coHistory": bool(st.planner.get("coHistory")), "runHistory": st.planner.get("runHistory", True) is not False,
           "toolSets": st.planner.get("toolSets") or {}}   # how many of each screw and helix set there are (scheduler/tooling.py)
    if cfg["coHistory"]:   # how long each line's part-to-part changeovers really took (scheduler/cohist.py)
        from . import cohist
        try:
            cfg["coHist"] = {ln: {f"{a}>{b}": v for (a, b), v in d.items()} for ln, d in cohist.estimates().items()}
        except Exception:  # noqa: BLE001 - never stops the schedule
            cfg["coHist"] = {}
    if cfg["runHistory"]:   # how fast each part really ran, on any line (scheduler/runhist.py)
        from . import runhist
        try:
            cfg["runHist"] = runhist.estimates([m["part"] for m in mos.values()])
        except Exception:  # noqa: BLE001 - never stops the schedule
            cfg["runHist"] = {}
    # The Labor Budget plan: work calendar (holidays, days off, extra work days) and crew cost (labor/plan.py).
    # Which shifts a line runs is set in Lines & Shifts only; a shift with no crew in the plan is pointed out, not skipped.
    from labor.plan import LaborPlanView, machine_labor
    plan = LaborPlanView.current() if cfg["useLabor"] else None
    from datetime import timedelta as _td

    from plant.util import extra_breaks
    t0 = now()
    extra = [{"s": ms(w["s"]), "e": ms(w["e"]), "machines": sorted(w["machines"]) if w["machines"] else None,
              "label": w.get("label") or "Break", "maint": str(w.get("id", "")).startswith("mw")}
             for w in extra_breaks(t0 - _td(days=2), t0 + _td(days=120))]
    return {"cfg": cfg, "labor": plan, "laborLines": machine_labor(plan, cfg), "extraBreaks": extra,
            "mos": mos, "jobs": jobs, "catalog": Catalog(), "running": running, "actual": actual_runs(live, t0),
            "ran": ran_on(live, jobs.values(), t0), "now": ms(t0)}


def ran_on(live, jobs, t):
    """What really ran on each line, for runs planned in the past: {machine id: [(start, end, MO id)]} in ms, oldest first: the
    MO runs since the earliest start asked for on the board (60 days back at most), and what runs now up to now."""
    from datetime import timedelta

    from hmi.models import MoRun
    asked = [j["reqStart"] for j in jobs]
    a = max(min(asked, default=ms(t)), ms(t - timedelta(days=60)))
    if a >= ms(t):
        return {}
    rows = list(MoRun.objects.filter(end_time__gt=from_ms(a), start_time__lt=t).values_list("line", "start_time", "end_time", "mo"))
    lines = dict(Machine.objects.values_list("name", "id"))
    ids = dict(MO.objects.filter(number__in={r[3] for r in rows}).values_list("number", "id"))
    out = {}
    for line, s, e, no in rows:
        if line in lines and e > s:
            out.setdefault(lines[line], []).append((ms(s), min(ms(e), ms(t)), ids.get(no)))
    for sh in live:
        out.setdefault(sh.machine_id, []).append((ms(sh.mo_start or sh.start), ms(t), sh.mo_id))
    return {k: sorted(v, key=lambda x: x[:2]) for k, v in out.items()}


FREE_MIN = 5   # shift minutes a past gap needs to hold a run


def free_place(cal, m, taken, start, to):
    """The first stretch between start and `to` (ms) that nothing in `taken` [(start, end)] has: (from, until), or None when
    there isn't one with FREE_MIN minutes of shift time. One machine makes one thing at a time."""
    taken = sorted((s, e) for s, e in taken if e > start and s < to)
    at = start
    for s, e in [*taken, (to, to)]:
        if s > at and sum(b - a for a, b in cal.between(m, at, s)) >= FREE_MIN * MIN:
            return at, s
        at = max(at, e)
    return None


def actual_runs(live, t):
    """How each MO running now has really gone on its line: the filters counted and the stretches of time it ran
    (every earlier shift's run of it on that line, and this shift's so far). {(mo_id, machine_id): {"made", "spans": [(ms, ms)]}}"""
    from hmi.models import MoRun
    out = {}
    for sh in live:
        a = {"machineId": sh.machine_id, "made": int(sh.mo_count or 0), "spans": [(ms(sh.mo_start or sh.start), ms(t))]}
        for r in MoRun.objects.filter(mo=sh.mo.number, line=sh.machine.name, end_time__lte=t):
            if r.shift_id == sh.pk and r.start_time >= (sh.mo_start or sh.start):
                continue   # the run going on now: already in mo_count (an earlier run of it this shift, switched away from and back, isn't)
            a["made"] += int(r.qty or 0)
            a["spans"].append((ms(r.start_time), ms(r.end_time)))
        # when the line last finished another MO: this one's run going on now began after it (line_since)
        a["other"] = ms(MoRun.objects.filter(line=sh.machine.name, start_time__lt=sh.mo_start or sh.start).exclude(mo=sh.mo.number)
                        .order_by("-end_time").values_list("end_time", flat=True).first())
        out[(sh.mo_id, sh.machine_id)] = a
    return out


GAP_MIN = 8 * 60   # this much shift time without the MO between two of its runs: it was taken up again, not carried on


def line_since(cal, m, act):
    """When the MO running on a line now began there (ms), back through its shifts: up to the last run of another MO, or
    a gap of GAP_MIN of shift time. None when it isn't known."""
    if not act or not act["spans"]:
        return None
    spans = sorted(act["spans"], reverse=True)
    since = spans[0][0]
    for s, e in spans[1:]:
        if s < (act.get("other") or 0) - MIN or sum(b - a for a, b in cal.between(m, e, since)) > GAP_MIN * MIN:
            break
        since = min(since, s)
    return since


def passed_by(j, on, since, slot_end):
    """Did the line go past this run: it was planned to start before the MO running now (`on`, its job) began at
    `since`? One planned after that MO, and only waiting for it, wasn't: unless its whole time was over before then and
    it isn't one that just follows the run before it."""
    if since is None or j["reqStart"] >= since:
        return False
    if not on or (j["reqStart"], str(j["id"])) < (on["reqStart"], str(on["id"])):
        return True
    return not j.get("follow") and slot_end is not None and slot_end <= since


ACT_MIN = 20   # minutes of run time before the real speed replaces the planned one


def worked_min(cal, m, s, e):
    """Minutes a line worked between s and e (ms): its shift time, breaks out. All of it off shift is overtime: then only the minutes it
    made something count, so a log left open over a closed night (a few filters at start-up) isn't hours of work. All of the
    time counts when the line has no readings then."""
    from hmi.models import PpmReading
    w = sum(b - a for a, b in cal.between(m, s, e)) / MIN
    if w > 0 or e - s < 10 * MIN:
        return w
    rows = PpmReading.objects.filter(line=m.get("name") or "", t__gt=from_ms(s), t__lte=from_ms(e))
    return float(rows.filter(units__gt=0).count()) if rows.exists() else (e - s) / MIN


def actual_pace(cal, m, act, eff):
    """The running MO's real pace against the plan: {"eff": real filters/hr (downtime included), "planEff",
    "workMin": shift minutes it has run, "made", "savedMin": time saved so far (negative: lost)}; None until it has
    run ACT_MIN minutes and made something. Time is shift time (breaks and off-shift hours don't count)."""
    if not act or not eff:
        return None
    work = 0.0
    done = 0
    for s, e in sorted(act["spans"]):
        s = max(s, done)   # (two records of the same time are one)
        if e > s:
            work += worked_min(cal, m, s, e)
            done = e
    made = act["made"]
    if work < ACT_MIN or made <= 0:
        return None
    real = made / work * 60
    real = min(eff * 4, max(eff / 4, real))   # a bad counter can't throw the plan out by more than 4×
    return {"eff": real, "planEff": eff, "workMin": round(work), "made": made, "savedMin": round(made / eff * 60 - work)}


def config_sig(cfg):
    """Fingerprint of lines, shifts and planner options. A Lines & Shifts save must carry the fingerprint the
    screen loaded, so a screen that was left open can't undo changes made meanwhile on another screen."""
    import hashlib
    keep = {"machines": cfg["machines"], "shifts": cfg["shifts"], "coSamePart": cfg["coSamePart"], "coFirst": cfg["coFirst"],
            "useLabor": cfg.get("useLabor", True), "inkjetBases": cfg.get("inkjetBases"), "inkjetMin": cfg.get("inkjetMin"),
            "coHistory": cfg.get("coHistory", False), "runHistory": cfg.get("runHistory", True), "toolSets": cfg.get("toolSets") or {}}
    return hashlib.sha1(json.dumps(keep, sort_keys=True, default=str).encode()).hexdigest()


def ms_from_date(d):
    if not d:
        return None
    from datetime import datetime
    from django.utils import timezone
    return ms(timezone.make_aware(datetime(d.year, d.month, d.day)))


# ------------------------------------------------------------------ rates
_OWN = {"t": 0.0, "d": {}}


def run_history(cfg, mo, st, rest=False):
    """This part's past runs (scheduler/runhist.py), for a Stage 1 run; None when it has too few or it's off."""
    if st != "s1" or rest or not cfg.get("runHist"):
        return None
    return cfg["runHist"].get(part_key(mo.get("part") or ""))


def runhist_words(mo, h):
    from .runhist import words
    return words(mo.get("part") or "", h)


def own_speed(part, line=""):
    """A filter's own speed from Part data (0: none set), read once every 30 seconds for the whole board."""
    import time

    from plant import specs as on_file
    from plant.util import part_key
    if time.monotonic() - _OWN["t"] > 30:
        rows = on_file.all()
        _OWN["d"] = {k: {"speed": s.speed, "speedBy": s.speed_by} for k, s in rows.items() if s.speed or s.speed_by}
        _OWN["p"] = {k: s.pleats for k, s in rows.items() if s.pleats}
        _OWN["t"] = time.monotonic()
    from plant.util import own_speed as own
    return own(_OWN["d"].get(part_key(part)), line)


def spec_pleats(part):
    """A filter's pleat count from its filter in the Filter catalog (plant/specs.py), the same place the kiosk's goal, Reports and QC read it (None: not
    there). Read with own_speed, once every 30 seconds for the whole board."""
    from plant.util import part_key
    own_speed(part)
    return (_OWN.get("p") or {}).get(part_key(part or ""))


def not_one_filter(part):
    """Why a part number has no filter, when it is a base number several filters share: which ones ("" otherwise)."""
    from plant import specs as on_file
    xs = on_file.shared(part)
    if not xs:
        return ""
    names = ", ".join(f"{x.part}" + (f" ({', '.join(on_file.customers(x))})" if on_file.customers(x) else "") for x in xs)
    return f"{part} is the base number of {len(xs)} filters in the Filter catalog: {names}. The order doesn't say which one"


def issue(level, code, text):
    """One thing wrong or worth knowing about a run. level: "error" (the run can't be right as planned), "warning"
    (it can run, but something is a guess or at risk) or "info" (why it is planned the way it is)."""
    return {"level": level, "code": code, "text": text}


def rate_for(m, item, mo, notes=None):
    """(parts per hour, how it was worked out) for an order on a machine. `notes`: a list that gets an issue() for
    every value that didn't come from where it should.
    Stage 1 pleats, in this order: the filter's own in the Filter catalog (which owns them); else the cost sheet's
    parts list (warning); else the count typed on the MO (warning); else none: the run can't be timed (error).
    Stage 1 speed: the filter's own for this line, else its own for every line (Filter catalog); else, on a line set
    to a cost sheet speed, the parts list's; else the line's rated speed (a warning on a cost-sheet PPM line: nothing
    is on file for the filter. A line set to a fixed speed, or timed in mm/s or parts per minute, runs every filter at
    its own speed by design).
    An mm/s machine is timed from its belt speed whatever its stage (John Sr puts on end bands): its own or the
    filter's speed ÷ (the filter's width or length + the gap), plant/units.py. A later-stage line with any other unit
    has a rate in filters per hour."""
    from plant import units
    notes = [] if notes is None else notes
    st = m["stage"]
    if units.unit(m) == "mms" or (st == "s1" and units.unit(m) != "ppm"):   # the machine's own speed, per part
        from plant.util import part_spec
        own = own_speed(mo.get("part") or "", m.get("name") or "")
        spec = part_spec(mo.get("part") or "", stage=st)
        speed = own or m["ppm"]
        per = units.per_part(m, spec)
        if not per:
            which = not_one_filter(mo.get("part") or "")
            notes.append(issue("error", "no-size", f"{which}, so its run can't be timed" if which else f"This filter's {units.SIDES[units.side(m)]} isn't on file, so its run can't be timed on this line"))
            return 0, units.basis(m, spec)
        note = " (this filter's own speed)" if own else ""
        return speed * 60 / per, f"{fmt_n(speed)} {units.short(m)}{note}: " + units.basis(m, spec)
    if st == "s1":
        pleats = spec_pleats(mo.get("part") or "")
        if not pleats and item and item.get("pleats"):
            pleats = item["pleats"]
            notes.append(issue("warning", "pleats-cost-sheet", f"Pleat count ({fmt_n(pleats)}) is from the cost sheet's parts list: "
                                                               "this filter has none in the Filter catalog"))
        elif not pleats and float(mo.get("pleats") or 0):
            pleats = float(mo["pleats"])
            notes.append(issue("warning", "pleats-mo", f"Pleat count ({fmt_n(pleats)}) is the one typed on the MO: "
                                                       "this filter has none in the Filter catalog"))
        sheet = {"old": "ppm", "new": "nppm"}.get(m["mode"])
        ppm = (sheet and item and item.get(sheet)) or m["ppm"]
        own = own_speed(mo.get("part") or "", m.get("name") or "")   # the filter's own speed (Part data) overrides the rest
        note = " (this filter's own speed)" if own else ""
        if not own and sheet and not (item and item.get(sheet)):
            note = " (the line's rated speed)"
            notes.append(issue("warning", "speed-default", f"No speed on file for this filter: planned at {m.get('name') or 'the line'}'s "
                                                           f"rated {fmt_n(m['ppm'])} {units.short(m)}"))
        ppm = own or ppm
        if not pleats:
            which = not_one_filter(mo.get("part") or "")
            notes.append(issue("error", "no-pleats", (which or "No pleat count for this filter (Filter catalog)") + ", so its run can't be timed"))
            return 0, "Several filters share this number" if which else "No pleat count for this part"
        return ppm * 60 / pleats, f"{fmt_n(ppm)} PPM{note} × 60 ÷ {fmt_n(pleats)} pleats"
    r = float(m["rate"] or 0)
    basis = f"Fixed {fmt_n(r)}/hr"
    if st == "eb" and m["mode"] == "sheet" and item and item.get("s2"):
        r, basis = item["s2"], f"This part's Stage 2: {fmt_n(item['s2'])}/hr"
    if st == "eb" and m["mode"] == "mask" and item and item.get("mask"):
        r, basis = item["mask"] * 30, f"Mask qty {fmt_n(item['mask'])} × 30 = {fmt_n(item['mask'] * 30)}/hr"
    if st == "ac" and m["mode"] == "sheet" and item and item.get("s3"):
        r, basis = item["s3"], f"This part's Stage 3: {fmt_n(item['s3'])}/hr"
    if st != "gb" and m["mode"] != "fixed" and basis.startswith("Fixed"):
        basis = f"No rate for this part · line default {fmt_n(r)}/hr"
        notes.append(issue("warning", "speed-default", f"No rate on file for this part: planned at the line's default {fmt_n(r)}/hr"))
    return r, basis


# ------------------------------------------------------------------ calendar
class Calendar:
    """Shift time for each line. With a Labor Budget plan: no shifts on its holidays and days off, shifts on its
    extra work days. Each line runs the shifts ticked for it in Lines & Shifts, whatever crew the plan has."""

    def __init__(self, cfg, labor=None, labor_lines=None, extra=None):
        self.shifts = {s["id"]: s for s in cfg["shifts"]}
        self.labor = labor
        self.labor_lines = labor_lines or {}
        self.extra = extra or []   # Admin-scheduled breaks: [{s, e, machines: [ids] or None}]
        self.cache = {}

    def day_iv(self, m, day):
        return [(s, e) for s, e, _ in self.day_shifts(m, day)]

    def day_shifts(self, m, day):
        """(start, end, shift id) of each working stretch of shifts that start on this day."""
        key = (m["id"], day)
        if key in self.cache:
            return self.cache[key]
        dow = (local(from_ms(day)).weekday() + 1) % 7
        # the plant calendar (Schedule › Calendar) is in book(): closed days, extra days and changed times
        out = []
        for sid in (m.get("shifts") or []):
            sh = book().on(sid, local(from_ms(day)).date(), m["id"])   # as worked that day: its variant, how it was then, the calendar's changes
            if not sh or dow not in (sh.get("days") or []):
                continue
            s0 = hm(sh["start"])
            L = (hm(sh["end"]) - s0 + 1440) % 1440 or 1440
            segs = [(0, L)]
            for b in sh.get("breaks") or []:
                if sid in (m.get("lunchShifts") or []) and is_lunch(b.get("label")):
                    continue   # this line keeps running through lunch
                bo = (hm(b["start"]) - s0 + 1440) % 1440
                bl = (hm(b["end"]) - hm(b["start"]) + 1440) % 1440
                if not bl or bo >= L:
                    continue
                be = min(L, bo + bl)
                nxt = []
                for a, z in segs:
                    if be <= a or bo >= z:
                        nxt.append((a, z))
                    else:
                        nxt += [x for x in ((a, bo), (be, z)) if x[1] > x[0]]
                segs = nxt
            for a, z in segs:
                out.append((at_local_minutes(day, s0 + a), at_local_minutes(day, s0 + z), sid))
        for x in self.extra:   # take out the extra breaks for this line
            if x["machines"] is not None and m["id"] not in x["machines"]:
                continue
            nxt = []
            for a, z, sid in out:
                if x["e"] <= a or x["s"] >= z:
                    nxt.append((a, z, sid))
                else:
                    nxt += [(p, q, sid) for p, q in ((a, x["s"]), (x["e"], z)) if q > p]
            out = nxt
        self.cache[key] = out
        return out

    def labor_cost(self, m, segs):
        """Crew wages for the shift time in segs, using each shift's crew cost per hour from the labor plan."""
        crews = (self.labor_lines.get(m["id"]) or {}).get("shifts")
        if not crews or not segs:
            return None
        total = 0.0
        a, b = segs[0][0], segs[-1][1]
        d = add_days_ms(sod_ms(a), -1)
        while d < b:
            for s, e, sid in self.day_shifts(m, d):
                rate = (crews.get(sid) or {}).get("costPerHour") or 0
                if not rate:
                    continue
                for x, y in segs:
                    ov = min(e, y) - max(s, x)
                    if ov > 0:
                        total += ov / HOUR * rate
            d = add_days_ms(d, 1)
        return round(total, 2)

    def between(self, m, a, b):
        iv = []
        d = add_days_ms(sod_ms(a), -1)
        while d < b:
            iv += self.day_iv(m, d)
            d = add_days_ms(d, 1)
        iv = sorted(((max(s, a), min(e, b)) for s, e in iv if min(e, b) > max(s, a)))
        out = []
        for s, e in iv:
            if out and s <= out[-1][1]:
                out[-1][1] = max(out[-1][1], e)
            else:
                out.append([s, e])
        return [tuple(x) for x in out]

    def consume(self, m, frm, dur):
        if not m.get("shifts"):
            return None
        rem, cur, segs = dur, frm, []
        for _ in range(110):
            if rem <= 0:
                break
            end = add_days_ms(cur, 7)
            for s, e in self.between(m, cur, end):
                if rem <= 0:
                    break
                take = min(e - s, rem)
                segs.append((s, s + take))
                rem -= take
            cur = end
        return None if rem > 0 else segs


def split_segs(segs, dur):
    a, b, rem = [], [], dur
    for s, e in segs:
        if rem <= 0:
            b.append((s, e))
            continue
        take = min(e - s, rem)
        if take > 0:
            a.append((s, s + take))
        if e - s > take:
            b.append((s + take, e))
        rem -= take
    return a, b


def frac_at(segs, t):
    """Share of the output made by time t. A segment (a, b) makes output evenly over its time; (a, b, w) at w units a
    unit of time, so two machines (or End Bands and Glue Beads) at different speeds are weighted by what each makes."""
    tot = done = 0
    for s in segs:
        a, b = s[0], s[1]
        w = s[2] if len(s) > 2 else 1
        tot += (b - a) * w
        if t > a:
            done += (min(b, t) - a) * w
    return done / tot if tot else 1


def _weighted(out):
    """A job's running segments weighted by its output per unit of time (its quantity over its running time)."""
    segs = [(s[0], s[1]) for s in out["runSegs"]]
    t = sum(b - a for a, b in segs)
    w = (out.get("qty") or 0) / t if t else 0
    return [(a, b, w) for a, b in segs]


def keeps_up(down, up):
    if not down:
        return True
    a, b = down[0][0], down[-1][1]
    pts = []
    for s in down:
        pts += [s[0], s[1]]
    for s in up:
        x, y = s[0], s[1]
        if a < x < b:
            pts.append(x)
        if a < y < b:
            pts.append(y)
    return all(frac_at(down, p) <= frac_at(up, p) + 1e-9 for p in pts)


def compute(world, jobs=None):
    """Times for every job. A stage split at a time of day needs two passes: part 1's planned quantity up to that
    time decides what part 2 makes."""
    jobs = world["jobs"] if jobs is None else jobs
    out = _compute(world, jobs, {})
    if any((j.get("split") or {}).get("mode") == "time" for j in jobs.values()):
        out = _compute(world, jobs, out["cuts"])
    return out


def _stage_total(mo, st):
    """What a stage still has to make: Stage 1 what is left at the pleater, later stages the whole order. An S2K
    order's stages each make what their own MO says (2 per finished part makes Stage 1 and 2 twice packaging)."""
    q = float((mo.get("stageQty") or {}).get(st) or mo["qty"] or 0)
    if st == "s1":   # good filters still to make (net: made less scrap)
        return max(0, q - made_so_far(mo))
    return q


def made_so_far(mo):
    """Good Stage 1 filters an order has made: made less scrap."""
    made = mo.get("net") if mo.get("net") is not None else mo.get("produced")
    return float(made or 0)


def _part_qty(j, mo, st, parts, cuts):
    """(quantity, waiting for the operator) for one job. Unsplit stages make everything; a split stage's part 1
    stops at its quantity (counted from what the stage had made when the split was set: split.base), its time (cuts:
    what part 1 makes until then) or when the operator ends the MO.
    A split whose part 2 is parked (no part 2 on the board, Scheduler › On hold) still stops part 1 the same way."""
    total = _stage_total(mo, st)
    closed = st == "s1" and mo["status"] != "OPEN"
    ps = parts.get((mo["id"], st)) or [j]
    p1 = ps[0]
    sp = p1.get("split") or {}
    mode, first = sp.get("mode"), j is p1
    if len(ps) < 2 and mode not in ("qty", "time"):
        return (0 if closed else total), False
    if mode == "operator":
        if closed:   # the operator ended part 1 at the kiosk: part 2 makes what is left
            return (0, False) if first else (total, False)
        return (total, False) if first else (0, True)
    if closed:
        return 0, False
    if mode == "qty":
        q1 = float(sp.get("qty") or 0)
        if st == "s1" and sp.get("base") is not None:   # Stage 1's total shrinks as filters are made: so does part 1's share
            q1 -= max(0.0, made_so_far(mo) - float(sp["base"]))
        q1 = min(total, max(0.0, q1))
    else:   # time
        q1 = min(total, cuts.get(p1["id"], total))
    return (q1, False) if first else (max(0.0, total - q1), False)


def _compute(world, jobs, cuts):
    cfg = world["cfg"]
    mos, cat = world["mos"], world["catalog"]
    cal = Calendar(cfg, world.get("labor"), world.get("laborLines"), world.get("extraBreaks"))
    running = world.get("running", {})

    def on_now(j, m):
        """Running on this line now: the MO on a pleater, or the order holding a later stage's machine or station
        (hmi/stagework.start_job, scheduler/stations.py). One that was started and put aside isn't."""
        if m["stage"] == "s1":
            return running.get(j["moId"]) == m["id"]
        wip = j.get("wip") or {}
        return bool(wip.get("now")) and not wip.get("done")
    t_now = world.get("now") or ms(now())
    res, by_m, s1_res, s1_done, new_cuts = {}, {}, {}, set(), {}
    mid_res = {}   # each order's later-stage output (end bands…), which packaging follows
    parts = {}
    for j in jobs.values():
        parts.setdefault((j["moId"], j["op"]), []).append(j)
    for v in parts.values():
        v.sort(key=lambda x: int(x.get("part") or 1))
    for st in STAGE_ORDER:
        for m in [x for x in cfg["machines"] if x["stage"] == st]:
            # The MO running on a line right now goes first, from now, with what is left to make.
            lst = sorted((j for j in jobs.values() if j["machineId"] == m["id"] and j["moId"] in mos),
                         key=lambda j: (0 if on_now(j, m) else 1, j["reqStart"], str(j["id"])))
            by_m[m["id"]] = []
            prev_end, prev_part, prev_no = -math.inf, None, None
            on = next((j for j in lst if on_now(j, m)), None)
            on_mo = on["moId"] if on else next((k for k, mid in running.items() if mid == m["id"]), None) if st == "s1" else None
            since = line_since(cal, m, (world.get("actual") or {}).get((on_mo, m["id"]))) if on_mo else None
            if since is None and on:
                since = (on.get("wip") or {}).get("started")
            ran = [x for x in (world.get("ran") or {}).get(m["id"], []) if x[1] > x[0]]
            if since is None and ran:   # nothing running now: the line's last run says what it went past
                last = max(ran, key=lambda x: x[1])
                since = line_since(cal, m, {"spans": [x[:2] for x in ran if x[2] == last[2]], "other": max([x[1] for x in ran if x[2] != last[2]], default=0)})
                on = next((j for j in lst if j["moId"] == last[2]), None)
            ran_to = max([x[1] for x in ran], default=None)
            taken = [x[:2] for x in ran]
            left_behind = []   # runs the line went past: they stay where they were planned, and aren't in the order ahead
            for j in lst:
                mo = mos[j["moId"]]
                item = cat.item_for(mo)
                warn, issues = [], []   # warn: the words, as the board has always shown them; issues: the same with a level

                def flag(level, code, text, warn=warn, issues=issues):
                    warn.append(text)
                    issues.append(issue(level, code, text))
                src = []
                rate, basis = rate_for(m, item, mo, src)
                qty, rest = _part_qty(j, mo, st, parts, cuts)
                wip = j.get("wip") if st != "s1" else None   # checked in at the stage's station (/stations/), or marked as already made
                if wip and wip.get("done"):
                    continue   # the station completed this stage: off the board (packaging follows Stage 1 from here)
                if wip and (wip.get("started") or wip.get("qty")):   # (made with no MO on the machine and given to it later: not started)
                    qty = max(0.0, qty - float(wip.get("qty") or 0))
                    if qty <= 0 and wip.get("qty") and not wip.get("started"):
                        continue
                ps = parts.get((mo["id"], st)) or [j]
                # the part on the machine running the MO now is the one running (the first with something to make)
                is_running = st == "s1" and on_now(j, m) and qty > 0 and \
                    next((x for x in ps if _part_qty(x, mo, st, parts, cuts)[0] > 0), None) is j
                if st != "s1" and on_now(j, m):
                    is_running = True   # under way on its machine or at its station: what's left, from now
                # One that follows the run before it starts as soon as the line is free; a held one not before its start.
                asked = min(j["reqStart"], t_now) if j.get("follow") else j["reqStart"]
                earliest = max(t_now if is_running else asked, prev_end)
                if not is_running and ran_to and earliest < ran_to:
                    earliest = ran_to   # never on top of what really ran
                waiting, up = False, None
                ps0 = parts.get((mo["id"], st)) or [j]
                cut_first = len(ps0) > 1 and j is ps0[0] and (j.get("split") or {}).get("mode") == "time" and qty <= 0 and not rest
                if cut_first:   # the split time comes before part 1 can run: it makes nothing; kept on the board, flagged
                    flag("error", "split-empty", "The split time is before part 1 can start, so part 1 makes nothing: part 2 makes it all")
                if st == "s1":
                    if qty <= 0 and not rest and not cut_first:
                        if _stage_total(mo, st) <= 0 or mo["status"] != "OPEN" and all(_part_qty(x, mo, st, parts, cuts)[0] <= 0 for x in ps):
                            s1_done.add(mo["id"])  # Stage 1 already made the full quantity
                        continue
                elif st == "pk" and mid_res.get(mo["id"]):
                    up = mid_res[mo["id"]]   # packaging follows the end bands (or whatever stage comes before it)
                elif mo["id"] not in s1_done:
                    up = s1_res.get(mo["id"])
                    if not up and (mo.get("ops") or {}).get("s1", True):
                        # planned as if Stage 1's parts are ready; once Stage 1 is on the board it paces this run again
                        flag("warning", "no-stage1", "Stage 1 for this order isn't on the board: planned as if its parts are ready")
                pkey = item["uid"] if item else str(mo["part"]).upper()
                co_min = float(m["changeover"] or 0) if ((prev_part is None and cfg.get("coFirst") is not False) or
                                                        (prev_part is not None and (prev_part != pkey or cfg.get("coSamePart")))) else 0
                inkjet = False
                if co_min and prev_no and inkjet_only(prev_no, mo["part"], cfg.get("inkjetBases")):
                    co_min, inkjet = float(cfg.get("inkjetMin") or 0), True   # same base part: only the inkjet branding changes
                if co_min and not inkjet and prev_no and cfg.get("coHist"):
                    hist = (cfg["coHist"].get(m["name"]) or {}).get(f"{str(prev_no).upper()}>{str(mo['part']).upper()}")
                    if hist is not None:
                        co_min = hist   # this change on this line, as it really went (median of recent changeovers)
                if is_running:
                    co_min = 0  # already set up and running
                if rest:
                    co_min = 0   # part 2 of a split waits for the operator: a marker, no time taken yet
                scrap = min(.95, max(0, float(m["scrap"] or 0) / 100))
                dt = min(.95, max(0, float(m["downtime"] or 0) / 100))
                gross = math.ceil(qty / (1 - scrap))
                eff = rate * (1 - dt)
                hist = run_history(cfg, mo, st, rest)
                if hist:   # this part's past runs: their real rate (OEE carried in) instead of rated speed less downtime %
                    eff = hist["rate"] if not eff else min(eff * 4, max(eff / 4, hist["rate"]))   # a bad counter can't throw it out by more than 4×
                    basis = runhist_words(mo, hist)
                if hist:   # planned from its real past rate: a missing or default rated speed isn't what's used
                    src = [x for x in src if x["code"] not in ("speed-default", "no-pleats", "no-size")]
                issues.extend(src)
                if not eff and not rest:
                    if any(x["level"] == "error" for x in src):   # already said why (no pleat count, no size): once is enough
                        warn.append("No run speed for this part on this line")
                    else:
                        flag("error", "no-speed", "No run speed for this part on this line")
                run_min = gross / eff * 60 if eff > 0 else 0
                pace = actual_pace(cal, m, (world.get("actual") or {}).get((mo["id"], m["id"])), eff) if is_running else None
                if pace:   # running faster or slower than planned: what's left is planned at the real pace
                    # The real pace counts for as much as the share of the run it was seen over: 1 hour into a 30 hour run it hardly moves the
                    # finish, halfway through it counts for half. A slow start (a changeover, a warm-up) doesn't push everything out by days.
                    plan_min = run_min
                    share = pace["workMin"] / (pace["workMin"] + plan_min) if plan_min > 0 else 1
                    pace["share"], pace["planAt"] = round(share * 100), eff + (pace["eff"] - eff) * share
                    run_min = gross / pace["planAt"] * 60
                    pace["finishMin"] = round(plan_min - run_min)   # how much sooner (later, if negative) it finishes

                def plan(frm):
                    dur = (co_min + run_min) * MIN
                    if dur <= 0:
                        # Nothing to run (no speed known, or zero time): keep the job on the board as a
                        # zero-length slot at the next working moment instead of silently dropping it.
                        nxt = cal.consume(m, frm, 1)
                        if not nxt:
                            return None
                        return {"segs": [(nxt[0][0], nxt[0][0])], "co": [], "run": []}
                    sg = cal.consume(m, frm, dur)
                    if not sg:
                        return None
                    c, rn = split_segs(sg, co_min * MIN)
                    return {"segs": sg, "co": c, "run": rn}

                p, passed, behind = None, False, False   # behind: the line went past it, so it isn't in the order ahead
                if not is_running and not rest and not cut_first and j["reqStart"] < t_now:
                    slot = plan(j["reqStart"])
                    if passed_by(j, on, since, slot and slot["segs"][-1][1]):
                        # It stays in place until the planner moves it forward or gives it what ran (the owner's rule, Dec 29 2026).
                        # Drawn no further than the next run planned there, or where the MO running now began.
                        # Only in time nothing else had. When other MOs really ran through all of its time, it didn't run then:
                        # it goes in the order ahead like any run not made yet.
                        others = [x[:2] for x in ran if x[2] != mo["id"]]
                        slot_end = slot["segs"][-1][1] if slot else j["reqStart"]
                        to = min([since] + [x["reqStart"] for x in lst if j["reqStart"] < x["reqStart"] < since])
                        spot = free_place(cal, m, others, j["reqStart"], min(max(slot_end, j["reqStart"] + 1), to)) \
                            and free_place(cal, m, taken, j["reqStart"], since)
                        if spot:
                            full_co, co_min = co_min, 0
                            slot = plan(spot[0])
                            to = min([spot[1]] + [x["reqStart"] for x in lst if spot[0] < x["reqStart"] < spot[1]])
                            kept = [(a, min(b, to)) for a, b in (slot["segs"] if slot else []) if a < to]
                            if kept:
                                passed = behind = True
                                p = {"segs": kept, "co": [], "run": kept}
                                taken.append((kept[0][0], kept[-1][1]))
                            else:
                                co_min = full_co
                    elif st == "s1" and not on_mo and slot and slot["segs"][-1][1] <= t_now and earliest == asked:
                        passed = True   # nothing is running there now, and its time is over
                p = p or plan(earliest)
                if not p:
                    # Report it instead of dropping it: the board and the floor queue still show the job.
                    flag("error", "no-shift-time", "This line has no shift time ahead (no shifts ticked in Lines & Shifts, or the "
                                                   "Labor Budget calendar has no work days), so this run can't be timed")
                    res[j["id"]] = {"id": j["id"], "moId": mo["id"], "op": st, "machineId": m["id"], "rate": rate, "basis": basis, "eff": 0,
                                    "gross": 0, "qty": qty, "scrap": 0, "dt": 0, "coMin": 0, "runMin": 0, "part": int(j.get("part") or 1),
                                    "parts": len(parts.get((mo["id"], st)) or [j]), "rest": rest, "split": (parts.get((mo["id"], st)) or [j])[0].get("split"),
                                    "start": j["reqStart"], "runStart": j["reqStart"], "end": j["reqStart"], "segs": [], "coSegs": [], "runSegs": [],
                                    "warn": warn, "issues": issues, "waiting": waiting,
                                    "paced": False, "overlap": False, "pushed": False, "late": False, "reqStart": j["reqStart"], "running": is_running,
                                    "unplanned": True, "follow": bool(j.get("follow"))}
                    by_m[m["id"]].append(j["id"])
                    continue
                paced = False
                if not passed and up and up["runSegs"] and not keeps_up(p["run"], up["runSegs"]):
                    lo, hi = earliest, max(earliest, up["end"])
                    best = plan(hi)
                    while hi - lo > MIN:
                        mid = lo + max(MIN, ((hi - lo) // 2 // MIN) * MIN)
                        q = plan(mid)
                        if q and keeps_up(q["run"], up["runSegs"]):
                            hi, best = mid, q
                        else:
                            lo = mid
                    if best:
                        p, paced = best, True
                segs, run_segs = p["segs"], p["run"]
                sp = j.get("split") or {}
                if sp.get("mode") == "time" and sp.get("at") and run_segs:
                    # part 1 stops at the time set: it makes what fits before then, part 2 (or the parked rest) the rest
                    cut = sp["at"]
                    tot = sum(b - a for a, b in run_segs)
                    run_segs = [(a, min(b, cut)) for a, b in run_segs if a < cut]
                    segs = [(a, min(b, cut)) for a, b in segs if a < cut] or [(segs[0][0], segs[0][0])]
                    done = sum(b - a for a, b in run_segs)
                    qty = round(qty * done / tot) if tot else 0
                    gross = math.ceil(qty / (1 - scrap))
                    run_min = done / MIN
                    p = {**p, "co": [(a, min(b, cut)) for a, b in p["co"] if a < cut]}
                    new_cuts[j["id"]] = qty
                run_start = (run_segs[0] if run_segs else segs[0])[0]
                out = {"id": j["id"], "moId": mo["id"], "op": st, "machineId": m["id"], "rate": rate, "basis": basis, "eff": eff,
                       "gross": gross, "qty": qty, "scrap": scrap, "dt": dt, "coMin": co_min, "runMin": run_min,
                       "start": segs[0][0], "runStart": run_start, "end": segs[-1][1], "segs": segs, "coSegs": p["co"],
                       "runSegs": run_segs, "warn": warn, "issues": issues, "waiting": waiting, "paced": paced,
                       "overlap": bool(up and run_start < up["end"]), "pushed": segs[0][0] - j["reqStart"] > MIN, "late": False,
                       "reqStart": j["reqStart"], "running": is_running, "part": int(j.get("part") or 1),
                       "parts": len(parts.get((mo["id"], st)) or [j]), "rest": rest, "split": (parts.get((mo["id"], st)) or [j])[0].get("split"),
                       "pace": pace, "inkjet": inkjet and not is_running, "follow": bool(j.get("follow"))}
                out["passed"], out["behind"] = passed, behind
                if rest:
                    out["pushed"] = False
                if passed:
                    out["pushed"] = False
                    flag("warning", "passed", f"Its planned time has gone by with {fmt_n(qty)} still to make. Move it forward, or give it what ran without an MO")
                if is_running:
                    out["pushed"] = False
                cost = cal.labor_cost(m, segs)
                if cost is not None:
                    out["laborCost"] = cost
                if out["pushed"] and not waiting:
                    if paced:
                        flag("info", "held-back", f"Held back from {fmt_dt(j['reqStart'])} so it never runs out of Stage 1 parts")
                    else:
                        flag("info", "pushed", f"Starts later than requested ({fmt_dt(j['reqStart'])}) because the line is busy")
                if passed and mo.get("due") and t_now > add_days_ms(sod_ms(mo["due"]), 1):
                    out["late"] = True
                    issues.append(issue("warning", "late", "Past its due date"))
                elif mo.get("due") and out["end"] > add_days_ms(sod_ms(mo["due"]), 1):
                    out["late"] = True
                    issues.append(issue("warning", "late", f"Finishes {fmt_dt(out['end'])}, after it is due"))   # (the board marks it itself)
                res[j["id"]] = out
                if behind:
                    left_behind.append(j["id"])   # (nothing ahead waits for it or changes over from it)
                else:
                    by_m[m["id"]].append(j["id"])
                    prev_end = out["end"]
                if not rest and not behind:   # a waiting split marker hasn't run: the line is still set up for what ran before it
                    prev_part, prev_no = pkey, mo["part"]
                if st == "s1" and not rest:   # later stages pace against every part of Stage 1
                    u = s1_res.get(mo["id"])
                    s1_res[mo["id"]] = {**out, "runSegs": _weighted(out)} if not u else \
                        {**u, "runSegs": sorted(u["runSegs"] + _weighted(out)), "end": max(u["end"], out["end"])}
                elif st in ("eb", "ac", "gb") and not rest:
                    u = mid_res.get(mo["id"])
                    mid_res[mo["id"]] = {**out, "runSegs": _weighted(out)} if not u else \
                        {**u, "runSegs": sorted(u["runSegs"] + _weighted(out)), "end": max(u["end"], out["end"])}
            by_m[m["id"]] += left_behind   # last: the kiosk's queue still has them to pick, after what's planned next
    return {"res": res, "byM": by_m, "cal": cal, "cuts": new_cuts}


def start_for_end(world, jobs, key, end):
    """When the run `key` (in `jobs`) has to start to finish by `end`: (start in ms, what to tell the planner), or
    (None, why) when it can't be timed. Counts back its changeover and run time through the line's own shift time. A
    start in the past becomes now, and the words say when the run can't finish by then."""
    t_now = world.get("now") or ms(now())
    j, start = jobs[key], end
    m = next((x for x in world["cfg"]["machines"] if x["id"] == j["machineId"]), None)

    def run(s):
        sch = compute(world, {**jobs, key: {**j, "reqStart": s}})
        return sch["res"].get(key), sch["cal"]
    for _ in range(3):   # the changeover depends on what it then runs after, so it can take another pass
        r, cal = run(start)
        if not m or not r or r.get("unplanned") or r.get("rest") or r["runMin"] <= 0:
            return None, "This run can't be timed on this line, so a start can't be worked out from the end."
        need, at, got = (r["coMin"] + r["runMin"]) * MIN, end, None
        for _ in range(110):   # back a week at a time
            for s, e in reversed(cal.between(m, add_days_ms(at, -7), at)):
                if e - s >= need:
                    got = e - need
                    break
                need -= e - s
            if got is not None:
                break
            at = add_days_ms(at, -7)
        if got is None:
            return None, "This line has too little shift time before that end."
        got = max(t_now, int(got // MIN * MIN))
        if got == start:
            break
        start = got
    r, _ = run(start)
    if r["end"] > end + MIN:
        return start, f"It can't finish by {fmt_dt(end)} on this line: it would finish {fmt_dt(r['end'])}."
    return start, f"Starts {fmt_dt(r['start'])} to finish by {fmt_dt(end)}."


def _job_row(j):
    return Job.objects.filter(mo_id=j["moId"], op=j["op"], part=j["part"])


def settle_starts():
    """Before a change to the board: a run that moved up with its line gets the start it has now as its requested start,
    so runs keep their order when another is dropped between them. Nothing on the board moves."""
    if not Job.objects.filter(follow=True).exists():
        return
    world = load_world()
    for r in compute(world)["res"].values():
        if r["follow"] and not r["running"] and r["start"] < r["reqStart"]:
            _job_row(world["jobs"][r["id"]]).update(req_start=from_ms(r["start"]))


def unfollow_after(before, after):
    """A run somebody took away from in front of another (moved or unscheduled) leaves its time free, as the board shows
    it: the run after it isn't pulled up. Only a line that gets ahead moves runs up. `before`, `after`: changes.snapshot()."""
    lines = {}
    for k, v in before.items():
        lines.setdefault(v["m"], []).append((v["start"], k))
    for mid, runs in lines.items():
        runs.sort()
        for i, (_, k) in enumerate(runs):
            now_at = after.get(k)
            if now_at and (now_at["m"], now_at["start"]) == (mid, before[k]["start"]):
                continue
            nxt = next((n for _, n in runs[i + 1:] if after.get(n) and (after[n]["m"], after[n]["start"]) == (mid, before[n]["start"])), None)
            if nxt:
                x = after[nxt]
                Job.objects.filter(mo_id=x["mo"], op=x["op"], part=x["part"], follow=True).update(follow=None)


def decide_follow():
    """For each run not decided yet (just put somewhere, or on the board from before this was kept): it follows the run
    before it when its requested start leaves no shift time between them; with a gap in front of it, it was put at a
    time of its own and holds it."""
    if not Job.objects.filter(follow__isnull=True).exists():
        return
    world = load_world()
    sch = compute(world)
    lines = {m["id"]: m for m in world["cfg"]["machines"]}
    seen = set()
    for mid, keys in sch["byM"].items():
        end = None
        for k in keys:
            j, r = world["jobs"][k], sch["res"][k]
            if r.get("passed"):   # in a place of its own, behind the plan: it follows nothing
                seen.add(k)
                if j["follow"] is None:
                    _job_row(j).update(follow=False)
                continue
            if j["follow"] is None:
                seen.add(k)
                gap = sum(b - a for a, b in sch["cal"].between(lines[mid], end, j["reqStart"])) if end is not None and j["reqStart"] > end else 0
                _job_row(j).update(follow=end is not None and gap < MIN)
            end = r["end"]
    for k, j in world["jobs"].items():
        if j["follow"] is None and k not in seen:   # (not drawn: its stage is done)
            _job_row(j).update(follow=False)


def snap_to(world, jobs, key, near, before):
    """Where a run dropped against another one (`near`, on the same line) starts, with no gap and no overlap: right
    after it, or (`before`) worked back so it ends where `near` starts. When there isn't room in front of `near` it
    starts where the run before that ends (or now), and `near` moves later.
    Returns (start in ms, {job key: start} for runs to hold back, words) or (None, {}, why). A run held back is one
    whose requested start is earlier than this start though it was already waiting to run after it: left alone it
    would jump in front."""
    others = {k: v for k, v in jobs.items() if k != key}
    sch = compute(world, others)
    r, mid = sch["res"].get(near), jobs[key]["machineId"]
    if not r or r["machineId"] != mid:
        return None, {}, "The run it was dropped against has moved. Check the board and drop it again."
    line = [sch["res"][k] for k in sch["byM"].get(mid, [])]
    if not before or r.get("running"):   # (the running MO stays at now: nothing goes in front of it)
        start, words = r["end"], ""
    else:
        start, words = start_for_end(world, jobs, key, r["start"])
        if start is None:
            return None, {}, words
        words = ""
        prev = max([x["end"] for x in line if x["end"] <= r["start"] and x["id"] != near], default=0)
        floor = max(prev, world.get("now") or ms(now()))
        if start <= floor:
            start = floor
            words = "There isn't room for all of it, so the runs after it move later."
    hold = {x["id"]: x["start"] + (MIN if x["start"] == start else 0) for x in line
            if not x.get("running") and x["start"] >= start and x["reqStart"] <= start}
    return start, hold, words


def history(world, cal, a, b):
    """What ran on each line between a and b (ms): every MO run the kiosks recorded, and the run going on now up to
    now, with its gross, scrap and net, and against the plan's speed how much time it saved or lost. Newest last."""
    from hmi.models import MoRun, ShiftRun
    from django.utils import timezone as tz
    by_name = {m["name"]: m for m in world["cfg"]["machines"]}
    t_now = world["now"]
    from plant.oldrecords import since
    A, B = since(from_ms(a)), from_ms(b)
    rows = [(r.line, r.mo, r.item, r.qty, r.scrap, ms(r.start_time), ms(r.end_time), False, f"run:{r.pk}")
            for r in MoRun.objects.filter(end_time__gt=A, start_time__lt=B).order_by("start_time")]
    for sh in ShiftRun.objects.filter(active=True, mo__isnull=False).select_related("mo"):
        s = ms(sh.mo_start or sh.start)
        if s < b and t_now > a:
            rows.append((sh.line, sh.mo.number, sh.mo.part, sh.mo_count, None, s, t_now, True, f"log:{sh.pk}"))
    numbers = {r[1] for r in rows}
    mos = {m.number: m for m in MO.objects.filter(number__in=numbers)}
    cat = world["catalog"]
    out = []
    for line, number, item_no, made, scrap, s, e, now_, key in rows:
        m = by_name.get(line)
        if not m or e <= s:
            continue
        mo = mos.get(number)
        mo_d = {"part": item_no, "pleats": mo.pleats if mo else None, "itemUid": mo.item_uid if mo else None}
        item = cat.item_for(mo_d)
        rate, basis = rate_for(m, item, mo_d)
        dt = min(.95, max(0, float(m["downtime"] or 0) / 100))
        eff = rate * (1 - dt)
        work = worked_min(cal, m, s, e) or (e - s) / MIN
        plan_min = made / eff * 60 if eff and made else None
        h = {"key": key, "machineId": m["id"], "mo": number, "part": item_no, "start": s, "end": e, "now": now_, "gross": int(made or 0),
             "workMin": round(work), "planMin": round(plan_min) if plan_min is not None else None,
             "savedMin": round(plan_min - work) if plan_min is not None else None, "basis": basis}
        if scrap is not None:
            h["scrap"] = int(scrap)
            h["net"] = max(0, int(made or 0) - int(scrap))
        out.append(h)
    return out


def qty_in(r, a, b):
    tot = sum(y - x for x, y in r["runSegs"])
    if not tot:
        return 0
    ov = sum(max(0, min(y, b) - max(x, a)) for x, y in r["runSegs"])
    return r["qty"] * ov / tot


# ------------------------------------------------------------------ floor queue
def place_on_line(mo, machine, t, by=""):
    """The floor runs this MO on this machine (an emergency switch, an MO picked at the kiosk): its Stage 1 goes on
    that line on the Scheduler from t, as it really is. True when the board changed (recorded in Scheduler › Changes)."""
    if not machine or machine.stage != "s1":
        return False
    jobs = list(Job.objects.filter(mo=mo, op="s1").order_by("part"))
    if any(j.machine_id == machine.id for j in jobs):
        return False
    from . import changes
    with changes.recording(by=by or "the kiosk", via="kiosk", why=f"Run on {machine.name} at the kiosk"):
        if jobs:
            j = jobs[0]
            j.machine, j.req_start, j.follow = machine, t, None
            j.save(update_fields=["machine", "req_start", "follow"])
        else:
            Job.objects.create(mo=mo, op="s1", machine=machine, req_start=t)
    if not (mo.ops or {}).get("s1"):
        mo.ops = {**(mo.ops or {}), "s1": True}
        mo.save(update_fields=["ops"])
    return True


def _s1_planned(world, sch):
    """{MO id: (machine id, place in that machine's queue, its run)} for every MO with Stage 1 on the board. A split MO
    sits in the queue of the line its next part runs on."""
    planned = {}
    for m in world["cfg"]["machines"]:
        if m["stage"] != "s1":
            continue
        for i, key in enumerate(sch["byM"].get(m["id"], [])):
            r = sch["res"][key]
            if r.get("rest") or (r["moId"] in planned and planned[r["moId"]][2]["start"] <= r["start"]):
                continue
            planned[r["moId"]] = (m["id"], i + 1, r)
    return planned


def refresh_plan_times(tolerance_min=2):
    """Bring the planned times stored on the MOs (what the kiosk's Up next and MO list show) up to the live plan,
    without touching anyone's queue: only plan_start / plan_end / plan_co of MOs already in the queue of the line the
    plan has them on, and only when a time has moved by more than `tolerance_min` minutes. Run by the ticker every
    few minutes, so a running MO that is ahead or behind moves the times after it without a change on the board.
    Returns how many MOs changed. No notices: nobody's queue order changed."""
    changed = 0
    with transaction.atomic():
        decide_follow()
        world = load_world()
        planned = _s1_planned(world, compute(world))
        tol = tolerance_min * 60_000
        for mo in MO.objects.select_for_update().filter(status="OPEN", pk__in=list(planned), line__isnull=False):
            mid, _, r = planned[mo.id]
            if mo.line_id != mid:
                continue   # its line changes only with a queue write (refresh_floor_queue), which tells the operators
            old = (ms(mo.plan_start) if mo.plan_start else None, ms(mo.plan_end) if mo.plan_end else None)
            if None in old or abs(old[0] - r["start"]) > tol or abs(old[1] - r["end"]) > tol:
                mo.plan_start, mo.plan_end, mo.plan_co = from_ms(r["start"]), from_ms(r["end"]), r["coMin"]
                mo.save(update_fields=["plan_start", "plan_end", "plan_co"])
                changed += 1
        if changed:
            PlantSettings.bump()
    return changed


def refresh_floor_queue(by="Scheduler"):
    """Write each Stage 1 machine's planned run order onto its MOs (line, seq, plan times).
    MOs no longer planned on a machine leave its queue, except the one running there now."""
    from hmi.engine import notify  # local import: hmi depends on scheduler for ETAs

    added = moved = removed = 0
    per_line = {}   # machine name -> what changed in its queue, for that machine's operators

    def note(mid, what):
        if mid:
            per_line.setdefault(mid, []).append(what)
    with transaction.atomic():
        decide_follow()
        world = load_world()
        mname = {m["id"]: m["name"] for m in world["cfg"]["machines"]}
        sch = compute(world)
        running_by_mo = world["running"]  # mo id -> machine id it is running on right now
        planned = _s1_planned(world, sch)
        for mo in MO.objects.select_for_update().filter(status="OPEN"):  # closed MOs never sit in a kiosk queue
            if mo.id in running_by_mo:
                # A running MO always stays on the machine running it, whatever the board says.
                mid = running_by_mo[mo.id]
                p = planned.get(mo.id)
                seq, r = (p[1], p[2]) if p and p[0] == mid else (0, None)
                changed = mo.line_id != mid
                mo.line_id, mo.seq = mid, seq
                if r:
                    mo.plan_start, mo.plan_end, mo.plan_co = from_ms(r["start"]), from_ms(r["end"]), r["coMin"]
                mo.save(update_fields=["line", "seq", "plan_start", "plan_end", "plan_co"])
                moved += changed
            elif mo.id in planned:
                mid, seq, r = planned[mo.id]
                if mo.line_id != mid or mo.seq != seq:
                    if mo.line_id is None:
                        added += 1
                        note(mid, f"MO {mo.number} ({mo.part}) added as #{seq}")
                    else:
                        moved += 1
                        if mo.line_id != mid:
                            note(mid, f"MO {mo.number} ({mo.part}) moved here from {mname.get(mo.line_id, 'another line')}")
                            note(mo.line_id, f"MO {mo.number} ({mo.part}) moved to {mname.get(mid, 'another line')}")
                        elif seq == 1 or mo.seq == 1:
                            note(mid, f"MO {mo.number} ({mo.part}) is now #{seq}")
                mo.line_id, mo.seq = mid, seq
                mo.plan_start, mo.plan_end, mo.plan_co = from_ms(r["start"]), from_ms(r["end"]), r["coMin"]
                mo.save(update_fields=["line", "seq", "plan_start", "plan_end", "plan_co"])
            elif mo.line_id:
                note(mo.line_id, f"MO {mo.number} ({mo.part}) taken off this line")
                mo.line_id, mo.seq, mo.plan_start, mo.plan_end, mo.plan_co = None, 0, None, None, 0
                mo.save(update_fields=["line", "seq", "plan_start", "plan_end", "plan_co"])
                removed += 1
        st = PlantSettings.load()
        st.plan_at = now()
        st.save(update_fields=["plan_at"])
        parts = [x for x in (added and f"{added} added", moved and f"{moved} re-ordered", removed and f"{removed} taken off a line") if x]
        for mid, whats in per_line.items():
            name = mname.get(mid)
            if name:
                more = f" (+{len(whats) - 3} more)" if len(whats) > 3 else ""
                notify(f"Schedule changed by {by}: " + "; ".join(whats[:3]) + more, "schedule", lines=[name], go="schedule")
        if parts and not per_line:
            notify(f"Schedule updated by {by}: " + ", ".join(parts), "planner")
        PlantSettings.bump()
    return sch


def eta(machine, remaining_units, start_ms, world=None, item=None, mo=None):
    """When a run of `remaining_units` on `machine` finishes if started at start_ms, using shift time."""
    world = world or load_world()
    m = next((x for x in world["cfg"]["machines"] if x["id"] == machine.id), None)
    if not m or remaining_units <= 0:
        return None
    rate, _ = rate_for(m, item, mo or {})
    eff = rate * (1 - min(.95, max(0, float(m["downtime"] or 0) / 100)))
    hist = run_history(world["cfg"], mo or {}, m["stage"])
    if hist:   # the same rate the board plans this part at
        eff = hist["rate"] if not eff else min(eff * 4, max(eff / 4, hist["rate"]))
    if eff <= 0:
        return None
    segs = Calendar(world["cfg"], world.get("labor"), world.get("laborLines"), world.get("extraBreaks")).consume(m, start_ms, remaining_units / eff * HOUR)
    return segs[-1][1] if segs else None
