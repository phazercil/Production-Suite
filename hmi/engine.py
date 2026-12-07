"""Operator Kiosk engine: every change an operator or shift lead makes, plus the per-minute machine tick.

All plant logic lives here. Screens send a command name and parameters to /api/hmi/cmd; the view
calls `execute()` inside one transaction and sends back a fresh snapshot.
"""
import contextvars
import json
import logging
import math
import re
import uuid
from datetime import timedelta

from django.conf import settings as dj_settings
from django.db import IntegrityError, transaction
from django.db.models import F, Max, Sum
from django.db.models.functions import Greatest

from plant import netsafety
from plant import perms
from plant.models import MO, PALETTE, STAGES, CostItem, Machine, PartSpec, Person, PlantSettings, Shift, ShiftBreak, part_key, DEFAULT_CONFIG
from plant.util import MIN, Catalog, default_ops, from_ms, iso_date, ms, now, part_spec, shift_at

from . import stagework
from . import integrations
from .models import (PlannedTime, AuditLog, ChangeoverCache, ChangeoverPiece, Downtime, Event, LineState, MoRun, Notice, PpmReading, QCCheck, RollTag,
                     SavedQuery, ShiftNote, ShiftRun, Ticket, MachineError, ToolingCache)

log = logging.getLogger("plant")


TIME_RE = re.compile(r"^([01]?\d|2[0-3]):[0-5]\d$")


class Need(Exception):
    """A rule was not met. The message is shown to the operator as-is."""


def need(cond, msg):
    if not cond:
        raise Need(msg)


class Ctx:
    def __init__(self, user=None, line=None, t=None, client_ip=""):
        self.user = user
        self.line = line
        self.now = t or now()
        self.client_ip = client_ip

    @property
    def by(self):
        return self.user.name if self.user else "system"


def fmt_t(dt):
    from plant.util import local
    d = local(dt)
    h = d.hour % 12 or 12
    return f"{h}:{d.minute:02d} {'pm' if d.hour >= 12 else 'am'}"


# ------------------------------------------------------------------ records & notices
def event(kind, data):
    st = PlantSettings.load()
    if st.settings.get("webhook"):
        Event.objects.create(t=now(), kind=kind, data=json.loads(json.dumps(data, default=str)))


OPERATOR_KINDS = ("schedule", "break", "maint", "qc", "info")   # what the operator notification bar shows


def notify(text, kind="schedule", t=None, lines=None, go=""):
    """A notice. lines: machine names it is for (None / empty = every line). go: the operator page with more."""
    Notice.objects.create(t=t or now(), text=text[:300], kind=kind, lines=sorted({str(x) for x in (lines or []) if x}), go=go[:20])
    ids = list(Notice.objects.values_list("id", flat=True)[200:])
    if ids:
        Notice.objects.filter(id__in=ids).delete()


_running = contextvars.ContextVar("running_command", default="")   # the command execute() is running (for the audit log)

# Admin › Audit log categories, by the command an entry came from (first match wins)
AUDIT_KINDS = [("People & permissions", r"^(perm|person|user|people|paycom)"),
               ("Settings", r"^(setting|rule|list|config|shift(Add|Del|Set)|break|var|extraBreak|override|line(Add|Del|Set|Operated)|tagSys|machineTables|digest|alert|network|qualityIssues)"),
               ("Connections", r"^(conn|connector|db|src|testAll|testConn|s2k|parts(Pull|Refresh|Import)|peoplePull|lineFeedTest|sourceCard)"),
               ("System", r"^(upd|dataReset)"),
               ("Orders & schedule", r"^(mo|importMOs|floorAssign)"),
               ("Shifts & changeovers", r"^(startShift|endShift|changeOperator|carryOn|co[A-Z]|roll)"),
               ("Downtime", r"^down"),
               ("Quality", r"^(qc|spec|part(Add|Del|Set)|partsSave|getDrawing)"),
               ("Maintenance", r"^(ticket|pm|wo|item|asset|cal|meter|window|lockout|returnService|reserve|caOpen)"),
               ("Work instructions", r"^wi"),
               ("Records edited", r"^(hist|labor)")]


def audit_kind(action):
    for label, rx in AUDIT_KINDS:
        if action and re.match(rx, action):
            return label
    return "Other"


def audit(ctx, what):
    action = _running.get()
    AuditLog.objects.create(t=ctx.now, by=ctx.by, what=what, action=action[:40], kind=audit_kind(action))
    event("config_change", {"what": what, "by": ctx.by})


def settings_obj():
    return PlantSettings.load()


def config():
    return settings_obj().config


def rules():
    return config()["rules"]


# ------------------------------------------------------------------ lookups
def line_of(name):
    return Machine.objects.filter(Machine.kiosk_q(), name=name).first() if name else None


def active_run(machine):
    return ShiftRun.objects.filter(machine=machine, active=True).select_related("mo").first()


# ------------------------------------------------------------------ the log always runs
# Machine data is recorded whenever it comes in, whether or not anyone is logged in, and each stretch of time belongs
# to a window: one of the machine's shifts (Admin › Machine schedule), or "No shift" for the time between them. A run
# (ShiftRun) is one window's log. When a window ends the log splits by itself: the next window's log starts with the
# same MO, and an operator still logged in is asked whether they're working into the next shift (offer). With nobody
# logged in a log is "unattended"; the operator who starts their shift in that window takes it over, so everything
# recorded since the window began is theirs. "No shift" time is logged but is planned time: never downtime.
NO_SHIFT = "No shift"


def unattended(sh):
    return bool(sh and sh.active and sh.person_id is None and not sh.user_name)


def _machine_shift_ids(machine):
    """The machine's shifts (the removed ones too: they still count for the days before); none set = every shift."""
    from plant.schedule import book, machine_shift_ids
    return machine_shift_ids(machine.pk) or set(book().shifts)


def _machine_day_shifts(machine, day, ids=None):
    """The machine's shifts as worked on `day` (a date), with their seasonal variants: [dict]."""
    from plant.schedule import book
    dow = (day.weekday() + 1) % 7   # 0 = Sunday, as the shifts store it
    ids = ids if ids is not None else _machine_shift_ids(machine)
    return [x for x in book().all_on(day, ids, machine.pk if machine else None) if dow in (x.get("days") or [])]


def machine_window(machine, t):
    """The window t falls in for this machine: {"name", "s", "e"} (datetimes) for one of its shifts, or the gap
    between its shifts ({"name": "No shift", ...}, "noShift": True)."""
    from plant.util import at_wall, hm, local
    occ = []
    ids = _machine_shift_ids(machine)
    for back in range(-2, 3):
        day = local(t).date() + timedelta(days=back)
        for x in _machine_day_shifts(machine, day, ids):
            s0 = at_wall(day, hm(x["start"]))
            occ.append((s0, at_wall(day, hm(x["start"]) + ((hm(x["end"]) - hm(x["start"])) % 1440 or 1440)), x["name"]))
    occ.sort()
    for s0, e0, name in occ:
        if s0 <= t < e0:
            return {"name": name, "s": s0, "e": e0, "noShift": False}
    before = [e0 for s0, e0, _ in occ if e0 <= t]
    after = [s0 for s0, e0, _ in occ if s0 > t]
    return {"name": NO_SHIFT, "s": max(before) if before else t - timedelta(days=1), "e": min(after) if after else t + timedelta(days=1),
            "noShift": True}


def machine_shift_at(machine, t):
    """The machine's own shift window that t falls in, or None (between shifts)."""
    w = machine_window(machine, t)
    return None if w["noShift"] else {"name": w["name"], "s": ms(w["s"]), "e": ms(w["e"])}


def open_log(machine, t, start=None, mo=None, offer=None, co=None, force=False, carry=None, at=None):
    """Start the log of the window t is in (nobody on it yet). `force`: also when Rules turn automatic logs off (a
    changeover passed over keeps going for the next operator). `carry`: the log this one follows on from (its QC
    due after a changeover, pleats override and a stop under way go on). `at`: name the log for the window at
    exactly this time (a pass-over in the first seconds of a shift belongs to the new shift)."""
    if rules().get("autoRuns", True) is False and not force:
        return None
    w = machine_window(machine, at or t - timedelta(seconds=30))
    start = start or max(w["s"], t - timedelta(minutes=1))
    if mo and mo.status != "OPEN":
        mo = None
    sh = ShiftRun.objects.create(machine=machine, line=machine.name, person=None, user_name="", shift_name=w["name"], start=start,
                                 mo=mo, mo_start=start if mo else None, state="changeover" if co and not co.get("ranAt") else "running", co=co,
                                 qc_last=start,
                                 offer=offer or "", **_carried(carry, start))
    event("shift_auto", {"line": machine.name, "shift": w["name"]})
    return ShiftRun.objects.select_for_update().select_related("mo").get(pk=sh.pk)


def _carried(old, at):
    """What a new log takes over from the one before it at a shift change, operator change or pass-over."""
    if not old:
        return {}
    out = {"qc_after_co": old.qc_after_co, "qc_due_at": old.qc_due_at, "override": old.override}
    if (old.rx or {}).get("off"):   # changed recipe: the hold (and when it began) goes on into the next log
        out["rx"] = dict(old.rx)
    if getattr(old, "_stopped_at", None):   # stopped at the change: the stop goes on in the new log
        out.update(stop_start=at, stop_what=old._stopped_what or "")
    return out


def open_unattended(machine, t):
    return open_log(machine, t)


CO_ENDED = {"window": "shift change", "operator change": "operator change"}


def co_steps(co, line=""):
    return (co or {}).get("steps") or [{"text": t} for t in machine_list("coSteps", line)]


def co_shown(co, line=""):
    """The indexes of a changeover's steps that show for the yes / no answers given so far (all of them when the
    instruction asks nothing). Only these count: to finish, and in done / to do."""
    from instructions.formula import answered
    return answered(co_steps(co, line), (co or {}).get("answers"))


def co_counts(co, line=""):
    """(steps showing, of those done)."""
    shown = co_shown(co, line)
    done = set((co or {}).get("done") or [])
    return len(shown), sum(1 for i in shown if i in done)


def inkjet_change(old, new):
    """Going from MO old to MO new only changes the inkjet branding (same base part, Scheduler › Lines & Shifts)."""
    from plant.models import inkjet_only
    return bool(old and new) and inkjet_only(old.part, new.part, settings_obj().planner.get("inkjetBases") or [])


def co_piece(sh, end, ended, note=""):
    """Close this log's piece of a changeover under way at `end`: its time is Changeover downtime, and who worked it,
    in which shift, for how long and which steps they checked off is kept (ChangeoverPiece, and in the changeover so
    the next operator sees it). The changeover goes on from `end`."""
    co = sh.co
    if co and co.get("ranAt"):
        # the machine already ran: the changeover's time ended then (kept in its piece "machine ran"); finishing it
        # now only marks it finished, so its time stays the real one
        if ended == "finished" and co.get("id"):
            last = ChangeoverPiece.objects.filter(co_id=co["id"]).order_by("-end", "-id").first()
            if last:
                last.ended = "finished"
                last.note = (last.note + " · " if last.note else "") + "finalized later; time ends when the machine ran"
                last.save(update_fields=["ended", "note"])
        return
    if not (sh.state == "changeover" and co and co.get("start")):
        return
    if sh.shift_name == NO_SHIFT and not sh.person_id:
        # left open between shifts with nobody on it: no one is working it, so it's neither changeover time nor
        # downtime; it goes on from the next shift
        co["start"] = ms(end)
        sh.co = co
        sh.stop_start = None if ended == "finished" else end
        return
    s0 = from_ms(co["start"])
    if end > s0 and not PpmReading.objects.filter(shift=sh, t__gt=s0, t__lte=end).exists():
        # no machine data during it (a line without a feed, or the feed was down): the changeover time itself
        add_down(sh, max(s0, sh.stop_start or s0), end, "Changeover")
        # no data to say it's stopped: the next minute's reading decides (no stop is started at a moment mid-minute)
        sh.stop_start = None
    elif sh.stop_start and end > sh.stop_start:
        # the line's stop going on now is Changeover downtime (only the time it's stopped, not the whole changeover;
        # the minute counter logs the stops that already ended)
        add_down(sh, sh.stop_start, end, "Changeover")
        # a changeover going on: so does its stop, from the start of this minute (never a moment after the next tick's)
        sh.stop_start, sh.stop_what = (None if ended == "finished" else end.replace(second=0, microsecond=0)), ""
    steps = co_steps(co, sh.line)
    done = set(co.get("done") or [])
    mine = sorted(int(i) for i, d in (co.get("doneBy") or {}).items()
                  if int(i) in done and (d or {}).get("t", 0) >= co["start"] and (d or {}).get("t", 0) <= ms(end))
    mins = max(0, round((end - s0).total_seconds() / 60))
    co.setdefault("id", uuid.uuid4().hex)
    if mins or mine or note:
        old = MO.objects.filter(pk=co.get("oldMo")).first() if co.get("oldMo") else None
        new = MO.objects.filter(pk=co.get("newMo")).first() if co.get("newMo") else None
        ChangeoverPiece.objects.create(machine=sh.machine, line=sh.line, co_id=co["id"], shift=sh, by=sh.user_name or "", shift_name=sh.shift_name,
                                       start=s0, end=end, minutes=mins, old_mo=str(old.number) if old else "", new_mo=str(new.number) if new else "",
                                       steps=[str(steps[i].get("text") or "") for i in mine if i < len(steps)], steps_total=len(steps),
                                       ended=ended, note=note,
                                       step_t=[[str(steps[i].get("text") or ""), int(((co.get("doneBy") or {}).get(str(i)) or {}).get("t") or 0)]
                                               for i in mine if i < len(steps)])
        co.setdefault("pieces", []).append({"by": sh.user_name or "", "shift": sh.shift_name, "start": co["start"], "end": ms(end), "mins": mins,
                                            "steps": [i + 1 for i in mine], "ended": ended, "note": note})
    co["start"] = ms(end)
    sh.co = co


def close_log(sh, end, why="window", note=""):
    """Close a log at `end`: its MO run, its stop, its changeover piece and its stats."""
    if sh.mo and sh.person_id:
        cut, _ = recipe_cut(sh)
        MoRun.objects.create(shift=sh, line=sh.line, mo=sh.mo.number, item=sh.mo.part, qty=sh.mo_count, start_time=sh.mo_start or sh.start,
                             end_time=min(end, cut) if cut else end)
    if sh.state != "changeover":
        close_stop(sh, end)
    co_piece(sh, end, CO_ENDED.get(why, why), note)   # (a stop during a changeover is Changeover downtime)
    st = shift_stats(sh)
    sh.active, sh.end, sh.state = False, end, "idle"
    sh.uptime, sh.down_mins = st["uptime"], st["down"]
    sh.save()
    event("shift_end", {"line": sh.line, "count": sh.count, "uptime": st["uptime"], "down": st["down"], "auto": why})


def log_window(sh, t):
    """The window a log belongs to: the one it started in, or, when the log is named for a later shift (an operator
    who clocked in a few minutes early for 2nd shift, say), that shift once it has begun (within 16 hours)."""
    w = machine_window(sh.machine, sh.start + timedelta(seconds=30))
    if sh.shift_name and w["name"] != sh.shift_name:
        cur = machine_window(sh.machine, t - timedelta(seconds=30))
        if cur["name"] == sh.shift_name and sh.start <= cur["s"] <= sh.start + timedelta(hours=16):
            return cur
    return w


def roll_over(sh, t):
    """When the window of a log has ended, close it and start the next window's log (same MO, the changeover going
    on carried over, and the operator asked whether they are working into it). Returns the log for t."""
    if rules().get("autoRuns", True) is False or not sh.machine_id:
        return sh
    w = log_window(sh, t)
    if t <= w["e"]:
        return sh
    end = w["e"]
    mo, who, was_co = sh.mo, sh.person_id, bool(sh.co) and (sh.state == "changeover" or bool(sh.co.get("ranAt")))
    sh._stopped_at, sh._stopped_what = sh.stop_start, sh.stop_what
    close_log(sh, end)
    co = dict(sh.co) if was_co else None
    nxt = machine_window(sh.machine, t - timedelta(seconds=30))
    return open_log(sh.machine, t, start=max(end, nxt["s"]), mo=mo, offer=str(who) if who else None, co=co, carry=sh)


def close_unattended_if_over(sh, t):
    """(Kept for callers: True when the log's window is over; the log is closed.)"""
    w = log_window(sh, t) if sh.machine_id else None
    if w and t <= w["e"]:
        return False
    close_log(sh, w["e"] if w else t)
    return True


def shift_of(p, ctx):
    name = p.get("line") or ctx.line
    m = line_of(name)
    need(m, "Pick which machine this screen is for.")
    sh = ShiftRun.objects.select_for_update().filter(machine=m, active=True).first()
    need(sh, f"No shift is running on {m.name}.")
    return sh


def open_mo(v):
    """An open MO by what was scanned or typed: its number, any S2K revision of it (306556-007), or the S2K number of
    one of its stages (the 1MG… MO a pleater runs gives its order)."""
    from django.db.models import Q

    from plant.mofamily import split_number
    v = str(v).strip()
    base, _ = split_number(v)
    mo = MO.objects.filter(Q(number=v) | Q(base=base), status="OPEN").select_related("parent").order_by("parent_id").first()
    if mo and mo.parent and mo.parent.status == "OPEN":
        return mo.parent
    return mo


def running_elsewhere(mo, machine):
    """Running on another machine of the same stage (a pleater and an End Band machine run the same order at once)."""
    return ShiftRun.objects.filter(active=True, mo=mo, machine__stage=machine.stage).exclude(machine=machine).exists()


def pick_order(machine, v):
    """The order the machine is asked to run, by what was scanned or typed: an open MO for a pleater; for a later-stage
    machine with operators, an order that still needs its stage (hmi/stagework.py)."""
    return stagework.find(machine, v) if stagework.is_stage(machine) else open_mo(v)


def queued_elsewhere(mo, machine):
    """A pleater only runs MOs on its own Stage 1 queue (or none yet); later-stage machines run any order needing their stage."""
    return not stagework.is_stage(machine) and mo.line_id and mo.line_id != machine.id


def claim(mo, machine, by, now):
    """The machine runs this order now: on its Stage 1 queue for a pleater, its stage's job started for a later stage."""
    if stagework.is_stage(machine):
        stagework.start_job(machine, mo, by, now)
    elif not mo.line_id:
        mo.line, mo.seq = machine, 0
        mo.save(update_fields=["line", "seq"])


def no_floor_mo(machine):
    need(not stagework.is_stage(machine), f"{machine.name} runs the Scheduler's {dict(STAGES).get(machine.stage, '')} work: pick an order "
                                          "from its list. Running by filter number is for the pleaters.")


def spec_for(item):
    return part_spec(item)


def has_counter(machine, sample=None):
    """True when the machine reports a parts counter: its feed has a count field, or the reading carries a count."""
    return bool(machine.feed_count_field) or (sample or {}).get("count") not in (None, "")


def pleats_for(sh):
    """Speed-minutes one part takes on this run's machine (pleats per part on a pleater; see plant/units.py), so
    speed readings add up to parts when the machine has no counter. 0 when it can't be told."""
    from plant import units
    pleats = float(sh.override["pleats"]) if sh.override and sh.override.get("pleats") else None
    return units.per_part(sh.machine, spec_for(sh.mo.part if sh.mo else ""), pleats)


# ------------------------------------------------------------------ machine
def to_number(v):
    """A finite number from a machine reading, or None for blanks, text, NaN and infinity."""
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def planned_windows(sh, kinds=False):
    """Time the line is not meant to run during this shift run, from the machine schedule (Admin › Machine schedule)
    of every shift the machine runs over the whole run, not only the shift it started in:
    - each shift's lunch, breaks and authorized downtimes (start-up, shut-down), and the start-up allowance
      (Rules > startGrace minutes after each shift starts);
    - any time no shift of the machine is scheduled (e.g. midnight to 7 am), so a run left open overnight
      doesn't pile up downtime;
    - breaks an Admin or shift lead added for the day.
    Stops inside these are not downtime: they are not logged, need no reason and don't count against uptime."""
    from plant.schedule import book
    from plant.util import at_wall, extra_breaks, hm, is_lunch, local
    if not sh:
        return []
    ids = _machine_shift_ids(sh.machine) if sh.machine_id else set(book().shifts)
    if not ids:
        return []
    a = sh.start
    b = sh.end if sh.end else now() + timedelta(days=1)   # a closed run only needs its own time
    grace = rules().get("startGrace", 0) or 0
    through = set(sh.machine.lunch_shifts or []) if sh.machine else set()   # shifts on which the line runs through lunch
    occ, out = [], []
    day = local(a).date() - timedelta(days=1)
    while day <= local(b).date():
        for x in _machine_day_shifts(sh.machine, day, ids):   # each shift as worked that day (variants, earlier versions)
            s0 = at_wall(day, hm(x["start"]))
            length = (hm(x["end"]) - hm(x["start"])) % 1440 or 1440
            e0 = at_wall(day, hm(x["start"]) + length)
            if e0 <= a or s0 >= b:
                continue
            occ.append((s0, e0))
            if grace:
                out.append((s0, s0 + timedelta(minutes=grace), "Start-up"))
            for br in x.get("breaks") or []:
                if x.get("id") in through and is_lunch(br.get("label")):
                    continue   # the line runs through lunch, so a stop then is downtime
                bo = (hm(br["start"]) - hm(x["start"])) % 1440
                bl = (hm(br["end"]) - hm(br["start"])) % 1440
                if bl and bo < length:
                    out.append((s0 + timedelta(minutes=bo), s0 + timedelta(minutes=min(bo + bl, length)), br.get("label") or "Break"))
        day += timedelta(days=1)
    # outside every shift of the machine: not scheduled to run
    occ.sort()
    cur = a
    for s0, e0 in occ:
        if s0 > cur:
            out.append((cur, s0, "No shift scheduled"))
        cur = max(cur, e0)
    if cur < b:
        out.append((cur, b, "No shift scheduled"))
    for w in extra_breaks(a, b):   # breaks an Admin or shift lead added for today
        if w["machines"] is None or sh.machine_id in w["machines"]:
            out.append((max(w["s"], a), min(w["e"], b), w["label"]))
    out = sorted((max(s0, a), min(e0, b), k) for s0, e0, k in out if e0 > a and s0 < b and min(e0, b) > max(s0, a))
    return out if kinds else [(s0, e0) for s0, e0, _ in out]


_planned_cache = {}


def planned_for_tick(sh, t):
    """Planned windows for a running shift, looked up at most every 10 minutes (and again as soon as anything is
    changed: shifts, breaks, rules all bump the settings' version), and written to hmi_planned (so Grafana can leave
    the same time out)."""
    ver = PlantSettings.objects.filter(pk=1).values_list("version", flat=True).first()
    hit = _planned_cache.get(sh.id)
    if hit and (t - hit[0]).total_seconds() < 600 and hit[2] == ver:
        return hit[1]
    win = planned_windows(sh, kinds=True)
    if not hit or hit[1] != win:
        PlannedTime.objects.filter(shift=sh).delete()
        PlannedTime.objects.bulk_create([PlannedTime(shift=sh, line=sh.line, start=a, end=b, kind=k[:60]) for a, b, k in win])
    if len(_planned_cache) > 200:
        _planned_cache.clear()
    _planned_cache[sh.id] = (t, win, ver)
    return win


def minus_planned(start, end, windows):
    """Pieces of [start, end) outside the planned windows."""
    pieces = [(start, end)]
    for a, b in windows:
        nxt = []
        for s, e in pieces:
            if b <= s or a >= e:
                nxt.append((s, e))
            else:
                if s < a:
                    nxt.append((s, a))
                if b < e:
                    nxt.append((b, e))
        pieces = nxt
    return [(s, e) for s, e in pieces if (e - s).total_seconds() >= 60]


def add_down(sh, start, end, reason=None):
    """Log a stop as downtime. Planned time (breaks, lunch, start-up) inside it is left out; what remains is
    logged only if it adds up to the Rules > minDown minutes (changeovers are always logged)."""
    if not start or not end or end <= start:
        return None   # nothing to log (a stop that began after its end: a boundary inside a minute)
    if reason == "Changeover":   # a changeover's time counts through breaks, but never when no shift is scheduled
        pieces = minus_planned(start, end, [(a, b) for a, b, k in planned_windows(sh, kinds=True) if k == "No shift scheduled"])
    else:
        pieces = minus_planned(start, end, planned_windows(sh))
    total = sum((e - s).total_seconds() for s, e in pieces) / 60
    if not pieces or (reason != "Changeover" and total < rules()["minDown"]):
        return None
    d = None
    for s, e in pieces:
        if e <= s:
            continue
        d = Downtime.objects.create(shift=sh, line=sh.line, mo=sh.mo.number if sh.mo else "", start_time=s, end_time=e,
                                    minutes=max(1, round((e - s).total_seconds() / 60)), reason=reason,
                                    notes=f"{sh.stop_what} stopped" if reason != "Changeover" and sh.stop_what and sh.stop_what != sh.line else "")
        event("downtime", {"line": d.line, "start": s, "end": e, "minutes": d.minutes, "reason": reason})
    return d


def tick(machine, sample, t):
    """One minute of machine data. sample = {"ppm": .., "count": .., "recipe": .., "run": True/False} or None when
    the feed is offline. "run" is the machine's run signal (High/Low) when it has one; without it the line counts
    as stopped at or below the stop speed."""
    ls, _ = LineState.objects.get_or_create(machine=machine)
    ls.last_tick = t
    sh = ShiftRun.objects.select_for_update().filter(machine=machine, active=True).select_related("mo").first()
    if sh:
        sh = roll_over(sh, t)   # its window (shift, or the time between shifts) is over: the next window's log
    if not sh and sample is not None:   # data with no log open: the log always runs
        sh = open_log(machine, t)
    if not sh:
        ls.save(update_fields=["last_tick"])
        return
    ppm_raw = to_number(sample.get("ppm")) if sample else None
    if ppm_raw is None:
        if ls.gap == 0 and sh.stop_start:
            # The feed just went quiet during a stop. Count the stop only up to the last real reading, so
            # time with no machine data never shows up as downtime.
            last_real = t - timedelta(minutes=1)
            if (last_real - sh.stop_start).total_seconds() / 60 >= rules()["minDown"]:
                add_down(sh, sh.stop_start, last_real)
            sh.stop_start = None
            sh.save(update_fields=["stop_start"])
        ls.gap += 1
        ls.save(update_fields=["last_tick", "gap"])
        return
    ls.gap = 0
    ls.save(update_fields=["last_tick", "gap"])
    # A changeover doesn't stop the machine's record: its speed, run signal and parts are kept as they are, and only
    # the time it's actually stopped during a changeover is Changeover downtime (not the whole changeover).
    co = sh.state == "changeover"
    r = rules()
    ppm = max(0, round(ppm_raw))
    planned = any(a < t <= b for a, b, _ in planned_for_tick(sh, t))
    signal = sample.get("run")
    main_runs = signal if isinstance(signal, bool) else ppm > r["stopPpm"]
    # two machines running together (a second run signal): the line runs only while both do
    second = sample.get("run2")
    second_runs = second if isinstance(second, bool) else True
    running = main_runs and second_runs
    stopped = [n for n, ok in ((machine.name, main_runs), (sample.get("run2Name") or "Second machine", second_runs)) if not ok]
    recipe = str(sample.get("recipe") or "")[:80]
    reading = PpmReading.objects.create(machine=machine, line=machine.name, shift=sh, t=t, ppm=ppm, planned=planned, run=running,
                                        recipe=recipe)
    units = 0
    cnt = to_number(sample.get("count"))
    # A machine with a counter makes parts only when its counter goes up: speed on the screen isn't parts made
    # (it can run without cutting). Speed only stands in for parts on a machine with no counter at all.
    counted = has_counter(machine, sample)
    if counted and (cnt is None or cnt < 0):
        pass   # no counter value this minute: nothing counted, never a guess from speed
    elif cnt is not None and cnt >= 0 and machine.count_kind == "minute":
        # the value is filters made per minute (a rate, not a total): each minute's reading is that minute's filters;
        # fractions carry over to the next minute
        sh.acc += float(cnt)
        units = int(sh.acc)
        sh.acc -= units
    elif cnt is not None and cnt >= 0:
        c = int(cnt)
        if sh.last_count is not None and c >= sh.last_count:
            units = c - sh.last_count
        sh.last_count = c
    elif not machine.count_from_speed:
        pass   # no counter, and counting from the speed is off for this machine (Admin › Machines)
    else:
        sh.acc += ppm
        per = pleats_for(sh)
        units = int(sh.acc // per) if per > 0 else 0
        sh.acc = sh.acc - units * per if per > 0 else 0.0
    held = recipe_watch(sh, recipe, t, units)
    if units > 0:
        reading.units = units
        reading.save(update_fields=["units"])
        sh.count += units
        if sh.mo and held:
            pass   # made on another recipe than the MO's: kept in sh.rx for the MO it turns out to be
        elif sh.mo:
            stagework.add_made(sh.machine, sh.mo_id, units)
            sh.mo_count += units
        elif sh.co and sh.co.get("ranAt"):
            if sh.co.get("newMo"):
                stagework.add_made(sh.machine, sh.co["newMo"], units)
                sh.co = {**sh.co, "made": int(sh.co.get("made") or 0) + units}
            else:
                sh.co = {**sh.co, "pending": int(sh.co.get("pending") or 0) + units}   # given to the MO picked at Finish
        elif co and sh.co and not sh.co.get("inkjet") and sh.co.get("stopped"):
            sh.co = {**sh.co, "runUnits": int(sh.co.get("runUnits") or 0) + units}   # if this run ends the changeover: the new MO's
        elif co and sh.co and sh.co.get("inkjet") and sh.co.get("newMo"):
            # an inkjet-only changeover: the line keeps running, already making the new MO
            stagework.add_made(sh.machine, sh.co["newMo"], units)
            sh.co = {**sh.co, "made": int(sh.co.get("made") or 0) + units}
            ShiftRun.objects.filter(pk=sh.pk).update(co=sh.co)
    if not running:
        if co and sh.co and (sh.co.get("runSince") or not sh.co.get("stopped")):
            sh.co = {**sh.co, "stopped": True}   # stopped to change over: from now on, running again means it's done
            sh.co.pop("runSince", None)   # a short test run: the changeover goes on (its parts were test parts)
            sh.co.pop("runUnits", None)
        if not sh.stop_start:
            sh.stop_start = t - timedelta(minutes=1)
            sh.stop_what = " and ".join(stopped)[:120]
        elif stopped and sh.stop_what != " and ".join(stopped)[:120]:
            sh.stop_what = " and ".join(dict.fromkeys(sh.stop_what.split(" and ") + stopped))[:120]
        if not co:
            sh.state = "stopped"   # (a line in a changeover stays in its changeover)
    else:
        if sh.stop_start:
            end = t - timedelta(minutes=1)  # the last stopped minute
            if co:
                add_down(sh, sh.stop_start, end, "Changeover")   # stopped during the changeover
            elif (end - sh.stop_start).total_seconds() / 60 >= r["minDown"]:
                add_down(sh, sh.stop_start, end)
            sh.stop_start = None
            sh.stop_what = ""
        if co and sh.co and not sh.co.get("inkjet") and sh.co.get("start") and sh.co.get("stopped"):
            # (running before the first stop is running out the old MO's last parts: still a changeover)
            since = int(sh.co.get("runSince") or ms(t - timedelta(minutes=1)))
            sh.co = {**sh.co, "runSince": since}
            if (ms(t) - since) / 60000 >= float(r.get("coRunMin", 3) or 3):
                # it has been running: the changeover is done on the machine. Its time ends when it started running
                # (not when someone gets to Finish), and stops from here on are ordinary downtime with a reason.
                ran = from_ms(since)
                co_piece(sh, ran, "machine ran")
                run_units = int(sh.co.pop("runUnits", 0) or 0)   # made since it started running: the new MO's
                sh.co = {**sh.co, "ranAt": since}
                if run_units:
                    if sh.co.get("newMo"):
                        stagework.add_made(sh.machine, sh.co["newMo"], run_units)
                        sh.co["made"] = int(sh.co.get("made") or 0) + run_units
                    else:
                        sh.co["pending"] = int(sh.co.get("pending") or 0) + run_units
                sh.state, co = "running", False
                sh.qc_after_co, sh.qc_due_at = True, ran
                event("co_ran", {"line": sh.line, "at": since})
                notify(f"{sh.line} is running: the changeover's time ended at {fmt_t(ran)}. "
                       "Finish the changeover (steps and next MO) on the kiosk.", "co", lines=[sh.line])
        if not co:
            sh.state = "running"
            if sh.qc_after_co and not sh.qc_due_at:   # first running minute after a changeover: QC is due now
                sh.qc_due_at = t - timedelta(minutes=1)
    sh.save(update_fields=["count", "mo_count", "acc", "last_count", "stop_start", "state", "qc_due_at", "qc_after_co", "stop_what", "co", "rx"])


RECIPE_CONFIRM = 2   # minutes in a row on another recipe before the MO is taken to have ended


def recipe_watch(sh, recipe, t, units):
    """The machine reports the recipe it runs. The MO's recipe is the one the machine ran when the MO began; a change
    to another recipe (2 minutes in a row, so a glance at another recipe doesn't count) means the old filter isn't
    being made any more: the MO's time ends at the change, and what is made from then on is held for the next MO
    (given to it when it's scanned or the changeover finishes). An inkjet-only change keeps the recipe, so it's
    timed as before. Returns True when this minute's units are held."""
    if not recipe or not sh.mo_id or sh.co:
        return False
    rx = dict(sh.rx or {})
    if rx.get("mo") != sh.mo_id:
        sh.rx = {"mo": sh.mo_id, "recipe": recipe}   # the recipe this MO runs with
        return False
    if recipe == rx.get("recipe"):
        if rx.get("off"):   # back on the MO's recipe: what was held is this MO's after all
            held = int(rx.get("held") or 0)
            if held:
                stagework.add_made(sh.machine, sh.mo_id, held)
                sh.mo_count += held
        sh.rx = {"mo": sh.mo_id, "recipe": recipe}
        return False
    if rx.get("to") != recipe:   # another recipe: start counting the minutes on it (once off, the change time stays)
        rx.update(to=recipe, n=0, **({} if rx.get("off") else {"changed": ms(t - timedelta(minutes=1))}))
    rx["n"] = int(rx.get("n") or 0) + 1
    if not rx.get("off") and rx["n"] >= RECIPE_CONFIRM:
        # confirmed: the filters counted since the change were the new filter's, not this MO's
        since = from_ms(rx["changed"])
        back = PpmReading.objects.filter(shift=sh, t__gt=since, t__lt=t).aggregate(n=Sum("units"))["n"] or 0
        back = max(0, min(int(back), sh.mo_count))
        if back:
            stagework.add_made(sh.machine, sh.mo_id, -(back))
            sh.mo_count -= back
        rx.update(off=True, held=back)
        notify(f"{sh.line} changed recipe from {rx['recipe']} to {recipe} at {fmt_t(since)}: MO {sh.mo.number} can't still be running, so its "
               f"time ends there. Scan the next MO (or End order) on the kiosk; what's made from then on goes to it.", "co", lines=[sh.line])
        event("recipe_change", {"line": sh.line, "mo": sh.mo.number, "from": rx["recipe"], "to": recipe, "at": since})
    if rx.get("off"):
        rx["held"] = int(rx.get("held") or 0) + units
        sh.rx = rx
        return True
    sh.rx = rx
    return False


def recipe_cut(sh):
    """(when the MO's recipe changed, units held since) when the machine changed to another recipe, else (None, 0)."""
    rx = sh.rx or {}
    if rx.get("off") and rx.get("mo") == sh.mo_id and rx.get("changed"):
        return from_ms(rx["changed"]), int(rx.get("held") or 0)
    return None, 0


def close_stop(sh, t):
    if sh.stop_start:
        if (t - sh.stop_start).total_seconds() / 60 >= rules()["minDown"]:
            add_down(sh, sh.stop_start, t)
        sh.stop_start = None
        sh.stop_what = ""


def shift_stats(sh):
    if not sh:
        return {"mins": 0, "run": 0, "down": 0, "uptime": 100}
    win = planned_windows(sh)
    n = r = 0
    for t, running in PpmReading.objects.filter(shift=sh).values_list("t", "run"):
        if not running and any(a < t <= b for a, b in win):
            continue  # stopped for a planned break or start-up: not downtime
        n += 1
        r += bool(running)
    return {"mins": n, "run": r, "down": n - r, "uptime": round(r / n * 100) if n else 100}


# every record that names a machine or line as text (tests/test_rename_machine.py checks no model is missing)
RENAMED = (("hmi.ShiftRun", "line"), ("hmi.PpmReading", "line"), ("hmi.Downtime", "line"), ("hmi.QCCheck", "line"),
           ("hmi.RollTag", "line"), ("hmi.ShiftNote", "line"), ("hmi.MoRun", "line"), ("hmi.MachineError", "line"),
           ("hmi.Ticket", "machine"), ("hmi.Ticket", "line"), ("hmi.PMTask", "machine"), ("hmi.RollTagPhoto", "line"),
           ("hmi.DataSource", "line"), ("hmi.AutoQC", "line"), ("hmi.InboundRecord", "line"), ("hmi.AlertLog", "line"),
           ("hmi.PlannedTime", "line"), ("hmi.ChangeoverPiece", "line"), ("supervisor.HistoryEdit", "line"),
           ("maintenance.InventoryMove", "machine"), ("maintenance.Asset", "machine"), ("maintenance.Meter", "machine"),
           ("instructions.Ack", "machine"), ("packkiosk.PalletTag", "line"), ("sensors.Sensor", "machine"),
           ("sensors.SensorAlarm", "machine"), ("sensors.SensorValue", "machine"))
# kept once per machine: a copy the new name already has wins (caches and read marks)
RENAMED_ONCE = (("hmi.ChangeoverCache", "machine", "part"), ("hmi.ToolingCache", "machine", "part"),
                ("hmi.NoticeRead", "line", "notice"))
# lists of machine names: the Goes on ticks, alert contacts' lines, notices' lines
RENAMED_LISTS = (("maintenance.InventoryItem", "fit_machines"), ("hmi.AlertContact", "lines"), ("hmi.Notice", "lines"))


def rename_machine_records(old, new):
    """Carry a machine's records over to its new name. Used by the kiosk Admin page and the Scheduler."""
    if not old or old == new:
        return
    from django.apps import apps
    for label, field in RENAMED:
        apps.get_model(label).objects.filter(**{field: old}).update(**{field: new})
    for label, field, key in RENAMED_ONCE:
        model = apps.get_model(label)
        for c in model.objects.filter(**{field: old}):
            if model.objects.filter(**{key: getattr(c, key), field: new}).exists():
                c.delete()
            else:
                setattr(c, field, new)
                c.save(update_fields=[field])
    for label, field in RENAMED_LISTS:
        for r in apps.get_model(label).objects.all():
            names = getattr(r, field) or []
            if isinstance(names, list) and old in names:
                setattr(r, field, list(dict.fromkeys(new if n == old else n for n in names)))
                r.save(update_fields=[field])
    from labor.sync import rename_machine
    rename_machine(old, new)   # the Labor Budget's line keeps its crew


# ------------------------------------------------------------------ commands
CMD, ROLE = {}, {}


def cmd(name, role="user"):
    def deco(fn):
        CMD[name], ROLE[name] = fn, role
        return fn
    return deco


def refresh_schedule(by):
    from scheduler.engine import refresh_floor_queue
    refresh_floor_queue(by=by)


@cmd("startShift")
def start_shift(p, ctx):
    m = line_of(p.get("line") or ctx.line)
    need(m, "Pick which machine this screen is for.")
    m = Machine.objects.select_for_update().get(pk=m.pk)  # two screens can't start a shift on one machine at once
    if not m.active:
        from .kscreen import lockout_for
        lock = lockout_for(m.name)
        need(False, f"{m.name} is locked out by maintenance (request #{lock.pk}: {lock.type}). It can run once it's returned to service."
             if lock else f"{m.name} is out of service.")
    need(ctx.user.trained.filter(pk=m.pk).exists(), f"You are not trained on {m.name}. Pick another machine or ask your shift lead.")
    cur = active_run(m)
    need(not cur or unattended(cur), f"{m.name} already has a shift running since {fmt_t(cur.start) if cur else ''}. End it first.")
    safety = p.get("safety") or []
    need(isinstance(safety, list) and len(safety) == len(config()["safety"]) and all(safety),
         "Every safety item must be checked before the line runs.")
    acks = {str(x) for x in (p.get("acks") or [])}
    must = handoffs(m.name, ctx.now)
    need(all(str(n.pk) in acks for n in must), "Read the handoff notes and tick each one before you start.")
    from . import pm as _pm
    pm_done = _pm.log_at_start(m.name, p.get("pmTasks") if isinstance(p.get("pmTasks"), list) else [], ctx.now, ctx.by)   # PM due, ticked
    if pm_done:
        audit(ctx, f"{m.name}: PM done at shift start by {ctx.by}: {', '.join(pm_done)}")
    for n in must:
        ShiftNote.objects.filter(pk=n.pk, acked_t__isnull=True).update(acked_by=ctx.user.name, acked_t=ctx.now)
    mo = None
    if p.get("mo"):
        mo = pick_order(m, p["mo"])
        need(mo, f"MO {p['mo']} is not an open order" + (f" with {dict(STAGES).get(m.stage, '')} still to do" if stagework.is_stage(m) else "")
             + ". Check the number or pick one from the schedule.")
        need(not queued_elsewhere(mo, m), f"MO {mo.number} is scheduled on {mo.line.name if mo.line else ''}, not {m.name}.")
        need(not running_elsewhere(mo, m), f"MO {mo.number} is already running on another machine.")
    elif str(p.get("part") or "").strip():   # nothing to run on the schedule: run by filter number (a supervisor assigns the MO later)
        no_floor_mo(m)
        may_run_without_mo(m, ctx)
        part = _filter_number(p)
        qty = str(p.get("qty") or "").strip()
        need(not qty or (qty.isdigit() and 0 < int(qty) <= 10_000_000), "Enter how many as a whole number, or leave it blank.")
        mo = make_floor_mo(m, part, qty, ctx)
        audit(ctx, f"No MO on {m.name}: {ctx.by} started running {part} as {mo.number} (nothing on the schedule)")
        notify(f"{m.name} is running {part} without an MO ({mo.number}), started by {ctx.by}. Assign its MO in Supervisor › MO runs.", "planner")
    picked = None
    co_going = bool(cur and cur.state == "changeover" and cur.co)
    if cur and mo and cur.mo_id and cur.mo_id != mo.pk and cur.count and not co_going and not recipe_cut(cur)[0]:
        # the line ran another MO while nobody was logged in: when did it change over? (a stop in this shift, or
        # before this shift: then a supervisor sorts out the earlier logs)
        at = str(p.get("coAt") or "")
        need(at, f"{m.name} was on MO {cur.mo.number} with nobody logged in. Pick when it changed over to MO {mo.number}.")
        if at == "now":   # stopped for it right now (the stop isn't over, so it isn't a downtime entry yet)
            picked = Downtime(start_time=cur.stop_start or ctx.now, end_time=ctx.now, minutes=0)
        elif at != "before":
            sid = at.replace("stop:", "")
            picked = Downtime.objects.filter(pk=int(sid), shift=cur).first() if sid.isdigit() else None
            need(picked, "That stop isn't in this shift. Pick it again.")
    if cur:
        # take over what was recorded with nobody logged in: since the shift began it is this operator's
        sh = ShiftRun.objects.select_for_update().get(pk=cur.pk)
        co_piece(sh, ctx.now, "picked up")   # a changeover passed over: the wait with nobody on it is its own piece
        sh.person, sh.user_name = ctx.user, ctx.user.name
        sh.issues, sh.safety = str(p.get("issues") or "").strip(), safety
        sh.pm = p.get("pm") if isinstance(p.get("pm"), list) else []
        sh.qc_last, sh.offer = ctx.now, ""
        cut, held = recipe_cut(sh)
        if cut and mo and sh.mo_id == mo.pk:   # the recipe changed, but it's still this MO: the held filters are its own
            if held:
                stagework.add_made(sh.machine, mo.pk, held)
                sh.mo_count += held
            sh.rx = None
        elif cut and mo and not co_going:
            # the machine reported the change of recipe: the old MO ended then, and the new one began then
            old = sh.mo
            MoRun.objects.create(shift=sh, line=sh.line, mo=old.number, item=old.part, qty=sh.mo_count, start_time=sh.mo_start or sh.start,
                                 end_time=cut)
            if held:
                stagework.add_made(sh.machine, mo.pk, held)
            sh.mo, sh.mo_start, sh.mo_count, sh.rx = mo, cut, held, None
            audit(ctx, f"{m.name}: MO {old.number} → {mo.number} at {fmt_t(cut)}, when the machine changed recipe "
                       f"({sh.count - held:,} before, {held:,} after)")
        elif mo and sh.mo_id != mo.pk and picked:
            # changed over during that stop: what was made before it stays on the old MO (its own MO run), what was
            # made after it goes to the new one, and the stop is the changeover
            old, start = sh.mo, sh.mo_start or sh.start
            before = PpmReading.objects.filter(shift=sh, t__gte=start, t__lte=picked.start_time).aggregate(n=Sum("units"))["n"] or 0
            before = max(0, min(int(before), sh.mo_count))
            after = sh.mo_count - before
            if after:
                stagework.add_made(sh.machine, old.pk, -(after))
                stagework.add_made(sh.machine, mo.pk, after)
            MoRun.objects.create(shift=sh, line=sh.line, mo=old.number, item=old.part, qty=before, start_time=start, end_time=picked.start_time)
            if picked.pk:
                picked.reason = "Changeover"
                picked.notes = (picked.notes + " · " if picked.notes else "") + f"Changeover with nobody logged in (picked by {ctx.user.name} at Start of shift)"
                picked.save(update_fields=["reason", "notes"])
            if picked.pk:
                ChangeoverPiece.objects.create(machine=m, line=m.name, co_id=uuid.uuid4().hex[:16], shift=sh, by="", shift_name=sh.shift_name,
                                               start=picked.start_time, end=picked.end_time, minutes=picked.minutes or 0, old_mo=old.number,
                                               new_mo=mo.number, ended="nobody logged in", note=f"Picked by {ctx.user.name} at Start of shift")
            sh.mo, sh.mo_start, sh.mo_count = mo, picked.end_time, after
            audit(ctx, f"{m.name}: changed over from MO {old.number} to {mo.number} with nobody logged in, during the stop at "
                       f"{fmt_t(picked.start_time)} ({before:,} on {old.number}, {after:,} on {mo.number})")
        elif mo and sh.mo_id != mo.pk and co_going:
            # a changeover under way (passed over): the MO scanned is the one it changes over to; the log stays in
            # the changeover until it's finished on the kiosk
            sh.co = {**sh.co, "newMo": sh.co.get("newMo") or mo.pk}
        elif mo and sh.mo_id != mo.pk:
            if sh.mo_id and sh.mo_count:   # the log carried another MO: its count moves to the one scanned
                stagework.add_made(sh.machine, sh.mo_id, -(sh.mo_count))
                if p.get("coAt") == "before":   # changed over before this shift: a supervisor checks the earlier logs
                    text = (f"{m.name}: MO changed from {sh.mo.number} to {mo.number} with nobody logged in, before {ctx.user.name}'s shift. "
                            f"Supervisor: check the earlier logs (Supervisor › MO runs) and move the parts to the right MO.")
                    audit(ctx, text)
                    notify(text, "co", lines=[m.name])
            sh.mo, sh.mo_start, sh.mo_count = mo, sh.start, sh.count
            if sh.count:
                stagework.add_made(sh.machine, mo.pk, sh.count)
        sh.save()
        if mo:
            claim(mo, m, ctx.user.name, ctx.now)
        audit(ctx, f"Took over {m.name}'s {sh.shift_name or 'shift'} recorded since {fmt_t(sh.start)} with no one logged in"
                   + (f" ({sh.count:,} made, now on MO {mo.number})" if mo and sh.count else ""))
        event("shift_start", {"line": m.name, "mo": mo.number if mo else None, "user": ctx.user.name, "issues": sh.issues, "since": ms(sh.start)})
        return {"msg": f"Shift started on {m.name}: everything recorded since {fmt_t(sh.start)} is yours"
                       + (f" ({sh.count:,} made)" if sh.count else "")}
    w = machine_window(m, ctx.now)   # this machine's own shifts (the same naming the logs it opens use)
    sh = ShiftRun.objects.create(machine=m, line=m.name, person=ctx.user, user_name=ctx.user.name, shift_name=(w or {}).get("name", ""),
                                 start=ctx.now, mo=mo, mo_start=ctx.now, state="running", issues=str(p.get("issues") or "").strip(),
                                 safety=safety, pm=p.get("pm") if isinstance(p.get("pm"), list) else [], qc_last=ctx.now)
    if mo:
        claim(mo, m, ctx.user.name, ctx.now)
    event("shift_start", {"line": m.name, "mo": mo.number if mo else None, "user": ctx.user.name, "issues": sh.issues})
    return {"msg": f"Shift started on {m.name} at {fmt_t(ctx.now)}"}


def take_log(sh, person, ctx, why):
    """Make a log this person's (it was nobody's)."""
    co_piece(sh, ctx.now, "picked up")
    sh.person, sh.user_name, sh.offer, sh.qc_last = person, person.name, "", ctx.now
    sh.save(update_fields=["person", "user_name", "offer", "qc_last", "co"])
    audit(ctx, f"{person.name} {why} on {sh.line} ({sh.shift_name}, since {fmt_t(sh.start)})")
    event("shift_start", {"line": sh.line, "mo": sh.mo.number if sh.mo else None, "user": person.name, "since": ms(sh.start)})


@cmd("carryOn", "none")
def carry_on(p, ctx):
    """The prompt at a shift change: "[Name], working into the next shift?" Yes: the new window's log is theirs.
    No: it stays nobody's until someone starts their shift."""
    sh = ShiftRun.objects.select_for_update().select_related("mo").filter(pk=p.get("id") or 0, active=True).first()
    need(sh and unattended(sh) and sh.offer, "That shift change was already answered.")
    person = Person.objects.filter(pk=int(sh.offer) if sh.offer.isdigit() else 0, active=True).first()
    if not p.get("yes") or not person:
        sh.offer = ""
        sh.save(update_fields=["offer"])
        return {"msg": f"{sh.line} is waiting for the {sh.shift_name} operator to start their shift."}
    take_log(sh, person, Ctx(user=person, t=ctx.now), f"kept working into {sh.shift_name}")
    return {"msg": f"{person.name} is working into {sh.shift_name} on {sh.line}"}


@cmd("changeOperator")
def change_operator(p, ctx):
    """Change Operator on the kiosk: the person logging in takes the line over from now. The one before keeps
    everything up to now; the log carries on with the same MO under the new person."""
    m = line_of(p.get("line") or ctx.line)
    need(m, "Pick which machine this screen is for.")
    need(ctx.user.trained.filter(pk=m.pk).exists(), f"{ctx.user.name} isn't trained on {m.name}. Ask your shift lead.")
    sh = ShiftRun.objects.select_for_update().select_related("mo").filter(machine=m, active=True).first()
    need(sh, f"{m.name} has no log running.")
    if unattended(sh):
        take_log(sh, ctx.user, ctx, "took over")
        return {"msg": f"{ctx.user.name} is on {m.name} now"}
    need(sh.person_id != ctx.user.pk, f"{ctx.user.name} is already the operator on {m.name}.")
    before, mo, was_co = sh.user_name, sh.mo, bool(sh.co) and (sh.state == "changeover" or bool(sh.co.get("ranAt")))
    sh._stopped_at, sh._stopped_what = sh.stop_start, sh.stop_what
    close_log(sh, ctx.now, why="operator change")
    co = dict(sh.co) if was_co else None
    new = ShiftRun.objects.create(machine=m, line=m.name, person=ctx.user, user_name=ctx.user.name, shift_name=sh.shift_name, start=ctx.now,
                                  mo=mo if mo and mo.status == "OPEN" else None, mo_start=ctx.now,
                                  state="changeover" if co and not co.get("ranAt") else "running",
                                  co=co, qc_last=ctx.now, safety=sh.safety, pm=sh.pm, **_carried(sh, ctx.now))
    audit(ctx, f"Operator change on {m.name}: {before} → {ctx.user.name}")
    event("shift_start", {"line": m.name, "mo": new.mo.number if new.mo else None, "user": ctx.user.name, "change": before})
    return {"msg": f"{ctx.user.name} took over {m.name} from {before}"}


def pass_over(sh, ctx, ended, note):
    """The operator's part of a changeover ends; the changeover goes on in a log with nobody on it yet, for the next
    operator or shift, with their note."""
    note = str(note or "").strip()[:500]
    m = sh.machine
    close_log(sh, ctx.now, why=ended, note=note)
    co = dict(sh.co)
    co["handoff"] = {"by": sh.user_name, "shift": sh.shift_name, "t": ms(ctx.now), "note": note}
    sh.co = None
    sh.save(update_fields=["co"])
    nxt = open_log(m, ctx.now, start=ctx.now, co=co, force=True, carry=sh, at=ctx.now)
    audit(ctx, f"{sh.user_name} passed over the changeover on {sh.line}" + (f": {note}" if note else ""))
    event("co_pass", {"line": sh.line, "by": sh.user_name, "note": note})
    return nxt


@cmd("coPass")
def co_pass(p, ctx):
    """Pass over: at the end of a shift (or any time), hand the changeover under way to the next operator or shift."""
    sh = shift_of(p, ctx)
    need(not unattended(sh), "Nobody is logged in on this machine. Start your shift to work on the changeover.")
    need(sh.state == "changeover" and sh.co and sh.co.get("start"), "There's no changeover under way to pass over.")
    pass_over(sh, ctx, "passed over", p.get("note"))
    return {"msg": f"Changeover on {sh.line} passed over. The next operator picks it up where you left off."}


def take_rolls(p, mo):
    """Rolls used on this order in this run, as the operator entered it: required (Admin › Rules › rollsLog) unless
    that's off, then None when blank. Added to the order's total."""
    raw = str(p.get("rolls") if p.get("rolls") is not None else "").strip()
    if raw == "":
        need(not int(rules().get("rollsLog", 1) or 0), f"Enter how many media rolls you used on MO {mo.number} (0 if none).")
        return None
    n = to_number(raw)
    need(n is not None and float(n).is_integer() and 0 <= n <= 1000, "Enter the rolls used as a whole number (0 if none).")
    return int(n)


def add_rolls(mo, n):
    if n:
        MO.objects.filter(pk=mo.pk).update(rolls_used=F("rolls_used") + n)
        mo.rolls_used = (mo.rolls_used or 0) + n


@cmd("endShift")
def end_shift(p, ctx):
    sh = shift_of(p, ctx)
    if sh.state == "changeover" and sh.co and sh.co.get("start") and sh.person_id:
        # ending a shift in the middle of a changeover passes it over (it is never lost)
        sh.end_issues = str(p.get("issues") or "").strip()
        sh.save(update_fields=["end_issues"])
        pass_over(sh, ctx, "shift ended", sh.end_issues)
        return {"msg": f"Shift ended on {sh.line}. The changeover was passed over to the next operator."}
    if sh.mo:
        rolls = take_rolls(p, sh.mo)
        add_rolls(sh.mo, rolls)
        MoRun.objects.create(shift=sh, line=sh.line, mo=sh.mo.number, item=sh.mo.part, qty=sh.mo_count, rolls=rolls,
                             start_time=sh.mo_start or sh.start, end_time=ctx.now)
    close_stop(sh, ctx.now)
    sh.end_issues = str(p.get("issues") or "").strip()
    st = shift_stats(sh)
    sh.active, sh.end, sh.mo, sh.state, sh.co = False, ctx.now, None, "idle", None
    sh.uptime, sh.down_mins = st["uptime"], st["down"]
    sh.save()
    event("shift_end", {"line": sh.line, "count": sh.count, "uptime": st["uptime"], "down": st["down"]})
    return {"msg": f"Shift ended on {sh.line}"}


@cmd("coOpen")
def co_open(p, ctx):
    sh = shift_of(p, ctx)
    if not sh.co:
        sh.co = {"step": 1, "start": None, "oldMo": sh.mo_id, "newMo": None, "done": [], "steps": None, "settings": [], "src": "admin"}
        sh.save(update_fields=["co"])


@cmd("coCancel")
def co_cancel(p, ctx):
    sh = shift_of(p, ctx)
    need(not sh.co or sh.co.get("step") == 1, "This changeover has started. Finish it to keep running.")
    sh.co = None
    sh.save(update_fields=["co"])


@cmd("coEnd")
def co_end(p, ctx):
    sh = shift_of(p, ctx)
    co = sh.co
    need(co and co.get("step") == 1, "Open the changeover first.")
    mo = MO.objects.select_for_update().filter(pk=co.get("oldMo")).first()   # locked: no lost update from the ticker
    if mo:
        raw = str(p.get("qty") if p.get("qty") is not None else "").strip()
        need(raw != "", "Enter the final count for this run (the counter shows how many were counted).")
        q = to_number(raw)
        logged = run_scrap(sh, mo)
        sc = to_number(p.get("scrap")) if str(p.get("scrap") or "").strip() != "" else logged
        need(q is not None and float(q).is_integer() and 0 <= q <= 10_000_000, "Enter the final count for this run as a whole number.")
        need(sc is not None and float(sc).is_integer() and 0 <= sc <= 10_000_000, "Enter scrap as a whole number (0 if none).")
        rolls = take_rolls(p, mo)
        n = len(machine_list("endSteps", sh.line))
        checks = p.get("checks") if isinstance(p.get("checks"), list) else []
        need(len(checks) >= n and all(checks[:n]), f"Check off all {n} end-of-order items first.")
        q, sc = int(q), int(sc)
        stage = stagework.is_stage(sh.machine)
        if stage:   # a later-stage machine: its count is its stage's progress; "close" completes the stage, not the order
            stagework.add_made(sh.machine, mo.pk, q - sh.mo_count)
            stagework.end_job(sh.machine, mo, bool(p.get("close")), ctx.now)
        else:
            mo.produced = max(0, mo.produced + q - sh.mo_count)
        mo.scrap = max(0, mo.scrap + sc - logged)   # scrap already logged this run (QC checks, disapprovals) is in it
        if p.get("close") and not stage:
            mo.status = "CLOSE"
            mo.line, mo.seq = None, 0
        mo.rolls_used = (mo.rolls_used or 0) + (rolls or 0)
        mo.save(update_fields=["produced", "scrap", "status", "line", "seq", "rolls_used"])
        cut, held = recipe_cut(sh)
        MoRun.objects.create(shift=sh, line=sh.line, mo=mo.number, item=mo.part, qty=q, scrap=sc, rolls=rolls,
                             start_time=sh.mo_start or sh.start, end_time=cut or ctx.now)
        if cut:   # the machine changed recipe before End order: what it made since is the next MO's
            co["pending"] = int(co.get("pending") or 0) + held
            co["recipeAt"] = ms(cut)
        event("mo_end", {"mo": mo.number, "qty": q, "scrap": sc, "rolls": rolls, "closed": mo.status == "CLOSE",
                         **({"stage": sh.machine.stage, "stageDone": bool(p.get("close"))} if stage else {})})
        co["ended"] = {"mo": mo.number, "qty": q, "scrap": sc, "rolls": rolls, "by": ctx.by, "t": ms(ctx.now), "checks": n}
    # a stop under way goes on as part of the changeover: when it ends it's Changeover downtime, from when it began
    sh.mo, sh.state, sh.override = None, "changeover", None
    co.update({"start": ms(ctx.now), "step": 2, "first": ms(ctx.now), "id": uuid.uuid4().hex, "doneBy": {}, "pieces": []})
    sh.co = co
    sh.save()
    if mo and (mo.status == "CLOSE" or stagework.is_stage(sh.machine)):
        refresh_schedule("closing an MO" if not stagework.is_stage(sh.machine) else f"{sh.line} ending an order")


def _order_family(mo):
    """An order and its stage MOs (1MG…, 2MG…): closed and reopened together."""
    top = mo.parent or mo
    return [top] + list(MO.objects.filter(parent=top))


@cmd("moClose", "orders.close")
def mo_close(p, ctx):
    """A supervisor closes (cancels) an order, with or without a shift on the machine. If it's running, that run ends
    with the machine's count (or the count entered); a changeover ending it or heading to it goes back to picking the
    next MO. The order and its stage MOs close and every one of its jobs comes off the schedule."""
    from scheduler.models import Job
    mo = MO.objects.filter(pk=to_number(p.get("id")) or 0).first() if p.get("id") else None
    need(mo, "That order no longer exists. Reload the page.")
    fam = [MO.objects.select_for_update().get(pk=m.pk) for m in _order_family(mo)]
    top, ids = fam[0], {m.pk for m in fam}
    jobs = Job.objects.filter(mo_id__in=ids)
    need(any(m.status == "OPEN" for m in fam) or jobs.exists(), f"MO {top.floor_number} is already closed.")
    why = str(p.get("why") or "").strip()
    need(why, "Say why the order is being closed (e.g. cancelled by the customer, short-closed in S2K).")
    notes = []
    active = list(ShiftRun.objects.select_for_update().filter(active=True))
    running = [sh for sh in active if sh.mo_id in ids]
    # the close window shows one run and posts its line: the numbers typed there are that run's only. Any other run of
    # the order ends with its own count and logged scrap. (No line posted and one run: the numbers are its.)
    shown = str(p.get("line") or "").strip() or (running[0].line if len(running) == 1 else None)

    def typed(key, default, top, msg):
        raw = str(p.get(key) if p.get(key) is not None else "").strip()
        if raw == "":
            return default
        v = to_number(raw)
        need(v is not None and float(v).is_integer() and 0 <= v <= top, msg)
        return int(v)

    for sh in active:
        co = sh.co or {}
        if sh.mo_id not in ids and co.get("oldMo") not in ids and co.get("newMo") not in ids:
            continue
        fields = set()
        if sh.mo_id in ids:   # it's running: end the run as End order would, with what the machine counted
            mo_run = next(m for m in fam if m.pk == sh.mo_id)
            logged = run_scrap(sh, mo_run)
            if sh.line == shown:
                q = typed("qty", int(sh.mo_count or 0), 10_000_000, "Enter the final count for this run as a whole number.")
                sc = typed("scrap", int(logged or 0), 10_000_000, "Enter scrap as a whole number (0 if none).")
                rolls = typed("rolls", None, 1000, "Enter the rolls used as a whole number (or leave it blank).")
            else:
                q, sc, rolls = int(sh.mo_count or 0), int(logged or 0), None
            if stagework.is_stage(sh.machine):
                stagework.add_made(sh.machine, mo_run.pk, q - sh.mo_count)   # its stage's progress (the jobs go below)
            else:
                mo_run.produced = max(0, mo_run.produced + q - sh.mo_count)
            mo_run.scrap = max(0, mo_run.scrap + sc - logged)
            mo_run.rolls_used = (mo_run.rolls_used or 0) + (rolls or 0)
            MoRun.objects.create(shift=sh, line=sh.line, mo=mo_run.number, item=mo_run.part, qty=q, scrap=sc, rolls=rolls,
                                 start_time=sh.mo_start or sh.start, end_time=ctx.now)
            event("mo_end", {"mo": mo_run.number, "qty": q, "scrap": sc, "rolls": rolls, "closed": True, "by": ctx.by})
            notes.append(f"its run on {sh.line} ended at {q:,} made, {sc:,} scrap")
            sh.mo, sh.mo_count, sh.mo_start, sh.override = None, 0, None, None
            fields |= {"mo", "mo_count", "mo_start", "override"}
            if co and co.get("step") == 1:   # End order was open for it
                sh.co = None
                fields.add("co")
        if sh.co and (co.get("oldMo") in ids or co.get("newMo") in ids):
            if co.get("newMo") in ids:   # changing over to it: back to picking the next MO
                co.update({"newMo": None, "step": 2, "steps": None, "settings": [], "done": []})
                for k in ("wi", "inkjet", "cacheT"):
                    co.pop(k, None)
                notes.append(f"the changeover on {sh.line} went back to picking the next MO")
            if co.get("oldMo") in ids:
                co["oldMo"] = None if co.get("step") == 1 else co.get("oldMo")
            sh.co = co
            fields.add("co")
        sh.save(update_fields=sorted(fields))
    for m in fam:
        m.status, m.line, m.seq = "CLOSE", None, 0
        m.save(update_fields=["status", "line", "seq", "produced", "scrap", "rolls_used"])
    n = jobs.count()
    jobs.delete()
    audit(ctx, f"MO {top.floor_number} ({top.part}) closed: {why}" + (f"; {'; '.join(notes)}" if notes else "")
          + (f"; {n} job{'s' if n != 1 else ''} taken off the schedule" if n else ""))
    refresh_schedule("closing an MO")
    return {"msg": f"MO {top.floor_number} closed", "id": top.pk}


@cmd("moReopen", "orders.close")
def mo_reopen(p, ctx):
    """Undo a close: the order and its stage MOs are open again, unscheduled (place it on the Scheduler board)."""
    mo = MO.objects.filter(pk=to_number(p.get("id")) or 0).first() if p.get("id") else None
    need(mo, "That order no longer exists. Reload the page.")
    fam = _order_family(mo)
    need(any(m.status != "OPEN" for m in fam), f"MO {fam[0].floor_number} is already open.")
    MO.objects.filter(pk__in=[m.pk for m in fam]).update(status="OPEN", line=None, seq=0)
    audit(ctx, f"MO {fam[0].floor_number} ({fam[0].part}) reopened" + (f": {p['why']}" if str(p.get("why") or "").strip() else ""))
    refresh_schedule("reopening an MO")
    return {"msg": f"MO {fam[0].floor_number} reopened. Place it on the Scheduler board.", "id": fam[0].pk}


def run_scrap(sh, mo):
    """Scrap already logged for this MO in this run (QC checks' scrap counts and supervisors' disapprovals)."""
    from django.db.models import Sum
    since = sh.mo_start or sh.start
    a = QCCheck.objects.filter(shift=sh, mo=mo.number, t__gte=since).aggregate(s=Sum("scrap"), d=Sum("scrapped"))
    return int(a["s"] or 0) + int(a["d"] or 0)


def load_changeover_steps(sh, co):
    """Steps and settings for the new part: its approved changeover work instruction (Quality › Work instructions),
    else the standard checklist (Admin › Checklists). Kept in the suite: no outside database."""
    from instructions.cmds import also_read, changeover_checklist, changeover_for, note_cards
    old = MO.objects.filter(pk=co.get("oldMo")).first() if co.get("oldMo") else None
    new = MO.objects.filter(pk=co.get("newMo")).first() if co.get("newMo") else None
    co["inkjet"] = inkjet_change(old, new)
    co.pop("cacheT", None)
    co.pop("wi", None)
    x, r = changeover_for(sh.machine, new.part if new else "", co["inkjet"])
    if r:
        steps, sets, wi = changeover_checklist(x, r, new.part if new else "", old.part if old else "")
        co.update({"steps": steps, "settings": sets, "src": "wi", "wi": wi, "err": ""})
    elif co["inkjet"]:   # same base part: only the inkjet branding changes
        co.update({"steps": [{"text": t} for t in machine_list("inkjetSteps", sh.line)], "settings": [], "src": "inkjet", "err": ""})
    else:
        co.update({"steps": [{"text": t} for t in machine_list("coSteps", sh.line)], "settings": [], "src": "admin", "err": ""})
    # special note cards for this filter (e.g. its 2 mm side bands) come first, each ticked like a step
    part = new.part if new else ""
    inline = {s["card"] for s in (r.steps if r else []) if s.get("card")}
    notes = note_cards(sh.machine, part, old.part if old else "", inline)
    for st in co["steps"]:   # a step's questions are counted from the top of the list: the cards go first
        if st.get("gate"):
            st["gate"] = [[q + len(notes), a] for q, a in st["gate"]]
    co["steps"] = notes + co["steps"]
    co["answers"] = {}
    co["alsoRead"] = also_read(sh.machine, part, x if r else None)


@cmd("coPick")
def co_pick(p, ctx):
    sh = shift_of(p, ctx)
    co = sh.co
    need(co and co.get("step", 0) >= 2, "End the current MO first.")
    m = pick_order(sh.machine, p.get("mo") or "")
    need(m, "That MO is not open. Check the number or pick one from the list.")
    need(not queued_elsewhere(m, sh.machine), f"MO {m.number} is scheduled on {m.line.name if m.line else ''}. Ask your shift lead to move it first.")
    need(not running_elsewhere(m, sh.machine), f"MO {m.number} is already running on another machine.")
    co.update({"newMo": m.id, "step": 3, "done": []})
    load_changeover_steps(sh, co)
    sh.co = co
    sh.save(update_fields=["co"])


def nothing_scheduled(machine, exclude=None):
    """Nothing lined up for the machine: then anyone running it may run by filter number (a supervisor otherwise)."""
    return not list(stagework.queue(machine, exclude=exclude))


def may_run_without_mo(machine, ctx, exclude=None):
    need(perms.can(ctx.user, "runs.nomo") or nothing_scheduled(machine, exclude),
         f"There are MOs lined up on {machine.name}: pick one. A supervisor can run it by filter number instead (Supervisor button).")


def make_floor_mo(machine, part, qty, ctx):
    """A run by filter number: an MO of its own (source "floor", numbered NOMO-<line>-<date>-<time>) so counts, QC and
    reports work as usual. A supervisor assigns the real MO to it later (Supervisor › MO runs, or Pick MO)."""
    from plant.util import local
    stamp = local(ctx.now).strftime("%y%m%d-%H%M")
    base = re.sub(r"[^A-Za-z0-9]+", "", machine.name).upper()[:16] or "LINE"
    number, i = f"NOMO-{base}-{stamp}", 1
    while MO.objects.filter(number=number).exists():
        i += 1
        number = f"NOMO-{base}-{stamp}-{i}"
    item = (Catalog().matches(part) or [None])[0]
    return MO.objects.create(number=number, part=part, qty=int(qty) if qty else 0, status="OPEN", source="floor", line=machine,
                             ops=default_ops(item), process=((machine.code if machine else "") or "")[:12])


@cmd("coPickPart")
def co_pick_part(p, ctx):
    """No MO to run: the filter number the line runs by (and how many, if known). Anyone may when nothing is lined up
    for the line; a supervisor otherwise. It runs as an MO of its own (make_floor_mo), shows in the Scheduler on this
    line and is closed like any MO."""
    sh = shift_of(p, ctx)
    no_floor_mo(sh.machine)
    co = sh.co
    need(co and co.get("step", 0) >= 2, "End the current MO first.")
    may_run_without_mo(sh.machine, ctx, exclude=co.get("oldMo"))
    part = _filter_number(p)
    qty = str(p.get("qty") or "").strip()
    need(not qty or (qty.isdigit() and 0 < int(qty) <= 10_000_000), "Enter how many as a whole number, or leave it blank.")
    why = re.sub(r"\s+", " ", str(p.get("why") or "")).strip()[:200]
    if not why and nothing_scheduled(sh.machine, exclude=co.get("oldMo")):
        why = "Nothing on the schedule"
    need(why, "Say why there's no MO (e.g. S2K down, order not entered yet).")
    m = make_floor_mo(sh.machine, part, qty, ctx)
    number = m.number
    co.update({"newMo": m.id, "step": 3, "done": [], "noMo": {"by": ctx.by, "why": why}, "madeMo": True})
    load_changeover_steps(sh, co)
    sh.co = co
    sh.save(update_fields=["co"])
    audit(ctx, f"No MO on {sh.line}: {ctx.by} set it to run {part}" + (f" × {qty}" if qty else "") + f" as {number} ({why})")
    notify(f"{sh.line} is running {part} without an MO ({number}), set by {ctx.by}: {why}", "planner")
    return {"msg": f"Running {part} as {number}."}


@cmd("floorAssign", "runs.nomo")
def floor_assign(p, ctx):
    """A supervisor assigns the real MO to a run by filter number (NOMO-…), while it runs or after: what it made
    (count, scrap, rolls), its MO runs, QC checks, downtime, roll tags and changeovers move to the MO, a shift still
    running it runs the MO from now on, and the NOMO order is closed."""
    from scheduler.models import Job
    f = MO.objects.select_for_update().filter(pk=to_number(p.get("id")) or 0, source="floor").first()
    need(f, "That run without an MO isn't on file any more. Reload the page.")
    need(f.status == "OPEN" or f.produced or MoRun.objects.filter(mo=f.number).exists(), f"{f.number} was already assigned or removed.")
    m = open_mo(p.get("mo") or "") or MO.objects.filter(number=str(p.get("mo") or "").strip()).first()
    need(m, f"MO {p.get('mo') or ''} isn't on file. Check the number (import it or pull it from S2K first).")
    need(m.pk != f.pk and m.source != "floor", "Pick the real MO (not another run without an MO).")
    m = MO.objects.select_for_update().get(pk=m.pk)
    why = str(p.get("why") or "").strip()[:200]
    need(part_key(m.part) == part_key(f.part) or why, f"MO {m.number} is for {m.part}, but {f.part} was run. Say why it's still this MO.")
    need(not ShiftRun.objects.filter(active=True, mo=m, machine__stage="s1").exclude(mo=f).exists(),
         f"MO {m.number} is running on another line right now. Assign it once that run ends.")
    n = f.produced
    m.produced, m.scrap = m.produced + f.produced, m.scrap + f.scrap
    m.rolls_used = (m.rolls_used or 0) + (f.rolls_used or 0)
    m.save(update_fields=["produced", "scrap", "rolls_used"])
    for model, fields in ((MoRun, ("mo",)), (QCCheck, ("mo",)), (Downtime, ("mo",)), (RollTag, ("mo",))):
        for fld in fields:
            model.objects.filter(**{fld: f.number}).update(**{fld: m.number})
    from .models import AutoQC
    AutoQC.objects.filter(mo=f.number).update(mo=m.number)
    MoRun.objects.filter(mo=m.number, item=f.part).update(item=m.part)
    ChangeoverPiece.objects.filter(new_mo=f.number).update(new_mo=m.number)
    ChangeoverPiece.objects.filter(old_mo=f.number).update(old_mo=m.number)
    lines = []
    for sh in ShiftRun.objects.select_for_update().filter(active=True, mo=f):   # still running it: it's the MO from now on
        sh.mo = m
        sh.rx = None
        sh.save(update_fields=["mo", "rx"])
        claim(m, sh.machine, ctx.by, ctx.now)
        lines.append(sh.line)
    for sh in ShiftRun.objects.filter(active=True).exclude(co=None):   # a changeover heading to it
        co = sh.co or {}
        if co.get("newMo") == f.pk:
            sh.co = {**co, "newMo": m.pk}
            sh.save(update_fields=["co"])
    MO.objects.filter(pk=f.pk).update(status="CLOSE", line=None, seq=0, produced=0, scrap=0, rolls_used=0)
    Job.objects.filter(mo=f).delete()
    audit(ctx, f"{f.number} ({f.part}) assigned to MO {m.number} ({m.part}): {n:,} made moved to it"
               + (f"; still running on {', '.join(lines)}" if lines else "") + (f". {why}" if why else ""))
    refresh_schedule("an MO assigned to a run without one")
    return {"msg": f"{f.number} is MO {m.number} now: {n:,} made moved to it" + (f", and {', '.join(lines)} runs it from here" if lines else "") + "."}


@cmd("coBack")
def co_back(p, ctx):
    """Set up › Back: pick the next MO again (a filter number typed wrong, the wrong MO scanned). A run-by-filter-number
    MO made for this changeover that never ran is removed."""
    sh = shift_of(p, ctx)
    co = sh.co
    need(co and co.get("step") == 3, "No changeover in progress.")
    made = MO.objects.filter(pk=co.get("newMo"), source="floor", produced=0).first() if co.get("madeMo") else None
    if made and not ShiftRun.objects.filter(mo=made).exists() and not QCCheck.objects.filter(mo=made.number).exists():
        audit(ctx, f"Removed {made.number} ({made.part}): went back from the changeover before it ran")
        made.delete()
    for k in ("newMo", "noMo", "madeMo", "inkjet", "override"):
        co.pop(k, None)
    co.update({"step": 2, "done": [], "steps": None, "settings": []})
    sh.co = co
    sh.save(update_fields=["co"])


def known_part(part):
    """True when the suite knows this filter: the cost sheet, Parts & specs, or the asset database has it."""
    if (Catalog().matches(part) or [None])[0] or PartSpec.objects.filter(key=part_key(part)).exists():
        return True
    if specs_from_library() or integrations.query_ready("part_spec", "part_drawing"):
        try:
            pull_drawing(part_key(part))
        except Exception as e:  # noqa: BLE001
            log.warning("asset lookup for %s failed: %s", part, e)
        return PartSpec.objects.filter(key=part_key(part)).exists()
    return False


def _filter_number(p):
    part = re.sub(r"\s+", "", str(p.get("part") or "")).upper()[:40]
    need(part, "Enter the filter number to run.")
    need(re.fullmatch(r"[A-Z0-9][A-Z0-9._/-]*", part), "A filter number is letters and numbers (and - . / _), e.g. MG4062HP.")
    need(known_part(part), f"{part} isn't in the cost sheet, Parts & specs or the asset database. Check the number, "
                           "or add the part in Quality › Parts & specs first.")
    return part


@cmd("coPickMo", "runs.nomo")
def co_pick_mo(p, ctx):
    """Supervisor override: change over to an MO that isn't lined up for this line (the planner called for an emergency
    switch). An MO the suite has is moved to this line; one it doesn't have yet is added with its filter number. Once
    it runs, the Scheduler shows it on this line from then on."""
    sh = shift_of(p, ctx)
    co = sh.co
    need(co and co.get("step", 0) >= 2, "End the current order first.")
    number = re.sub(r"\s+", "", str(p.get("mo") or "")).upper()[:40]
    need(number and re.fullmatch(r"[A-Z0-9][A-Z0-9._/-]*", number), "Type the MO number.")
    why = re.sub(r"\s+", " ", str(p.get("why") or "")).strip()[:200]
    need(why, "Say why (e.g. emergency switch called by the planner).")
    m = pick_order(sh.machine, number)
    made = False
    if not m:
        no_floor_mo(sh.machine)   # a later-stage machine only runs orders that need its stage
    if m:
        need(not running_elsewhere(m, sh.machine), f"MO {m.number} is running on another machine right now.")
        was = m.line.name if m.line_id and m.line_id != sh.machine_id else ""
    else:
        need(not MO.objects.filter(number=number).exists(), f"MO {number} is closed. Pick an open MO.")
        part = _filter_number(p)
        qty = str(p.get("qty") or "").strip()
        need(qty.isdigit() and 0 < int(qty) <= 10_000_000, "Enter the MO's quantity as a whole number.")
        item = (Catalog().matches(part) or [None])[0]
        m = MO.objects.create(number=number, part=part, qty=int(qty), status="OPEN", source="floor", line=sh.machine,
                              ops=default_ops(item), process=((sh.machine.code if sh.machine else "") or "")[:12])
        made, was = True, ""
    co.update({"newMo": m.id, "step": 3, "done": [], "override": {"by": ctx.by, "why": why, "from": was}, "madeMo": made})
    load_changeover_steps(sh, co)
    sh.co = co
    sh.save(update_fields=["co"])
    audit(ctx, f"Supervisor override on {sh.line}: {ctx.by} changed over to MO {m.number} ({m.part})"
               + (f", moved from {was}" if was else "") + (", added (not in the suite yet)" if made else "") + f": {why}")
    notify(f"{sh.line} is changing over to MO {m.number} ({m.part}), not on its schedule: {ctx.by}, {why}. "
           "The Scheduler moves it to this line once it runs.", "planner")
    return {"msg": f"Changing over to MO {m.number} · {m.part}"}


@cmd("moAttach")
def mo_attach(p, ctx):
    """Running without an MO (or by filter number): pick the MO it's for. The filters already made for it move to it."""
    sh = shift_of(p, ctx)
    need(sh.state != "changeover" and not sh.co, "Finish the changeover first.")
    need(not sh.mo or sh.mo.source == "floor", f"{sh.line} is already running MO {sh.mo.number if sh.mo else ''}.")
    m = pick_order(sh.machine, p.get("mo") or "")
    need(m, "That MO is not open. Check the number or pick one from the list.")
    need(m.pk != sh.mo_id, f"{sh.line} is already running MO {m.number}.")
    need(not running_elsewhere(m, sh.machine), f"MO {m.number} is already running on another machine.")
    lead = bool(ctx.user) and perms.can(ctx.user, "runs.nomo")
    need(not queued_elsewhere(m, sh.machine) or lead,
         f"MO {m.number} is scheduled on {m.line.name if m.line else ''}. A supervisor can move it here (Supervisor button).")
    q = to_number(p.get("qty") or 0)
    need(q is not None and q == int(q) and 0 <= q <= 10_000_000, "How many of the filters made so far are this MO? (a whole number)")
    q = int(q)
    old = sh.mo
    if old:   # the run by filter number becomes this MO: its count, scrap and QC checks move to it
        MO.objects.filter(pk=old.pk).update(produced=Greatest(F("produced") - q, 0), status="CLOSE", line=None, seq=0)
        MO.objects.filter(pk=m.pk).update(scrap=F("scrap") + old.scrap)
        MO.objects.filter(pk=old.pk).update(scrap=0)
        QCCheck.objects.filter(shift=sh, mo=old.number).update(mo=m.number)
    stagework.add_made(sh.machine, m.pk, q)
    sh.mo, sh.mo_count = m, q
    sh.mo_start = sh.mo_start if old else (sh.mo_start or sh.start)
    sh.save(update_fields=["mo", "mo_count", "mo_start"])
    if stagework.is_stage(sh.machine):
        claim(m, sh.machine, ctx.by, ctx.now)
    else:
        from scheduler.engine import place_on_line
        place_on_line(m, sh.machine, ctx.now)
    audit(ctx, f"{sh.line} now running MO {m.number} ({m.part})" + (f" in place of {old.number}" if old else "") + f", {q:,} already made")
    refresh_schedule("an MO picked at the kiosk")
    return {"msg": f"Running MO {m.number} · {m.part}" + (f" · {q:,} already made counted to it" if q else "")}


@cmd("coReload")
def co_reload(p, ctx):
    sh = shift_of(p, ctx)
    need(sh.co and sh.co.get("step") == 3, "No changeover in progress.")
    co = sh.co
    load_changeover_steps(sh, co)
    co["done"] = []
    sh.co = co
    sh.save(update_fields=["co"])


@cmd("coStep")
def co_step(p, ctx):
    sh = shift_of(p, ctx)
    co = sh.co
    need(co and co.get("step") == 3, "No changeover in progress.")
    i = int(p.get("i", -1))
    done = set(co.get("done") or [])
    by = dict(co.get("doneBy") or {})
    if p.get("checked"):
        done.add(i)
        by[str(i)] = {"by": sh.user_name, "t": ms(ctx.now)}
    else:
        done.discard(i)
        by.pop(str(i), None)
    co["done"], co["doneBy"] = sorted(done), by
    sh.co = co
    sh.save(update_fields=["co"])


@cmd("coAnswer")
def co_answer(p, ctx):
    """A yes / no question in the changeover's steps answered: the steps for that answer show (and the question
    counts as done). The answer can be changed: the steps for the other answer go away, ticks kept."""
    from instructions.formula import answered
    sh = shift_of(p, ctx)
    co = sh.co
    need(co and co.get("step") == 3, "No changeover in progress.")
    i = int(p.get("i", -1)) if str(p.get("i", "")).lstrip("-").isdigit() else -1
    steps = co_steps(co, sh.line)
    need(0 <= i < len(steps) and steps[i].get("ask"), "That isn't a question.")
    need(i in co_shown(co, sh.line), "Answer the question before it first.")
    a = str(p.get("a") or "")
    need(a in ("yes", "no"), "Answer yes or no.")
    answers = dict(co.get("answers") or {})
    answers[str(i)] = a
    for q in [k for k in answers if k.isdigit() and int(k) > i]:   # a later question may not show for the new answer
        if int(q) not in answered(steps, answers):
            answers.pop(q)
    done, by = set(co.get("done") or []), dict(co.get("doneBy") or {})
    done.add(i)
    by[str(i)] = {"by": sh.user_name, "t": ms(ctx.now), "a": a}
    co["answers"], co["done"], co["doneBy"] = answers, sorted(done), by
    sh.co = co
    sh.save(update_fields=["co"])


@cmd("coFinish")
def co_finish(p, ctx):
    sh = shift_of(p, ctx)
    co = sh.co
    need(co and co.get("step") == 3, "Pick the next MO first.")
    n, d = co_counts(co, sh.line)
    need(d >= n, f"Finish all {n} steps first ({d} done).")
    m = MO.objects.select_for_update().filter(pk=co["newMo"]).first()
    m = m if m and (stagework.can_run(sh.machine, m) if stagework.is_stage(sh.machine) else m.status == "OPEN") else None
    need(m, "That MO was closed or removed while you were setting up. Pick the next MO again.")
    need(not running_elsewhere(m, sh.machine), f"MO {m.number} started running on another machine. Pick a different MO.")
    claim(m, sh.machine, ctx.by, ctx.now)
    co_piece(sh, ctx.now, "finished")
    from instructions.cmds import ack_from_changeover
    ack_from_changeover(co, ctx.user, sh.line, ctx.now)   # finishing it from a work instruction counts as reading it
    pending = int(co.get("pending") or 0)   # made after the machine ran, before an MO was picked: this MO's
    if pending:
        stagework.add_made(sh.machine, m.pk, pending)
    made = int(co.get("made") or 0) + pending   # filters made during an inkjet-only changeover are already this MO's
    # the new MO's time starts when the machine changed to its recipe, if it reported that before Finish
    began = from_ms(co["recipeAt"]) if co.get("recipeAt") else ctx.now
    sh.mo, sh.mo_start, sh.mo_count, sh.state, sh.co, sh.rx = m, began, made, "running", None, None
    sh.qc_after_co, sh.qc_due_at = True, None   # a QC check is due as soon as the machine runs on the new MO
    sh.save()
    event("mo_start", {"line": sh.line, "mo": m.number, "item": m.part, "steps_from": co.get("src", "admin")})
    from scheduler.engine import place_on_line
    if not stagework.is_stage(sh.machine) and place_on_line(m, sh.machine, ctx.now):   # not on this line on the board (an emergency switch): it is now
        refresh_schedule("an MO started on another line than planned")
    return {"msg": f"Running MO {m.number} · {m.part}"}


@cmd("coForceEnd", "floor.override")
def co_force_end(p, ctx):
    """A supervisor ends a changeover nobody finished (left open, the operator gone): its time so far is kept as
    changeover (with who force-ended it and why), unchecked steps are skipped, and the line goes on. With an MO picked
    for it and "run" set, the line runs that MO; otherwise it's left without an MO (Pick MO at the kiosk)."""
    sh = shift_of(p, ctx)
    need(sh.co, f"There's no changeover open on {sh.line}.")
    why = re.sub(r"\s+", " ", str(p.get("why") or "")).strip()[:200]
    need(why, "Say why it's being ended (e.g. operator left without finishing it).")
    co = sh.co
    note = f"Force-ended by {ctx.by}: {why}"
    if co.get("step", 1) < 2 or (sh.state != "changeover" and not co.get("ranAt")):   # only opened: the order wasn't ended, nothing to keep
        sh.co = None
        sh.save(update_fields=["co"])
        audit(ctx, f"{sh.line}: changeover closed before it started (order not ended). {why}")
        return {"msg": f"Closed the changeover on {sh.line}; the order it was on keeps running."}
    n, d = co_counts(co, sh.line)
    skipped = n - d
    new = MO.objects.filter(pk=co.get("newMo")).first() if co.get("newMo") else None
    new = new if new and (stagework.can_run(sh.machine, new) if stagework.is_stage(sh.machine) else new.status == "OPEN") else None
    run = bool(p.get("run", True)) and new and not running_elsewhere(new, sh.machine)
    co_piece(sh, ctx.now, "force-ended", note=note)
    made = int((sh.co or {}).get("made") or 0)
    if run:
        claim(new, sh.machine, ctx.by, ctx.now)
        sh.mo, sh.mo_start, sh.mo_count = new, ctx.now, made
        sh.qc_after_co, sh.qc_due_at = True, None
    else:
        sh.mo, sh.mo_start, sh.mo_count = None, ctx.now, 0
    sh.state = "stopped" if sh.stop_start else "running"
    sh.co = None
    sh.save()
    what = f"running MO {new.number} ({new.part})" if run else "with no MO (Pick MO at the kiosk)"
    audit(ctx, f"{sh.line}: changeover force-ended by {ctx.by}, {what}" + (f", {skipped} step{'s' if skipped != 1 else ''} not checked" if skipped else "")
               + f". {why}")
    notify(f"{ctx.by} force-ended the changeover on {sh.line}: {why}. The line is {what}.", "schedule", lines=[sh.line])
    if run:
        event("mo_start", {"line": sh.line, "mo": new.number, "item": new.part, "steps_from": "force-ended"})
        from scheduler.engine import place_on_line
        if place_on_line(new, sh.machine, ctx.now):
            refresh_schedule("an MO started on another line than planned")
    return {"msg": f"Changeover on {sh.line} ended. The line is {what}."}


def _qc_values(sh, p):
    """The stage's QC items (Quality › QC checks), the values submitted for them, and the part's spec."""
    from . import qc
    item = sh.mo.part if sh.mo else (MO.objects.get(pk=sh.co["newMo"]).part if sh.co and sh.co.get("newMo") else "")
    need(item, "No MO is running on this line, so there's no part to check against. Start an MO in Change over "
               "(or a supervisor runs it by filter number) first.")
    refresh_part(item, force=True)   # judged against the drawing as it is now
    P = {**spec_for(item), "item": item}   # item: the filter in the 3D library, for its values
    items = qc.items_for(sh.machine.stage if sh.machine else "s1")
    try:
        vals = qc.parse(items, p)
    except ValueError as e:
        raise Need(str(e))
    ok, fails = qc.judge(items, vals, P)
    cols = {k: vals.get(k) for k in ("len", "wid", "ph", "sbl", "sbr")}
    cols.update(glue=vals.get("glue", ""), cut=vals.get("cut", ""), scrap=int(vals.get("scrap") or 0))
    return P, vals, ok, fails, cols


@cmd("qcSave")
def qc_save(p, ctx):
    from . import qc
    sh = shift_of(p, ctx)
    P, vals, ok, fails, cols = _qc_values(sh, p)
    due = qc.due_at(sh, settings_obj().settings, ctx.now)
    late = qc.late_by(sh, settings_obj().settings, rules(), ctx.now)
    reason = str(p.get("lateReason") or "").strip()
    need(not late or reason, f"This check is {late} min late. Say why it wasn't done on time.")
    q = QCCheck.objects.create(shift=sh, t=ctx.now, line=sh.line, mo=sh.mo.number if sh.mo else "", item=P["key"], by=ctx.by, passed=ok,
                               values=vals, fails=fails, due_at=due, late_reason=reason[:500] if late else "", review="" if ok else "pending", **cols)
    if sh.mo and cols["scrap"]:
        MO.objects.filter(pk=sh.mo_id).update(scrap=F("scrap") + cols["scrap"])
    rechecked = [r for r in qc.recheck_for(sh.line) if r.recheck_due <= ctx.now]
    if rechecked:   # this is the re-check after a disapproved check: it proves (or not) the issue was corrected
        QCCheck.objects.filter(pk__in=[r.pk for r in rechecked]).update(recheck=q)
        audit(ctx, f"QC re-check on {sh.line} after the failed check at {fmt_t(rechecked[0].t)}: {'passed' if ok else 'failed again'}")
        if not ok:
            notify(f"QC re-check on {sh.line} failed again: the issue from {fmt_t(rechecked[0].t)} isn't corrected", "qc", lines=[sh.line], go="qc-log")
    sh.qc_last, sh.qc_after_co, sh.qc_due_at = ctx.now, False, None
    sh.save(update_fields=["qc_last", "qc_after_co", "qc_due_at"])
    event("qc", {"line": sh.line, "item": P["key"], "pass": ok, **vals})
    from quality import spc   # drifting toward a limit: tell the line before it makes scrap
    keys = {k for k, _, _ in spc.measures()}
    spc.check_new(sh.line, P["key"], [k for k, v in vals.items() if k in keys and isinstance(v, (int, float))], ctx.now)
    return {"msg": ("QC re-check passed: the issue is corrected" if rechecked else "QC passed and saved") if ok
            else "QC out of spec — a supervisor needs to approve or disapprove it",
            "data": {"pass": ok, "id": q.id, "recheck": bool(rechecked)}}


@cmd("qcEdit", "qc.edit")
def qc_edit(p, ctx):
    """A supervisor corrects a finished QC check (Supervisor override)."""
    q = QCCheck.objects.filter(pk=p.get("id")).select_related("shift", "shift__machine", "shift__mo").first()
    need(q and q.shift, "That QC check is no longer on file.")
    from . import qc
    items = qc.items_for(q.shift.machine.stage if q.shift.machine else "s1")
    try:
        vals = qc.parse(items, p)
    except ValueError as e:
        raise Need(str(e))
    need(q.item, "This check has no part, so it can't be judged. Correct its part in Supervisor › History › Edit.")
    refresh_part(q.item, force=True)
    P = {**spec_for(q.item), "item": q.item}
    ok, fails = qc.judge(items, vals, P)
    old_scrap = q.scrap
    for k in ("len", "wid", "ph", "sbl", "sbr"):
        setattr(q, k, vals.get(k))
    q.glue, q.cut, q.scrap = vals.get("glue", ""), vals.get("cut", ""), int(vals.get("scrap") or 0)
    q.values, q.fails, q.passed = vals, fails, ok
    if ok and q.review == "pending":
        q.review = ""
    elif not ok and not q.review:
        q.review = "pending"
    q.edited_by, q.edited_at = ctx.by, ctx.now
    q.save()
    if q.mo and q.scrap != old_scrap:
        MO.objects.filter(number=q.mo).update(scrap=F("scrap") + (q.scrap - old_scrap))
    audit(ctx, f"QC check {q.line} {fmt_t(q.t)} changed ({'pass' if ok else 'out of spec'})")
    return {"msg": "QC check changed"}


@cmd("qcReview", "qc.approve")
def qc_review(p, ctx):
    """A supervisor approves an out-of-spec QC check, or disapproves it and takes scrapped filters off the count."""
    q = QCCheck.objects.select_for_update().filter(pk=p.get("id")).first()
    need(q, "That QC check is no longer on file.")
    need(not q.passed, "That check passed; there's nothing to approve.")
    d = p.get("decision")
    need(d in ("approved", "disapproved"), "Approve or disapprove.")
    n = 0
    if d == "disapproved":
        n = to_number(p.get("scrap"))
        need(n is not None and n >= 0 and n == int(n) and n <= 1_000_000, "How many filters to scrap? (a whole number, 0 for none)")
        n = int(n) - q.scrapped   # a second decision only scraps the difference
    elif q.scrapped:
        n = -q.scrapped           # disapproved before, approved now: the filters it scrapped go back on the count
    sh = q.shift
    if n:
        if sh:   # the shift's count is good filters
            sh.count = max(0, sh.count - n)
            sh.save(update_fields=["count"])
        # the MO keeps every filter made (gross); scrapping them takes them off its net
        MO.objects.filter(number=q.mo).update(scrap=F("scrap") + n)
    q.review, q.reviewed_by, q.reviewed_at = d, ctx.by, ctx.now
    q.scrapped = q.scrapped + n
    fields = ["review", "reviewed_by", "reviewed_at", "scrapped"]
    recheck = d == "disapproved" and not q.recheck_due
    if recheck:   # once the scrap is counted, a re-check is due on the line straight away, to prove the issue is corrected
        q.recheck_due = ctx.now
        fields.append("recheck_due")
    elif d == "approved" and q.recheck_due and not q.recheck_id:   # changed to approved: no re-check needed
        q.recheck_due = None
        fields.append("recheck_due")
    if p.get("issue") is not None:   # Process Out: what the quality issue was
        q.issue, q.issue_note = p["issue"], p.get("issueNote") or ""
        fields += ["issue", "issue_note"]
    q.save(update_fields=fields)
    audit(ctx, f"QC check {q.line} {fmt_t(q.t)} {d}" + (f", {q.scrapped} scrapped from the count" if q.scrapped else "")
          + (f" (processed out: {q.issue}" + (f" — {q.issue_note}" if q.issue_note else "") + ")" if q.issue else ""))
    notify(f"QC check at {fmt_t(q.t)} {d} by {ctx.by}" + (f": {q.scrapped} filters scrapped from the count" if q.scrapped else "")
           + (". Do a QC re-check now to prove the issue is corrected." if recheck else ""), "qc", lines=[q.line], go="qc-log")
    return {"msg": "Approved" if d == "approved" else f"Disapproved · {q.scrapped} scrapped from the count"
                   + (" · a QC re-check is due on the line now" if recheck else "")}


@cmd("qcProcessOut", "qc.approve")
def qc_process_out(p, ctx):
    """Process Out a failed QC check (Supervisor, Quality): how many filters failed, taken off the count like a
    disapproval, and what the quality issue was. Again later: the count is set to the new number."""
    q = QCCheck.objects.filter(pk=p.get("id")).first()
    need(q, "That QC check is no longer on file.")
    need(not q.passed, "That check passed; there's nothing to process out.")
    n = to_number(p.get("qty"))
    need(n is not None and n == int(n) and 1 <= n <= 1_000_000, "How many filters failed the QC? (a whole number, at least 1)")
    issues = config().get("qualityIssues") or []
    issue = re.sub(r"\s+", " ", str(p.get("issue") or "")).strip()[:80]
    need(issue, "Pick what the quality issue was.")
    need(issue in issues, "Pick the quality issue from the list.")
    note = str(p.get("note") or "").strip()[:500]
    need(note or issue != "Other", "Describe the issue (you picked Other).")
    r = qc_review({"id": q.pk, "decision": "disapproved", "scrap": int(n), "issue": issue, "issueNote": note}, ctx)
    return {"msg": f"Processed out {int(n)} filter{'s' if n != 1 else ''} ({issue}); taken off the count."
                   + (" A QC re-check is due on the line now." if "re-check" in r["msg"] else "")}


@cmd("rollAdd")
def roll_add(p, ctx):
    sh = shift_of(p, ctx)
    rid = str(p.get("roll") or "").strip()
    need(rid, "Scan or type the roll ID.")
    feet = None
    if str(p.get("feet") or "").strip():
        feet = to_number(p.get("feet"))
        need(feet is not None and 0 <= feet <= 1_000_000, "Footage must be a number of feet.")
        feet = int(feet)
    need(len(rid) <= 80, "That roll ID is too long (80 characters at most).")
    r = RollTag.objects.create(shift=sh, t=ctx.now, line=sh.line, roll=rid, material=str(p.get("material") or "").strip()[:120],
                               lot=str(p.get("lot") or "").strip()[:80], feet=feet, mo=sh.mo.number if sh.mo else "", count_at=sh.count, by=ctx.by)
    if p.get("photo"):   # the picture of the tag the fields were read from (Roll tags › Take a picture)
        from .models import RollTagPhoto
        RollTagPhoto.objects.filter(pk=p.get("photo"), roll__isnull=True, kind="", line=sh.line, t__gte=ctx.now - timedelta(hours=12)).update(roll=r)
    event("roll", {"line": sh.line, "roll": rid, "lot": r.lot, "material": r.material, "mo": r.mo})
    return {"msg": f"Roll {rid} added"}


@cmd("rollOff")
def roll_off(p, ctx):
    """The roll on the line was taken off (used up, or put away part-used) without another one going on yet."""
    sh = shift_of(p, ctx)
    from . import trace
    r = trace.current_roll(sh.line)
    need(r, "There's no roll on this line to take off.")
    r.off_t, r.off_by = ctx.now, ctx.by
    r.save(update_fields=["off_t", "off_by"])
    event("roll_off", {"line": sh.line, "roll": r.roll})
    return {"msg": f"Roll {r.roll} taken off"}


def machine_choices(names):
    """A machine picker's choices: each line or piece of equipment, then the machines on it (Maintenance › Assets,
    kind Machine / equipment) as "Barbara › P7 Pleater". [{v, label, machine, sub}]; v is "Barbara" or "Barbara|<asset id>"."""
    from maintenance.models import Asset
    on = {}
    for a in Asset.objects.filter(active=True, kind="machine").select_related("parent"):
        on.setdefault(a.machine, []).append(a)
    out = []
    for m in names:
        out.append({"v": m, "label": m, "machine": m, "sub": False})
        out += [{"v": f"{m}|{a.pk}", "label": f"{m} › {a.path()}", "machine": m, "sub": True}
                for a in sorted(on.get(m, []), key=lambda a: a.path().lower())]
    return out


def split_machine(v):
    """A machine picker's value → (machine, the machine on it from Assets or None): "Barbara|12" is P7 Pleater on Barbara."""
    v = str(v or "").strip()
    if "|" in v:
        m, aid = v.rsplit("|", 1)
        from maintenance.models import Asset
        a = Asset.objects.filter(pk=int(aid) if aid.strip().isdigit() else 0, machine=m.strip()).first()
        return m.strip(), a
    return v, None


@cmd("ticketAdd")
def ticket_add(p, ctx):
    m = line_of(ctx.line)
    sh = active_run(m) if m else None
    machine, sub = split_machine(p.get("machine"))   # a machine on the line (Barbara › P7 Pleater): the request names it
    need(machine, "Pick the machine.")
    need(len(machine) <= 60, "Pick the machine from the list.")
    t = Ticket.objects.create(shift=sh, t=ctx.now, line=(ctx.line or "")[:60], by=ctx.by, machine=machine, asset=sub, type=str(p.get("type") or "")[:80],
                              priority=p.get("priority") if p.get("priority") in ("Low", "Medium", "High") else "Medium",
                              notes=str(p.get("notes") or "").strip())
    event("maintenance", {"id": t.id, "machine": machine, "type": t.type, "priority": t.priority})
    from maintenance.cmms import link_to_ca
    ca = link_to_ca(t)   # the same failure with a corrective action open: attached to it
    return {"msg": "Maintenance ticket sent" + (f" (it's happened before: corrective action #{ca.id} is open for it)" if ca else ""),
            "data": {"id": t.id}}


@cmd("ticketStatus", "tickets.work")
def ticket_status(p, ctx):
    from .models import TicketNote
    t = Ticket.objects.select_for_update().filter(pk=p.get("id")).first()
    need(t, "Ticket not found.")
    need(t.status != "Closed", "That request is already completed.")
    note = str(p.get("note") or "").strip()
    need(len(note) <= 4000, "Keep the repair note under 4,000 characters.")
    t.status = "In progress" if t.status != "In progress" and not p.get("close") else "Closed"
    t.updated, t.updated_by = ctx.now, ctx.by
    if t.status == "Closed":
        t.closed_at = ctx.now
    t.save()
    TicketNote.objects.create(ticket=t, t=ctx.now, by=ctx.by, kind="closed" if t.status == "Closed" else "started",
                              text=note or ("Completed" if t.status == "Closed" else "Started work"))
    if t.status == "Closed" and t.pm_id:   # planned maintenance done: its count starts again
        from . import pm
        pm.completed(t, ctx.now, ctx.by)
    event("maintenance_status", {"id": t.id, "status": t.status})
    notify((f"Maintenance completed on {t.machine} · {t.type} by {ctx.by}" + (f": {note}" if note else "")) if t.status == "Closed"
           else f"Maintenance started on {t.machine} · {t.type} ({ctx.by})", "maint", lines=[t.line or t.machine, t.machine], go="maintenance")
    return {"msg": "Marked complete" if t.status == "Closed" else "Work started"}


@cmd("ticketNote", "tickets.work")
def ticket_note(p, ctx):
    from .models import TicketNote
    t = Ticket.objects.filter(pk=p.get("id")).first()
    need(t, "Ticket not found.")
    text = str(p.get("text") or "").strip()
    need(text, "Write the repair note first.")
    need(len(text) <= 4000, "Keep the repair note under 4,000 characters.")
    TicketNote.objects.create(ticket=t, t=ctx.now, by=ctx.by, text=text)
    # a note never changes the status: that's only done on the Maintenance page (ticketSet)
    t.updated, t.updated_by = ctx.now, ctx.by
    t.save(update_fields=["updated", "updated_by"])
    event("maintenance_note", {"id": t.id})
    notify(f"Repair note on {t.machine} · {t.type} from {ctx.by}: {text}", "maint", lines=[t.line or t.machine, t.machine], go="maintenance")
    return {"msg": "Repair note added"}


# ------------------------------------------------------------------ planned maintenance (Maintenance › PM schedule)
def _pm_number(v, what, lo=0.0001, hi=10_000_000):
    n = to_number(v)
    need(n is not None and lo <= n <= hi, what)
    return n


@cmd("pmSave", "pm.edit")
def pm_save(p, ctx):
    """Add or change a PM task."""
    from . import pm
    from .models import PMTask
    t = PMTask.objects.filter(pk=p.get("id")).first() if p.get("id") else PMTask(created=ctx.now)
    need(t is not None, "That PM task is no longer on file.")
    machine, sub = split_machine(p.get("machine"))   # Barbara, or a machine on it (Barbara › P7 Pleater)
    machine = machine[:60]
    need(machine, "Pick the machine or equipment.")
    known = set(Machine.objects.values_list("name", flat=True)) | set(config().get("equipment", []))
    need(machine in known or machine == t.machine, "Pick the machine or equipment from the list.")
    title = re.sub(r"\s+", " ", str(p.get("title") or "")).strip()[:120]
    need(title, "Say what the job is, e.g. Grease the pleater chain.")
    unit = p.get("unit") if p.get("unit") in pm.UNITS else "days"
    meter = None
    if unit == "meter":
        from maintenance.models import Meter
        meter = Meter.objects.filter(pk=p.get("meter") or 0, active=True).first()
        need(meter, "Pick the meter it goes by (meters are added in Maintenance › Assets).")
    need(unit in ("days", "meter") or pm.is_machine(machine), f"{machine} has no machine readings, so it can only go by days or a meter.")
    every = _pm_number(p.get("every"), "How often? Enter a number above 0.")
    if unit == "days":
        need(every <= 3660, "Every how many days? (10 years at most)")
    changed = t.pk and (t.unit != unit)
    if unit == "meter" and (t.meter_id != meter.pk or t.meter_at is None):
        t.meter_at = meter.value   # counts from the meter's value now
    t.machine, t.title, t.unit, t.every, t.meter = machine, title, unit, every, meter
    from maintenance.models import Asset
    t.asset = (Asset.objects.filter(pk=p.get("asset") or 0).first() if str(p.get("asset") or "").isdigit() else None) or sub
    eh = str(p.get("est_hours") or "").strip()
    t.est_hours = _pm_number(eh, "Estimated hours: a number above 0.") if eh else None
    t.steps = str(p.get("steps") or "").strip()[:4000]
    t.priority = p.get("priority") if p.get("priority") in ("Low", "Medium", "High") else "Medium"
    if "at_start_f" in p or "at_start" in p:   # the form says (an unticked box isn't posted)
        t.at_start = str(p.get("at_start") or "") in ("1", "true", "on", "True")   # a request already open for it stays
    if "active" in p:
        t.active = bool(p.get("active")) and p.get("active") not in ("0", "false", "off")
    if p.get("lastDone"):   # when it was last done, if before the suite knew about it
        d = valid_date(p.get("lastDone"))
        need(d, "Last done: pick a date.")
        from datetime import datetime, time as dtime

        from django.utils import timezone
        from plant.util import local
        t.last_done = ctx.now if local(ctx.now).date() == d else timezone.make_aware(datetime.combine(d, dtime(12)))
        need(t.last_done <= ctx.now, "Last done can't be in the future.")
    elif changed and t.last_done is None:
        t.last_done = ctx.now
    t.updated_by = ctx.by
    t.save()
    audit(ctx, f"PM schedule: saved {machine} · {title} (every {pm.fmt_amount(every, unit, meter)})")
    return {"msg": f"{title} saved.", "data": {"id": t.id}}


@cmd("pmDelete", "pm.edit")
def pm_delete(p, ctx):
    from .models import PMTask
    t = PMTask.objects.filter(pk=p.get("id")).first()
    need(t, "That PM task is no longer on file.")
    open_ = t.tickets.exclude(status="Closed")
    for x in open_:   # its open request goes too (the completed ones stay as history)
        x.delete()
    t.active = False
    t.save(update_fields=["active"])
    if not t.tickets.exists():
        t.delete()
    audit(ctx, f"PM schedule: removed {t.machine} · {t.title}")
    return {"msg": f"{t.title} removed."}


@cmd("pmDone", "tickets.work")
def pm_done(p, ctx):
    """Log a PM task done now (early, or its open request completed from the PM schedule)."""
    from . import pm
    from .models import PMTask
    t = PMTask.objects.select_for_update().filter(pk=p.get("id")).first()
    need(t, "That PM task is no longer on file.")
    note = str(p.get("note") or "").strip()
    need(len(note) <= 4000, "Keep the note under 4,000 characters.")
    pm.log_done(t, ctx.now, ctx.by, note)
    notify(f"Planned maintenance done on {t.machine}: {t.title} ({ctx.by})", "maint", lines=[t.machine], go="maintenance")
    return {"msg": f"{t.title} logged as done. The count starts again from now."}


@cmd("pmOpenNow", "pm.edit")
def pm_open_now(p, ctx):
    """Open the request for a task now, before it falls due."""
    from . import pm
    from .models import PMTask
    t = PMTask.objects.filter(pk=p.get("id")).first()
    need(t, "That PM task is no longer on file.")
    need(not pm.open_ticket(t), "This task already has an open request.")
    pm.open_request(t, ctx.now, by=ctx.by)
    return {"msg": f"Request opened for {t.title}."}


@cmd("noteAdd")
def note_add(p, ctx):
    text = str(p.get("text") or "").strip()
    need(text, "Write the note first.")
    m = line_of(ctx.line)
    pinned = bool(p.get("pinned")) and bool(ctx.line)
    ShiftNote.objects.create(shift=active_run(m) if m else None, t=ctx.now, line=ctx.line or "", by=ctx.by, text=text, pinned=pinned)
    event("note", {"line": ctx.line, "text": text, "pinned": pinned})
    if pinned:
        return {"msg": "Saved. The next operator to start a shift on " + ctx.line + " has to read it first."}


HANDOFF_DAYS = 3   # a must-read note older than this no longer holds up the next shift


def handoffs(line, now):
    """Must-read notes on a line that nobody starting a shift has acknowledged yet."""
    return list(ShiftNote.objects.filter(line=line, pinned=True, acked_t__isnull=True, t__gte=now - timedelta(days=HANDOFF_DAYS)).order_by("t"))


@cmd("downtimeSet")
def downtime_set(p, ctx):
    d = Downtime.objects.filter(pk=p.get("id")).first()
    need(d, "That stop is no longer on file.")
    if "reason" in p:
        reason = str(p["reason"] or "").strip()[:120] or None
        lead = perms.can(ctx.user, "downtime.reason")   # Admin › Permissions
        # Operators pick from the list (Admin > Downtime reasons) and can't change a reason someone else entered.
        # Maintenance and shift leads can type their own reason or change one already entered.
        if not lead:
            need(not reason or reason in config()["reasons"], "Pick a reason from the list. Maintenance or a shift lead can enter a different one.")
            need(not d.reason or d.by == ctx.by or not reason, f"{d.by or 'Someone'} already entered a reason. Maintenance or a shift lead can change it.")
            need(reason or not d.reason or d.by == ctx.by, "Maintenance or a shift lead can clear a reason.")
        if d.reason and reason != d.reason and lead:
            d.notes = (d.notes + " " if d.notes else "") + f"[{ctx.by} changed the reason from {d.reason}]"
        d.reason, d.by = reason, ctx.by
    if "notes" in p:
        d.notes = str(p.get("notes") or "")
    d.save()
    event("downtime_update", {"id": d.id, "reason": d.reason, "notes": d.notes})


@cmd("ackNotices", "none")
def ack_notices(p, ctx):
    """Mark notices read on this machine's screen (other machines still see theirs). With no machine, for everyone."""
    from .models import NoticeRead
    line = str(p.get("line") or ctx.line or "")
    qs = Notice.objects.all()
    if p.get("id"):
        qs = qs.filter(pk=p["id"])
    else:
        qs = qs.filter(t__gte=ctx.now - timedelta(days=14))
    if not line:
        qs.update(read=True)
        return
    for n in qs:
        if not n.lines or line in n.lines:
            NoticeRead.objects.get_or_create(notice=n, line=line, defaults={"by": ctx.by, "t": ctx.now})


def _spec_number(v):
    """A drawing value as a number: 12.5, "12.5", "12.5 in" or "±0.06" (attribute tables keep them as text); None if
    there's no number in it."""
    if isinstance(v, (int, float)):
        return float(v)
    m = re.search(r"-?\d+(?:\.\d+)?|-?\.\d+", str(v or "").replace(",", ""))
    return float(m.group()) if m else None


def _drawing_link(v):
    """A drawing link worth an Open drawing button: a web address (http/https), else ""."""
    v = str(v or "").strip()
    return v if re.match(r"(?i)^https?://[^\s]+$", v) and len(v) <= 2048 else ""


def _first_row(name, key, ctx):
    q = SavedQuery.objects.filter(name=name).first()
    if not q:
        return None
    rows = integrations.run_saved(q.sql, {"part": key, "machine": ctx.line or "", "from_part": "", "mo": "",
                                          **machine_params(line_of(ctx.line) if ctx.line else None)})["rows"]
    return {str(k).lower(): v for k, v in rows[0].items()} if rows else {}


SPEC_NUMS = ("pleats", "len", "wid", "ph", "sb", "tol")


def specs_from_library():
    """Filter dimensions come from the 3D filter library (in the suite), not the asset database (Admin › Part data)."""
    return (settings_obj().settings.get("specsFrom") or "3d") == "3d"


def pull_specs_3d(key, ctx=None):
    """Parts & specs from the 3D filter library (Quality › 3D viewer): pleats, overall length, width, pleat height and
    side band height, in inches, worked out as the viewer does. A value the library doesn't have (or still flags as
    needing review) stays as typed in Parts & specs, else blank: never a guess. Tolerance, drawing rev, media and the
    measurements added in Quality › Tolerances stay as they are on file; the drawing file's link and rev still come
    from the asset database when Drawing file is wired there. Returns what happened in a sentence."""
    from quality import viewer
    ctx = ctx or Ctx()
    x = viewer.find(key)
    if not x:
        return f"{key} isn't in the 3D filter library. Showing the dimensions on file."
    d = viewer.dims(x)
    lib = {"pleats": d["pleats"], "len": d["olen"], "wid": d["wid"], "ph": d["ph"], "sb": d["sb"]}
    vals = {f: (round(v, 0) if f == "pleats" else round(v / 25.4, 4)) for f, v in lib.items() if v is not None}
    ps = PartSpec.objects.filter(key=key).first()
    hand = set(ps.hand or []) if ps else set()
    keep = {f: (vals[f] if f in vals else getattr(ps, f) if ps and f in hand else None) for f in lib}
    keep["tol"] = ps.tol if ps else None
    defaults = {**keep, "rev": ps.rev if ps else "", "sheet_tol": viewer.sheet_tols(x)}
    if not (ps and "media" in hand):
        mtype = str(((x.data or {}).get("info") or {}).get("mtype") or "").strip()[:80]
        if mtype:
            defaults["media"] = mtype
    if integrations.query_ready("part_drawing"):   # the drawing file itself (a link to the PDF) when wired
        try:
            dr = _first_row("part_drawing", key, ctx) or {}
        except Exception as e:  # noqa: BLE001 - the dimensions still load
            log.warning("drawing file lookup for %s failed: %s", key, e)
            dr = {}
        url = _drawing_link(dr.get("url"))
        if url:
            defaults["drawing_url"] = url
        if str(dr.get("rev") or "").strip():
            defaults["rev"] = str(dr["rev"]).strip()[:20]
    PartSpec.objects.update_or_create(key=key, defaults=defaults)
    missing = [SPEC_LABEL[f] for f in lib if keep[f] is None and not (f == "sb" and not d["side_on"])]
    return f"{key}: dimensions loaded from the 3D filter library ({fmt_t(ctx.now)})." + (
        f" Not in the library (left blank): {', '.join(missing)}." if missing else "")


def pull_drawing(key, ctx=None):
    """The part's drawing into Parts & specs: from the 3D filter library (specs_from_library), else from the asset
    database: Part specs (dimensions, rev) and Drawing file (rev, link). The drawing file's rev wins: it comes with
    the file operators open. Returns what happened in a sentence, or None when no drawing queries are set up. Raises
    when the database can't be read."""
    if specs_from_library():
        return pull_specs_3d(key, ctx)
    if not integrations.query_ready("part_spec", "part_drawing"):
        return None
    ctx = ctx or Ctx()
    o, d = _first_row("part_spec", key, ctx), _first_row("part_drawing", key, ctx)
    if not (o or d):
        return f"The asset database has nothing for {key}."
    o, d = o or {}, d or {}
    ps = PartSpec.objects.filter(key=key).first()
    hand = set(ps.hand or []) if ps else set()
    vals = {f: n for f in SPEC_NUMS if (n := _spec_number(o.get(f))) is not None}
    vals = {f: to_inches(v, o.get(f + "_uom") or o.get("uom"), f) for f, v in vals.items()}
    rev = str(d.get("rev") or o.get("rev") or (ps.rev if ps and "rev" in hand else "")).strip()[:20]
    url = _drawing_link(d.get("url")) or (ps.drawing_url if ps else "") or ""
    if not (vals or ps):   # a drawing file but no dimensions: nothing to check against
        return (f"Drawing rev {rev} found, but the asset database has no dimensions for {key}. Add them in Quality › Parts & specs "
                f"(or wire Part specs in the Connector builder) to keep the drawing.")
    # What the asset database has, as it has it. What it doesn't have stays blank (never a guess), unless someone
    # typed it in Parts & specs.
    keep = {f: (vals[f] if f in vals else getattr(ps, f) if ps and f in hand else None) for f in SPEC_NUMS}
    media = str(o.get("media") or "").strip()[:80] or (ps.media if ps and "media" in hand else "")
    from . import qc
    extra = {}
    for f in qc.features():   # measurements added in Quality › Tolerances
        k = f["key"]
        n = _spec_number(o.get(k))
        if n is not None:
            extra[k] = to_inches(n, o.get(k + "_uom") or o.get("uom"), k)
        elif ps and k in hand and (ps.extra or {}).get(k) is not None:
            extra[k] = ps.extra[k]
    PartSpec.objects.update_or_create(key=key, defaults={**keep, "rev": rev, "media": media, "drawing_url": url, "extra": extra})
    missing = [SPEC_LABEL[f] for f in SPEC_NUMS if keep[f] is None]
    return f"Drawing rev {rev or '—'} loaded from the asset database ({fmt_t(ctx.now)})." + (
        f" Not in the asset database (left blank): {', '.join(missing)}." if missing else "")


UNIT_IN = {"mm": 1 / 25.4, "millimeter": 1 / 25.4, "millimeters": 1 / 25.4, "millimetre": 1 / 25.4, "millimetres": 1 / 25.4,
           "cm": 1 / 2.54, "centimeter": 1 / 2.54, "centimeters": 1 / 2.54, "m": 1 / 0.0254,
           "in": 1, "inch": 1, "inches": 1, '"': 1, "''": 1, "ft": 12, "feet": 12, "foot": 12}


def to_inches(v, unit, spec=""):
    """A dimension from the asset database in inches: by its unit of measure column when wired (mm, cm, in…),
    else by Quality › Parts & specs › units (which values the asset database keeps in mm). Pleats aren't lengths."""
    if spec == "pleats":
        return v
    u = str(unit or "").strip().lower().rstrip(".")
    f = UNIT_IN.get(u)
    if f is None:
        f = 1 / 25.4 if (config().get("assetUnits") or {}).get(spec) == "mm" else 1
    return round(v * f, 4) if f != 1 else v


def refresh_part(item, force=False):
    """Make sure Parts & specs has the asset database's latest for this part before it's used (a QC check judged, a
    drawing or Part Info shown). At most every "assetsEvery" minutes per part (Admin › Connections › Pulls every; also
    when the database can't be reached), unless force. Never raises: the dimensions on file are used when the database can't be read."""
    from django.core.cache import cache
    key = part_key(item)
    if not key:
        return
    ck = "spec-fresh:" + key
    if not force and cache.get(ck):
        return
    every = settings_obj().settings.get("assetsEvery", 1)   # Admin › Connections › Pulls every (0: every time)
    if every:
        cache.set(ck, 1, int(float(every) * 60))
    try:
        pull_drawing(key)
    except Exception as e:  # noqa: BLE001 - the dimensions on file still work
        log.warning("Couldn't read the drawing for %s from the asset database: %s", key, e)


@cmd("getDrawing")
def get_drawing(p, ctx):
    m = line_of(ctx.line)
    sh = active_run(m) if m else None
    key = part_key(p.get("part"))
    try:
        msg = pull_drawing(key, ctx)
    except Exception as e:  # noqa: BLE001
        msg = f"Asset database not reachable ({e}). Showing the drawing on file."
    if sh:
        sh.draw_checked = ctx.now
        sh.save(update_fields=["draw_checked"])
    return {"msg": msg or f"Rev {spec_for(key)['rev']} is current (checked {fmt_t(ctx.now)})."}


@cmd("overrideSet", "runs.override")
def override_set(p, ctx):
    sh = shift_of(p, ctx)
    o = {}
    for k in ("ppm", "pleats", "ph", "glue"):
        try:
            v = float(p.get(k))
            if v > 0:
                o[k] = v
        except (TypeError, ValueError):
            pass
    if p.get("why"):
        o["why"] = str(p["why"])
    sh.override = dict(o, by=ctx.by) if o else None
    sh.save(update_fields=["override"])
    event("setting_override", {"line": sh.line, **o})
    audit(ctx, f"Temporary settings on {sh.line}: {json.dumps(o)}")
    return {"msg": "Setting applied to this MO"}


@cmd("overrideClear", "runs.override")
def override_clear(p, ctx):
    sh = shift_of(p, ctx)
    sh.override = None
    sh.save(update_fields=["override"])
    audit(ctx, f"Cleared temporary settings on {sh.line}")


# ---------------------------------------------------------- orders from S2K
def valid_date(s):
    from datetime import date
    try:
        return date.fromisoformat(s) if s and re.match(r"^\d{4}-\d{2}-\d{2}$", s) else None
    except ValueError:
        return None


def import_mos(ctx, rows, source="s2k"):
    """Open MOs from S2K: new ones added and merged into their orders (one MO per stage, plant/mofamily.py), a
    newer revision of one on file updates it. A bad row is skipped; the rest still come in."""
    from plant import mofamily
    added, updated, skipped = mofamily.upsert(rows, source)
    if updated:
        log.info("MO import updated %s MOs to S2K's latest revision", updated)
    if added:
        notify(f"{added} new MO{'s' if added > 1 else ''} from S2K are waiting in the Scheduler", "planner")
        audit(ctx, f"Imported {added} MOs")
    if skipped:
        log.warning("MO import skipped %s rows without a usable MO number, item or quantity", skipped)
        notify(f"{skipped} MO row{'s' if skipped > 1 else ''} from S2K skipped: missing MO number, item or quantity", "planner")
    return added


@cmd("importMOs", "schedule.edit")
def cmd_import(p, ctx):
    n = import_mos(ctx, p.get("list"), "import")
    return {"msg": f"{n} new MO{'s' if n != 1 else ''} added to the Scheduler" if n else "No new MOs found"}


def s2k_rows():
    """Open MOs from S2K: from the read-only S2K database (saved query) or from the export URL."""
    s = settings_obj().settings
    if s.get("s2kSource") == "db":
        q = SavedQuery.objects.filter(name="s2k_mos").first()
        if not q:
            raise integrations.ConnError("Save the S2K query in Admin › Connections › S2K first.")
        rows, truncated = integrations.s2k_db_rows(q.sql)
        if truncated:
            log.warning("S2K query returned more than 5000 rows; only the first 5000 were read")
        return rows
    if s.get("s2kSource") == "api":
        return integrations.s2k_api_rows()
    if not s.get("s2kUrl"):
        raise integrations.ConnError("Set the S2K export URL in Admin › Connections first.")
    rows = integrations.get_json(s["s2kUrl"])
    if not isinstance(rows, list):
        raise integrations.ConnError("S2K did not send a list of MOs.")
    return rows


def s2k_on(s):
    src = s.get("s2kSource")
    return integrations.s2k_db_ready() if src == "db" else integrations.s2k_api_ready() if src == "api" else bool(s.get("s2kUrl"))


@cmd("s2kPull", "lead")
def s2k_pull(p, ctx):
    try:
        rows = s2k_rows()
    except integrations.ConnError as e:
        raise Need(str(e))
    n = import_mos(ctx, rows)
    integrations.set_conn("s2k", True, f"{len(rows)} rows · {n} new")
    return {"msg": f"{n} new MOs from S2K" if n else "No new MOs in S2K"}


# ---------------------------------------------------------- people
def apply_people(ctx, rows):
    need(isinstance(rows, list), "The people list must be a JSON list of people.")
    add = upd = 0
    for r in rows:
        if not isinstance(r, dict) or not r.get("id") or not r.get("name"):
            continue
        u = Person.objects.filter(ext_id=str(r["id"])).first()
        r = dict(r, name=str(r["name"])[:120])
        if u:
            u.name = r["name"]
            if r.get("role") in ("operator", "maintenance", "lead", "admin"):
                u.role = r["role"]
            if r.get("pin") and not Person.objects.filter(pin__iexact=str(r["pin"])).exclude(pk=u.pk).exists():
                u.pin = str(r["pin"])[:12]
            u.save()
            upd += 1
        else:
            u = Person.objects.create(ext_id=str(r["id"]), name=r["name"], role=r.get("role") if r.get("role") in ("operator", "maintenance", "lead", "admin") else "operator",
                                      pin=str(r.get("pin") or "")[:12] if r.get("pin") and not Person.objects.filter(pin__iexact=str(r["pin"])[:12]).exists() else "",
                                      source="list")
            add += 1
        u.trained.set(Machine.objects.filter(name__in=r.get("trained") or []))
    if add:
        audit(ctx, f"People list: {add} added, {upd} updated")
    return f"{add} added, {upd} updated"


@cmd("peoplePull", "team.import")
def people_pull(p, ctx):
    url = settings_obj().settings.get("peopleUrl")
    need(url, "Set the people list URL in Admin › Connections first.")
    msg = apply_people(ctx, integrations.get_json(url))
    integrations.set_conn("people", True, msg)
    return {"msg": "People list: " + msg}


def apply_paycom(ctx, employees, stale=False):
    st = settings_obj()
    P = st.settings["paycom"]

    def inc(v, f, exact=False):
        lst = [x.strip().lower() for x in str(f or "").split(",") if x.strip()]
        v = " ".join(str(v or "").lower().split())
        return not lst or any((x == v) if exact else (x in v) for x in lst)

    if not isinstance(employees, list):
        raise Need("Paycom did not send an employee list. Nobody was changed.")
    lst = [e for e in employees if isinstance(e, dict) and e.get("code") and inc(e.get("department"), P.get("dept")) and inc(e.get("position"), P.get("position"), bool(P.get("positionExact")))]
    known = Person.objects.filter(source="paycom", active=True).count()
    if known and (not lst or len(lst) < known * 0.5):
        P["msg"] = (f"Paycom sent {len(lst)} matching people but {known} are active here, so nothing was changed. "
                    "Check the department and position filters, or Paycom itself.")
        st.save(update_fields=["settings"])
        raise Need(P["msg"])
    seen, add, upd, off, back, no_pin = set(), 0, 0, 0, 0, 0
    for e in lst:
        seen.add(e["code"])
        u = Person.objects.filter(eecode=e["code"]).first()
        if u:
            was = u.active
            u.name, u.dept, u.position, u.active, u.left_list = (str(e["name"])[:120], str(e.get("department") or "")[:120],
                                                                 str(e.get("position") or "")[:120], bool(e.get("active")), False)
            u.save()
            off += was and not u.active
            back += (not was) and u.active
            upd += 1
            continue
        if not e.get("active"):
            continue
        pin = e.get("badge") if P.get("pinFrom") == "badge" else e["code"] if P.get("pinFrom") == "code" else ""
        ok = bool(pin) and not Person.objects.filter(pin__iexact=str(pin)).exists()
        no_pin += not ok
        Person.objects.create(name=str(e["name"])[:120], pin=str(pin)[:12] if ok else "", role="operator", eecode=str(e["code"])[:40], source="paycom",
                              dept=str(e.get("department") or "")[:120], position=str(e.get("position") or "")[:120])
        add += 1
    for u in Person.objects.filter(source="paycom", active=True).exclude(eecode__in=seen):
        u.active, u.left_list = False, True
        u.save()
        off += 1
    P["last"] = ms(ctx.now)
    P["msg"] = (f"{len(lst)} matched · {add} added · {upd} checked · {off} set inactive" + (f" · {back} back to active" if back else "") +
                (f" · {no_pin} need a PIN" if no_pin else "") + (" · Paycom unreachable, used the last list" if stale else ""))
    st.save(update_fields=["settings"])
    if add or off or back:
        audit(ctx, "Paycom import: " + P["msg"])
        if add:
            notify(f"{add} new operator{'s' if add > 1 else ''} imported from Paycom — set their training", "team")
    return P["msg"]


@cmd("paycomImport", "team.import")
def paycom_import(p, ctx):
    need(integrations.paycom_ready(), "Paycom is not set up. Add PAYCOM_SID and PAYCOM_TOKEN to the server .env.")
    return {"msg": "Paycom: " + apply_paycom(ctx, integrations.paycom_employees())}


@cmd("paycomPositions", "connections.edit")
def paycom_positions(p, ctx):
    """Every position title Paycom has for active employees (in the department filter), with how many people hold it."""
    from collections import Counter
    need(integrations.paycom_ready(), "Paycom is not set up. Add PAYCOM_SID and PAYCOM_TOKEN to the server .env.")
    P = settings_obj().settings.get("paycom") or {}
    depts = [x.strip().lower() for x in str(P.get("dept") or "").split(",") if x.strip()]
    c = Counter()
    for e in integrations.paycom_employees():
        if not e.get("active") or (depts and not any(d in str(e.get("department") or "").lower() for d in depts)):
            continue
        c[" ".join(str(e.get("position") or "").split()) or "(no position)"] += 1
    return {"data": sorted(c.items(), key=lambda x: (-x[1], x[0].lower()))}


@cmd("paycomPositionsSet", "connections.edit")
def paycom_positions_set(p, ctx):
    pos = [" ".join(str(x).split()) for x in (p.get("positions") or []) if str(x).strip() and str(x) != "(no position)"]
    need(all("," not in x and len(x) <= 120 for x in pos), "A position title can't contain a comma.")
    st = settings_obj()
    P = st.settings.setdefault("paycom", {})
    P["position"], P["positionExact"] = ", ".join(pos), bool(pos)
    st.save(update_fields=["settings"])
    audit(ctx, "Paycom import limited to positions: " + (", ".join(pos) if pos else "all positions"))
    return {"msg": f"Importing {len(pos)} position{'s' if len(pos) != 1 else ''}" if pos else "Importing every position"}


@cmd("paycomFields", "connections.edit")
def paycom_fields(p, ctx):
    need(integrations.paycom_ready(), "Paycom is not set up. Add PAYCOM_SID and PAYCOM_TOKEN to the server .env.")
    return {"data": integrations.paycom_fields()}


@cmd("userAdd", "team.manage")
def user_add(p, ctx):
    name, pin = str(p.get("name") or "").strip(), str(p.get("pin") or "").strip()
    need(name and pin, "Name and PIN are both needed.")
    need(re.match(r"^[A-Za-z0-9]{3,12}$", pin), "PINs are 3–12 letters or digits.")
    need(not Person.objects.filter(pin__iexact=pin).exists(), "That PIN is already used.")
    role = p.get("role") if p.get("role") in ("operator", "maintenance", "lead", "admin") else "operator"
    need(role != "admin" or perms.can(ctx.user, "permissions.manage"), "Only someone who manages permissions can add an Admin.")
    Person.objects.create(name=name, pin=pin, role=role)
    audit(ctx, f"Added {name}")


@cmd("userSet", "team.manage")
def user_set(p, ctx):
    u = Person.objects.filter(pk=p.get("id")).first()
    need(u, "Person not found.")
    f, v = p.get("f"), p.get("v")
    need(u.role != "admin" or perms.can(ctx.user, "permissions.manage") or f == "train", "Only someone who manages permissions can change an Admin's login.")
    if f == "name":
        v = " ".join(str(v or "").split())
        need(v, "Type a name.")
        need(len(v) <= 120, "Names can be up to 120 characters.")
        if v != u.name:
            audit(ctx, f"Renamed {u.name} to {v}")
            u.name = v
    elif f == "role":
        need(v in ("operator", "maintenance", "lead", "admin"), "Unknown role.")
        need(v != "admin" or perms.can(ctx.user, "permissions.manage"), "Only someone who manages permissions can make someone an Admin.")
        need(not (u.role == "admin" and v != "admin" and Person.objects.filter(role="admin", active=True).count() < 2),
             "This is the only Admin. Make someone else an Admin first.")
        u.role = v
        audit(ctx, f"{u.name} role set to {dict(Person.ROLES)[v].lower() if v != 'admin' else 'Admin'}")
    elif f == "train":
        m = Machine.objects.filter(name=(v or {}).get("line")).first()
        need(m, "Unknown machine.")
        (u.trained.add if v.get("on") else u.trained.remove)(m)
        audit(ctx, f"{u.name} {'trained' if v.get('on') else 'untrained'} on {m.name}")
    elif f == "pin":
        v = str(v or "").strip()
        need(not v or re.match(r"^[A-Za-z0-9]{3,12}$", v), "PINs are 3–12 letters or digits.")
        need(not v or not Person.objects.filter(pin__iexact=v).exclude(pk=u.pk).exists(), "Someone else already uses that PIN.")
        u.pin = v
        audit(ctx, f"PIN {'set' if v else 'cleared'} for {u.name}")
    elif f == "active":
        need(u.pk != ctx.user.pk, "You cannot deactivate yourself.")
        need(v or u.role != "admin" or Person.objects.filter(role="admin", active=True).count() > 1,
             "This is the only Admin. Make someone else an Admin first.")
        u.active = bool(v)
        audit(ctx, f"{u.name} set {'active' if u.active else 'inactive'}")
    else:
        raise Need("Unknown field.")
    u.save()


@cmd("extraBreakAdd", "lists.edit")
def extra_break_add(p, ctx):
    """Schedule an extra break: at a time of day, for some minutes, on one day or every day up to a date, on every
    line or only some. Runs pause through it, stops in it aren't downtime, and the lines' operators are told."""
    from datetime import date as _date

    from plant.models import ExtraBreak
    from plant.util import local

    def day(v, label):
        try:
            return _date.fromisoformat(str(v or "").strip())
        except ValueError:
            raise Need(f"Pick the {label}.")
    d = day(p.get("day"), "day")
    until = day(p.get("until"), "last day") if str(p.get("until") or "").strip() else None
    today = local(ctx.now).date()
    need(d >= today, "Pick today or a later day.")
    need(not until or until >= d, "The last day can't be before the first day.")
    need(not until or (until - d).days <= 92, "Repeat it for up to three months at a time.")
    start = str(p.get("start") or "").strip()
    need(re.match(r"^([01]\d|2[0-3]):[0-5]\d$", start), "Pick the start time.")
    mins = to_number(p.get("minutes"))
    need(mins is not None and mins == int(mins) and 1 <= mins <= 240, "Minutes must be a whole number from 1 to 240.")
    label = " ".join(str(p.get("label") or "").split())[:60] or "Break"
    names = [str(x) for x in (p.get("machines") or []) if str(x).strip()]
    ms_ = list(Machine.objects.filter(name__in=names))
    need(len(ms_) == len(set(names)), "One of those machines isn't on the list any more.")
    for y in ExtraBreak.objects.filter(day=d, until=until, start=start, minutes=int(mins)).prefetch_related("machines"):
        need({m.pk for m in y.machines.all()} != {m.pk for m in ms_}, "That break is already scheduled.")
    x = ExtraBreak.objects.create(day=d, until=until, start=start, minutes=int(mins), label=label, by=ctx.by, t=ctx.now)
    x.machines.set(ms_)
    from suite.templatetags.suite import clock
    from datetime import datetime as _dt
    s0 = _dt(2000, 1, 1, int(start[:2]), int(start[3:]))
    when = (f"{clock(s0)}–{clock(s0 + timedelta(minutes=int(mins)))}" +
            (" today" if d == today and not until else f" on {d:%a} {d.month}/{d.day}" if not until
             else f" every day {d.month}/{d.day}–{until.month}/{until.day}"))
    lines = [m.name for m in ms_] or list(Machine.objects.filter(Machine.kiosk_q(), active=True).values_list("name", flat=True))
    audit(ctx, f"Extra break \"{label}\" {when}, {int(mins)} min, " + (", ".join(m.name for m in ms_) if ms_ else "every line"))
    notify(f"{label}: {when}, added by {ctx.by}", "break", lines=[m.name for m in ms_] or None, go="schedule")
    refresh_schedule(f"{ctx.by} (extra break)")
    return {"msg": f"{label} scheduled {when}", "data": {"id": x.pk, "lines": lines}}


@cmd("extraBreakDel", "lists.edit")
def extra_break_del(p, ctx):
    from plant.models import ExtraBreak
    x = ExtraBreak.objects.filter(pk=p.get("id"), cancelled_at__isnull=True).prefetch_related("machines").first()
    need(x, "That break is already gone.")
    names = [m.name for m in x.machines.all()]
    audit(ctx, f"Removed extra break \"{x.label}\" {x.start} on {x.day}")
    from suite.templatetags.suite import clock
    from datetime import datetime as _dt
    at = clock(_dt(2000, 1, 1, int(x.start[:2]), int(x.start[3:5])))
    notify(f"{x.label} at {at} on {x.day:%a} {x.day.month}/{x.day.day} was cancelled by {ctx.by}", "break", lines=names or None, go="schedule")
    from plant.util import at_wall
    first = at_wall(x.day, int(x.start[:2]) * 60 + int(x.start[3:5]))
    if first > ctx.now:
        x.delete()   # it never happened: nothing to keep
    else:            # some of its times are past: they stay on record (and stops then stay planned); the rest are off
        x.cancelled_at, x.cancelled_by = ctx.now, ctx.by
        x.save(update_fields=["cancelled_at", "cancelled_by"])
    refresh_schedule(f"{ctx.by} (extra break removed)")
    return {"msg": "Break removed"}


@cmd("personSave", "team.manage")
def person_save(p, ctx):
    """Everything from a person's Edit dialog at once: only the fields that changed are written, and if any of them
    is refused nothing is saved."""
    u = Person.objects.select_for_update().filter(pk=p.get("id")).first()
    need(u, "Person not found.")
    changed = 0
    for f in ("name", "role", "pin"):
        if f in p and str(p.get(f) or "").strip() != str(getattr(u, f) or "").strip():
            user_set({"id": u.pk, "f": f, "v": p.get(f)}, ctx)
            u.refresh_from_db()
            changed += 1
    if "active" in p and u.source != "paycom" and bool(p.get("active")) != u.active:
        user_set({"id": u.pk, "f": "active", "v": bool(p.get("active"))}, ctx)
        u.refresh_from_db()
        changed += 1
    if isinstance(p.get("trained"), list):
        want = {str(x) for x in p["trained"]}
        have = set(u.trained.values_list("name", flat=True))
        for m in Machine.objects.filter(active=True):
            if (m.name in want) != (m.name in have):
                user_set({"id": u.pk, "f": "train", "v": {"line": m.name, "on": m.name in want}}, ctx)
                changed += 1
    return {"msg": f"Saved {u.name}" if changed else "No changes to save"}


# ---------------------------------------------------------- admin lists, machines, shifts, parts, rules
LISTS = ["reasons", "safety", "pm", "coSteps", "endSteps", "inkjetSteps", "issueTypes", "equipment"]
PER_MACHINE = ("coSteps", "endSteps", "inkjetSteps")   # each machine can have its own copy of these


def machine_list(k, machine_name, cfg=None):
    """A checklist as one machine uses it: its own (Admin › Checklists, that machine), else the standard one."""
    cfg = cfg if cfg is not None else config()
    own = ((cfg.get("machineLists") or {}).get(k) or {}).get(machine_name or "")
    return list(own) if own else list(cfg.get(k) or [])


def _list(k, m=""):
    need(k in LISTS, "Unknown list.")
    st = settings_obj()
    if m:
        need(k in PER_MACHINE, "That list is the same on every machine.")
        need(Machine.objects.filter(name=m).exists(), "Machine not found.")
        ml = st.config.setdefault("machineLists", {}).setdefault(k, {})
        if not ml.get(m):   # its first change: the machine's own list starts as a copy of the standard one
            ml[m] = list(st.config.get(k) or [])
        return st, ml[m]
    return st, st.config[k]


def _lname(p):
    return p["k"] + (f" ({p['m']})" if p.get("m") else "")


@cmd("listReset", "lists.edit")
def list_reset(p, ctx):
    """A machine goes back to the standard checklist."""
    k, m = p.get("k"), str(p.get("m") or "")
    need(k in PER_MACHINE and m, "Pick the machine.")
    st = settings_obj()
    ml = (st.config.get("machineLists") or {}).get(k) or {}
    if ml.pop(m, None) is not None:
        st.save(update_fields=["config"])
        audit(ctx, f"{m} uses the standard {k} again")
    return {"msg": f"{m} uses the standard list"}


@cmd("listAdd", "lists.edit")
def list_add(p, ctx):
    st, L = _list(p.get("k"), str(p.get("m") or ""))
    v = str(p.get("v") or "").strip()
    need(v, "Type the new item.")
    need(v.lower() not in [x.lower() for x in L], f'"{v}" is already on the list.')
    L.append(v)
    st.save(update_fields=["config"])
    audit(ctx, f'Added "{v}" to {_lname(p)}')


def _item(L, p):
    """The item a list screen acted on: its position, checked against the text the screen showed ("was") so a screen
    that wasn't refreshed can't change the item that moved into that place."""
    i = to_number(p.get("i"))
    ok = i is not None and float(i).is_integer() and 0 <= i < len(L)
    need(ok and (p.get("was") is None or L[int(i)] == str(p.get("was"))), "The list changed on another screen. Refresh and try again.")
    return int(i)


@cmd("listDel", "lists.edit")
def list_del(p, ctx):
    st, L = _list(p.get("k"), str(p.get("m") or ""))
    i = _item(L, p)
    need(len(L) > 1, "Keep at least one item on this list.")
    v = L.pop(i)
    st.save(update_fields=["config"])
    audit(ctx, f'Removed "{v}" from {_lname(p)}')
    return {"msg": f'Removed "{v}"'}


@cmd("listMove", "lists.edit")
def list_move(p, ctx):
    st, L = _list(p.get("k"), str(p.get("m") or ""))
    i = _item(L, p)
    j = i + (1 if to_number(p.get("d")) == 1 else -1)
    need(0 <= j < len(L), "Cannot move further.")
    L[i], L[j] = L[j], L[i]
    st.save(update_fields=["config"])
    audit(ctx, f"Reordered {_lname(p)}")


@cmd("listSet", "lists.edit")
def list_set(p, ctx):
    st, L = _list(p.get("k"), str(p.get("m") or ""))
    i, v = _item(L, p), str(p.get("v") or "").strip()
    need(v, "An item cannot be blank. Use ✕ to remove it.")
    if L[i] != v:
        old, L[i] = L[i], v
        st.save(update_fields=["config"])
        audit(ctx, f'Renamed "{old}" to "{v}" in {_lname(p)}')


@cmd("lineAdd", "machines.edit")
def line_add(p, ctx):
    n = Machine.objects.filter(stage="s1").count() + 1
    while Machine.objects.filter(name=f"Machine {n}").exists():
        n += 1
    m = Machine.objects.create(name=f"Machine {n}", code=f"M{n}", stage="s1", speed_mode="fixed", ppm=200,
                               color=PALETTE[Machine.objects.count() % len(PALETTE)], feed_type="none",
                               sort=Machine.objects.count())
    m.shifts.set(Shift.objects.all())
    audit(ctx, f"Added machine {m.name}")
    return {"data": {"id": m.name}}


SOURCE_KEYS = {"db", "table", "orderCol", "keyCol", "keyVal", "maxAge"}
# prefix of the Admin field -> (Machine attribute, extra keys it takes, columns cleared when the table changes)
SOURCES = {"feed.src.": ("feed_src", set(), ()),
           "uptime.": ("uptime_src", {"type", "field", "runWhen"}, ("field",)),
           "err.": ("error_src", {"type", "field", "textField", "timeCol", "codeCol", "textCol", "ok"}, ("timeCol", "codeCol", "textCol"))}


def _set_source(m, f, v):
    """Admin > Machine data: one setting of the machine's table (feed.src.<key>), its run signal (uptime.<key>) or
    its errors and alarms (err.<key>). Table and column names are only stored here; they are checked against the
    database's own list whenever they are read."""
    from . import machinedata
    pre = next(x for x in SOURCES if f.startswith(x))
    attr, extra, cols = SOURCES[pre]
    key = f[len(pre):]
    cur = dict(getattr(m, attr) or {})
    need(key in SOURCE_KEYS | extra, "Unknown field.")
    clear = {c: "" for c in ("orderCol", "keyCol", *cols)}
    if attr == "feed_src" and key in ("db", "table", "keyCol", "keyVal"):
        cur.pop("where", None)    # set by hand here: no longer the connector builder's source card
        cur.pop("source", None)
    if key == "db":
        need(v in machinedata.TABLE_DBS, "Pick the machine data database or the asset database.")
        if cur.get("db") != v:
            cur.update(table="", **clear)
    elif key == "type":
        need(v in ("", "feed", "db"), "Unknown source.")
        if v == "db":
            cur.setdefault("db", "machines")
    elif key == "runWhen":
        need(v in ("high", "low"), "Pick High or Low.")
    elif key == "maxAge":
        try:
            v = max(0.0, min(1440.0, float(v or 0)))
        except (TypeError, ValueError):
            raise Need("Type the minutes as a number (0 = never).")
    else:
        v = str(v or "").strip()
        need(len(v) <= (200 if key == "ok" else 80 if key in ("keyVal", "field", "textField") else 64), "That is too long.")
        if key == "table" and cur.get("table") != v:
            cur.update(**clear)
    cur[key] = v
    setattr(m, attr, cur)


@cmd("lineFeedTest", "machines.edit")
def line_feed_test(p, ctx):
    """Admin > Machine data > Test: the newest row of the machine's table, run signal or alarm log, and what the
    suite reads from it. Changes nothing."""
    from . import machinedata, machineerrors
    m = line_of(p.get("id"))
    need(m, "Machine not found.")
    which = p.get("which") if p.get("which") in ("uptime", "err") else "feed"
    try:
        if which == "feed":
            need(m.feed_type == "db", "Test reads a database table; set the source to Database table first.")
        elif which == "uptime":
            need((m.uptime_src or {}).get("type") == "db", "Set the run signal to come from a database table first.")
        else:
            need((m.error_src or {}).get("type") == "db", "Set errors to come from an alarm log table first.")
            return {"data": {"rows": machineerrors.preview(m)}}
        return {"data": machinedata.preview(m, which)}
    except integrations.ConnError as e:
        raise Need(str(e))
    except Need:
        raise
    except Exception as e:  # noqa: BLE001
        raise Need(f"Couldn't read it: {str(e)[:200]}")


@cmd("machineTables", "machines.edit")
def machine_tables(p, ctx):
    """Tables and their columns, for the machine-data pickers."""
    from . import machinedata
    db = p.get("db") or "machines"
    need(db in machinedata.TABLE_DBS, "Pick the machine data database or the asset database.")
    integrations.liveconfig.refresh()
    need(db in integrations.connections.databases, f"{integrations.DB_NAMES[db]} is not set up yet. Add it under Databases and accounts above.")
    try:
        return {"data": {"db": db, "tables": machinedata.tables(db)}}
    except integrations.ConnError as e:
        raise Need(str(e))


def tag_systems():
    """The other systems machines have a tag in (besides S2K's process code), e.g. PIM: Admin › Machines."""
    return [str(x) for x in config().get("tagSystems") or []]


def tag_param(name):
    """The placeholder a saved query uses for a system's tag: PIM → :tag_pim."""
    return "tag_" + (re.sub(r"[^a-z0-9]+", "_", str(name).lower()).strip("_") or "x")


def machine_params(m):
    """The machine's codes for a saved query: :line_code (S2K process code) and :tag_<system> for each system."""
    out = {"line_code": (m.code if m else "") or ""}
    for name in tag_systems():
        out[tag_param(name)] = ((m.tags or {}).get(name, "") if m else "") or ""
    return out


@cmd("tagSysAdd", "machines.edit")
def tag_sys_add(p, ctx):
    name = str(p.get("v") or "").strip()
    need(name, "Type the system's name, e.g. PIM.")
    need(len(name) <= 30, "System names can be up to 30 characters.")
    have = tag_systems()
    need(name.lower() not in [x.lower() for x in have] and name.upper() != "S2K", f"{name} is already there.")
    need(tag_param(name) not in [tag_param(x) for x in have], f"{name} would share a query placeholder with another system: pick another name.")
    st = settings_obj()
    st.config["tagSystems"] = have + [name]
    st.save()
    audit(ctx, f"Added the system {name} to machine tags (queries use :{tag_param(name)})")


@cmd("tagSysDel", "machines.edit")
def tag_sys_del(p, ctx):
    name = str(p.get("sys") or "")
    need(name in tag_systems(), "Unknown system.")
    st = settings_obj()
    st.config["tagSystems"] = [x for x in tag_systems() if x != name]
    st.save()
    for m in Machine.objects.all():
        if name in (m.tags or {}):
            m.tags = {k: v for k, v in m.tags.items() if k != name}
            m.save(update_fields=["tags"])
    audit(ctx, f"Removed the system {name} from machine tags")


@cmd("lineOperated", "machines.edit")
def line_operated(p, ctx):
    """An End Band / Arts & Crafts / Glue Bead line is a machine with operators (Operator Kiosk) or a station (Stations)."""
    m = Machine.objects.filter(name=p.get("id") or "").exclude(stage="s1").first()
    need(m, "That line isn't an End Band, Arts & Crafts or Glue Bead line.")
    on = bool(p.get("v"))
    need(on or not active_run(m), f"A shift is running on {m.name} at the Operator Kiosk. End it first.")
    if on:
        from scheduler.models import Job
        need(not Job.objects.filter(machine=m, op=m.stage, wip_started__isnull=False, wip_done__isnull=True).exists(),
             f"An MO is started on {m.name} at Stations. Complete it there first (or log what's done), then switch it to the Operator Kiosk.")
    m.operated = on
    m.save(update_fields=["operated"])
    audit(ctx, f"{m.name} is now " + ("a machine with operators (Operator Kiosk)" if on else "a station (Stations)"))
    return {"msg": f"{m.name} now runs from the " + ("Operator Kiosk" if on else "Stations screen") + "."}


@cmd("lineSet", "machines.edit")
def line_set(p, ctx):
    m = line_of(p.get("id"))
    need(m, "Machine not found.")
    busy = bool(active_run(m))
    f, v = p.get("f"), p.get("v")
    if f == "id":
        v = str(v or "").strip()
        need(v, "A machine needs a name.")
        need(len(v) <= 60, "Machine names can be up to 60 characters.")
        if v == m.name:
            return
        need(not Machine.objects.filter(name=v).exists(), f"{v} already exists.")
        old = m.name
        m.name = v
        m.save()
        rename_machine_records(old, v)
        audit(ctx, f"Renamed machine {old} to {v}")
        return
    if f == "code":
        m.code = str(v or "").strip().upper()
        need(len(m.code) <= 12, "Process codes can be up to 12 characters.")
    elif f == "tag":   # this machine's tag in another system (Admin › Machines, one column per system)
        sysname = str(p.get("sys") or "")
        need(sysname in tag_systems(), "Unknown system.")
        tag = str(v or "").strip()
        need(len(tag) <= 60, "Tags can be up to 60 characters.")
        tags = dict(m.tags or {})
        if tag:
            tags[sysname] = tag
        else:
            tags.pop(sysname, None)
        m.tags = tags
    elif f == "rated":
        need(float(v or 0) > 0, "Rated speed must be above 0.")
        m.ppm = float(v)
    elif f == "unit":
        from plant import units
        need(v in units.UNITS, "Pick pleats per minute, linear mm per second or parts per minute.")
        m.speed_unit = v
    elif f == "mmpp":
        try:
            n = float(v) if str(v or "").strip() else None
        except (TypeError, ValueError):
            raise Need("Type the mm per part as a number, or leave it blank.")
        need(n is None or 0 < n < 100000, "mm per part must be above 0.")
        m.mm_per_part = n
    elif f == "color":
        need(re.match(r"^#[0-9a-fA-F]{6}$", str(v or "")), "Pick a color.")
        m.color = v
    elif f == "active":
        need(v or not busy, f"A shift is running on {m.name}. End it first.")
        m.active = bool(v)
    elif f == "feed.type":
        need(v in ("demo", "http", "push", "influx", "db", "none"), "Unknown feed type.")
        m.feed_type = v
        if v == "db":
            m.feed_src = {"db": "machines", "maxAge": 3, **(m.feed_src or {})}
        if v == "influx" and not m.feed_query:
            from . import influx
            m.feed_query = influx.default_query(m.name, influx.config()["version"])
    elif f == "feed.url":
        url = str(v or "").strip()
        if url:
            try:
                url = netsafety.check_url(url, f"The machine data address for {m.name}")
            except netsafety.NotPrivate as e:
                raise Need(str(e))
        need(len(url) <= 300, "That address is too long.")
        m.feed_url = url
    elif f == "feed.query":
        from . import influx
        q = str(v or "").strip()
        if q:
            try:
                influx.check_query(q, influx.config()["version"])
            except influx.InfluxError as e:
                raise Need(str(e))
        m.feed_query = q
    elif f == "feed.poll":
        m.feed_poll = max(2, int(float(v or 10)))
    elif f == "feed.ppmField":
        m.feed_ppm_field = str(v or "ppm").strip() or "ppm"
    elif f == "feed.countField":
        m.feed_count_field = str(v or "").strip()[:80]
        ShiftRun.objects.filter(machine=m, active=True).update(acc=0.0, last_count=None)
    elif f == "countKind":
        need(v in ("total", "minute"), "Pick what the counter value is.")
        m.count_kind = v
        # the running log starts its counting afresh (its carried fraction was pleats, or a total's last value)
        ShiftRun.objects.filter(machine=m, active=True).update(acc=0.0, last_count=None)
    elif f == "countFromSpeed":
        m.count_from_speed = bool(v) and str(v).lower() not in ("0", "false", "off")
    elif f == "feed.recipeField":
        m.feed_recipe_field = str(v or "").strip()[:80]
    elif f.startswith(("feed.src.", "uptime.", "err.")):
        _set_source(m, f, v)
    else:
        raise Need("Unknown field.")
    m.save()
    LineState.objects.filter(machine=m).update(feed={})
    audit(ctx, f"{m.name} {f} set to {m.feed_url or '(blank)' if f == 'feed.url' else '(query changed)' if f == 'feed.query' else json.dumps(v)}")
    if f in ("rated", "active", "unit", "mmpp"):
        refresh_schedule("a machine change")


@cmd("lineDel", "machines.edit")
def line_del(p, ctx):
    m = line_of(p.get("id"))
    need(m, "Machine not found.")
    need(not active_run(m), f"A shift is running on {m.name}. End it first.")
    name = m.name
    m.delete()
    audit(ctx, f"Removed machine {name}")
    refresh_schedule("removing a machine")


def _shift(i):
    sh = list(Shift.objects.all())
    need(0 <= int(i) < len(sh), "Shift not found.")
    return sh[int(i)]


@cmd("shiftAdd", "lists.edit")
def shift_add(p, ctx):
    from django.utils import timezone as _tz
    s = Shift.objects.create(name=f"Shift {Shift.objects.count() + 1}", start="23:00", end="06:00", days=[1, 2, 3, 4, 5], sort=Shift.objects.count(),
                             created_on=_tz.localdate())   # not worked on the days before it was added
    for m in Machine.objects.all():
        m.shifts.add(s)
    audit(ctx, "Added a shift")


@cmd("shiftSet", "lists.edit")
def shift_set(p, ctx):
    s = _shift(p.get("s"))
    f, v = p.get("f"), str(p.get("v") or "").strip()
    need(f in ("name", "start", "end", "day"), "Unknown field.")
    if f == "day":   # tick or untick one weekday (0 = Sunday)
        d = int(p.get("d", -1))
        need(0 <= d <= 6, "Pick a day.")
        days = set(s.days or [])
        days = days - {d} if d in days else days | {d}
        s.days = sorted(days)
        s.save()
        audit(ctx, f"{s.name} runs {day_names(s.days) or 'no days'}")
        refresh_schedule("a shift change")
        return
    need(v, "Cannot be blank.")
    if f != "name":
        need(TIME_RE.match(v), "Use a time like 07:00.")
    old = getattr(s, f)
    setattr(s, f, v)
    s.save()
    audit(ctx, f"{s.name} {f} {old} → {v}")
    if f != "name":
        refresh_schedule("a shift change")


@cmd("shiftDel", "lists.edit")
def shift_del(p, ctx):
    need(Shift.objects.count() > 1, "Keep at least one shift.")
    s = _shift(p.get("s"))
    name = s.name
    from django.utils import timezone as _tz
    s.retired_on = _tz.localdate()   # retired, not deleted: the days before still ran it (plant/schedule.py)
    s.save()
    audit(ctx, f"Removed {name}")
    refresh_schedule("a shift change")


DAY_NAMES = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]


def day_names(days):
    return ", ".join(DAY_NAMES[d] for d in [1, 2, 3, 4, 5, 6, 0] if d in (days or []))


def _variant(p):
    from plant.models import ShiftVariant
    v = ShiftVariant.objects.filter(pk=p.get("v_id"), shift__retired_on__isnull=True).select_related("shift").first()
    need(v, "Seasonal variant not found.")
    return v


def _date(v, what):
    from datetime import date as _date
    try:
        return _date.fromisoformat(str(v or "").strip())
    except ValueError:
        raise Need(f"Pick the {what} date.")


@cmd("varAdd", "lists.edit")
def var_add(p, ctx):
    """Add a seasonal variant: a copy of the shift (times, days, breaks) for a date range, changed there without
    touching the main schedule."""
    from datetime import date as _date

    from django.utils import timezone as _tz

    from plant.models import ShiftVariant
    s = _shift(p.get("s"))
    t = _tz.localdate()
    nxt = _date(t.year + (t.month == 12), t.month % 12 + 1, 1)   # next month, by default
    end = _date(nxt.year + (nxt.month == 12), nxt.month % 12 + 1, 1) - timedelta(days=1)
    v = ShiftVariant.objects.create(shift=s, name=f"{s.name} · {nxt.strftime('%B')}", date_from=nxt, date_to=end, start=s.start, end=s.end,
                                    days=list(s.days or []), breaks=[{"label": b.label, "start": b.start, "end": b.end} for b in s.breaks.all()])
    audit(ctx, f"Added seasonal variant {v.name} ({v.date_from:%m/%d/%Y}–{v.date_to:%m/%d/%Y})")
    refresh_schedule("a shift change")


@cmd("varSet", "lists.edit")
def var_set(p, ctx):
    from plant.util import hm
    v = _variant(p)
    f, val = p.get("f"), str(p.get("v") or "").strip()
    if f == "name":
        need(val, "Cannot be blank.")
        v.name = val[:60]
    elif f in ("start", "end"):
        need(TIME_RE.match(val), "Use a time like 07:00.")
        setattr(v, f, val)
    elif f in ("from", "to"):
        d = _date(val, "start" if f == "from" else "end")
        if f == "from":
            v.date_from = d
        else:
            v.date_to = d
        need(v.date_from <= v.date_to, "The end date is before the start date.")
    elif f == "day":
        d = int(p.get("d", -1))
        need(0 <= d <= 6, "Pick a day.")
        days = set(v.days or [])
        v.days = sorted(days - {d} if d in days else days | {d})
    elif f in ("bname", "bstart", "bmins"):
        brs = list(v.breaks or [])
        i = int(p.get("b", -1))
        need(0 <= i < len(brs), "Break not found.")
        b = dict(brs[i])
        if f == "bname":
            need(val, "Cannot be blank.")
            b["label"] = val[:60]
        elif f == "bstart":
            need(TIME_RE.match(val), "Use a time like 11:30.")
            ln = (hm(b["end"]) - hm(b["start"])) % 1440
            b["start"], b["end"] = val, _mins_to_hm(hm(val) + ln)
        else:
            b["end"] = _mins_to_hm(hm(b["start"]) + max(1, int(float(val or 0))))
        brs[i] = b
        v.breaks = brs
    else:
        raise Need("Unknown field.")
    v.save()
    audit(ctx, f"Seasonal variant {v.name}: {f} set to {val or p.get('d')}")
    refresh_schedule("a shift change")


@cmd("varBreak", "lists.edit")
def var_break(p, ctx):
    """Add (kind: lunch / startup / shutdown / break) or remove (del: index) a break in a seasonal variant."""
    from plant.util import hm
    v = _variant(p)
    brs = list(v.breaks or [])
    if p.get("del") not in (None, ""):
        i = int(p["del"])
        need(0 <= i < len(brs), "Break not found.")
        gone = brs.pop(i)
        msg = f"Removed {gone.get('label')} from {v.name}"
    else:
        kind = p.get("kind") or "break"
        s0, length = hm(v.start), (hm(v.end) - hm(v.start)) % 1440 or 1440
        if kind == "lunch":
            need(not any("lunch" in (b.get("label") or "").lower() for b in brs), f"{v.name} already has a lunch: change its time there.")
            st, mins, label = s0 + max(0, (length - 30) // 2) // 15 * 15, 30, "Lunch"
        elif kind == "startup":
            st, mins, label = s0, 15, "Start-up"
        elif kind == "shutdown":
            st, mins, label = s0 + length - 15, 15, "Shut-down"
        else:
            st, mins, label = s0 + 120, 10, "Break"
        brs.append({"label": label, "start": _mins_to_hm(st), "end": _mins_to_hm(st + mins)})
        brs.sort(key=lambda b: (hm(b["start"]) - s0) % 1440)
        msg = f"Added {label} to {v.name}"
    v.breaks = brs
    v.save()
    audit(ctx, msg)
    refresh_schedule("a break change")


@cmd("varDel", "lists.edit")
def var_del(p, ctx):
    v = _variant(p)
    name = v.name
    v.delete()
    audit(ctx, f"Removed seasonal variant {name}")
    refresh_schedule("a shift change")


def _mins_to_hm(mins):
    mins %= 1440
    return f"{mins // 60:02d}:{mins % 60:02d}"


@cmd("breakAdd", "lists.edit")
def break_add(p, ctx):
    """Add a break, a lunch, or an authorized downtime (start-up at the shift's start, shut-down just before its end,
    e.g. cleaning the machines out): all of them are planned time, so a stop in them isn't downtime."""
    from plant.util import hm
    s = _shift(p.get("s"))
    kind = p.get("kind") or "break"
    s0, length = hm(s.start), (hm(s.end) - hm(s.start)) % 1440 or 1440
    if kind == "lunch":
        need(not any("lunch" in (b.label or "").lower() for b in s.breaks.all()), f"{s.name} already has a lunch: change its time there.")
        st, mins, label = s0 + max(0, (length - 30) // 2) // 15 * 15, 30, "Lunch"
    elif kind == "startup":
        st, mins, label = s0, 15, "Start-up"
    elif kind == "shutdown":
        st, mins, label = s0 + length - 15, 15, "Shut-down"
    else:
        st, mins, label = s0 + 120, 10, "Break"
    ShiftBreak.objects.create(shift=s, label=label, start=_mins_to_hm(st), end=_mins_to_hm(st + mins))
    audit(ctx, f"Added {label} to {s.name}")
    refresh_schedule("a break change")


@cmd("breakSet", "lists.edit")
def break_set(p, ctx):
    from plant.util import hm
    s = _shift(p.get("s"))
    brs = list(s.breaks.all())
    need(0 <= int(p.get("b", -1)) < len(brs), "Break not found.")
    b = brs[int(p["b"])]
    f, v = p.get("f"), p.get("v")
    if f == "mins":
        b.end = _mins_to_hm(hm(b.start) + max(1, int(float(v or 0))))
    elif f == "start":
        v = str(v or "").strip()
        need(TIME_RE.match(v), "Use a time like 11:30.")
        ln = (hm(b.end) - hm(b.start)) % 1440
        b.start, b.end = v, _mins_to_hm(hm(v) + ln)
    elif f == "name":
        v = str(v or "").strip()
        need(v, "Cannot be blank.")
        b.label = v
    else:
        raise Need("Unknown field.")
    b.save()
    audit(ctx, f"{s.name}: {b.label} {f} set to {v}")
    refresh_schedule("a break change")


@cmd("breakDel", "lists.edit")
def break_del(p, ctx):
    s = _shift(p.get("s"))
    brs = list(s.breaks.all())
    need(0 <= int(p.get("b", -1)) < len(brs), "Break not found.")
    b = brs[int(p["b"])]
    b.delete()
    audit(ctx, f"Removed {b.label} from {s.name}")
    refresh_schedule("a break change")


@cmd("partAdd", "quality.tolerances")
def part_add(p, ctx):
    k = part_key(p.get("k"))
    need(k, "Type a part number.")
    need(not PartSpec.objects.filter(key=k).exists(), f"{k} is already listed.")
    g = spec_for(k)
    PartSpec.objects.create(key=k, pleats=g["pleats"], hand=["pleats"] if g["pleats"] else [])   # the cost sheet's pleat count
    audit(ctx, f"Added part {k}")
    refresh_part(k, force=True)   # the asset database's drawing, when it has one
    return {"msg": f"{k} added. Its specs come from the asset database when it has the part; type in what it doesn't have."}


@cmd("partSet", "quality.tolerances")
def part_set(p, ctx):
    ps = PartSpec.objects.filter(key=p.get("k")).first()
    need(ps, "Part not found.")
    f, v = p.get("f"), p.get("v")
    need(f in ("pleats", "len", "wid", "ph", "sb", "tol", "rev", "media"), "Unknown field.")
    if f in ("rev", "media"):
        v = str(v or "").strip()
    elif str(v or "").strip() == "":
        v = None   # not known
    else:
        try:
            v = float(v)
        except (TypeError, ValueError):
            v = 0
        need(v > 0, "Enter a number above 0, or leave it blank.")
    setattr(ps, f, v)
    ps.hand = sorted(set(ps.hand or []) | {f} if v not in (None, "") else set(ps.hand or []) - {f})
    ps.save()
    audit(ctx, f"{ps.key} {f} set to {v}")


SPEC_LABEL = dict(zip(SPEC_NUMS, ("pleats", "length", "width", "pleat height", "side band", "tolerance")))


@cmd("partsSave", "quality.tolerances")
def parts_save(p, ctx):
    """Quality › Parts & specs: the whole table at once. rows: [{k, pleats, len, wid, ph, sb, tol, rev, media}]; only
    the parts that changed are saved."""
    rows = p.get("rows") if isinstance(p.get("rows"), list) else []
    changed = []
    for r in rows[:2000]:
        ps = PartSpec.objects.filter(key=str(r.get("k") or "")).first()
        if not ps:
            continue
        new = {}
        for f in SPEC_NUMS:
            if str(r.get(f) if r.get(f) is not None else "").strip() == "":
                new[f] = None   # not known: blank
                continue
            v = to_number(r.get(f))
            need(v is not None and v > 0, f"{ps.key}: enter a number above 0 for {SPEC_LABEL[f]}, or leave it blank.")
            new[f] = v
        new["rev"] = str(r.get("rev") or "").strip()[:20] or ps.rev
        new["media"] = str(r.get("media") or "").strip()[:80]
        from . import qc
        ext = dict(ps.extra or {})
        for x in qc.features():   # measurements added in Quality › Tolerances
            k = x["key"]
            if k not in r:
                continue
            if str(r.get(k) if r.get(k) is not None else "").strip() == "":
                new[k] = None
            else:
                v = to_number(r.get(k))
                need(v is not None and v > 0, f"{ps.key}: enter a number above 0 for {x['label'].lower()}, or leave it blank.")
                new[k] = v
        diff = [f for f, v in new.items() if (ext.get(f) if f.startswith("x") else getattr(ps, f)) != v]
        if diff:
            for f, v in new.items():
                if f.startswith("x"):
                    if v is None:
                        ext.pop(f, None)
                    else:
                        ext[f] = v
                else:
                    setattr(ps, f, v)
            ps.extra = ext
            # typed by hand: kept when the asset database doesn't have it (blanked: not known any more)
            ps.hand = sorted((set(ps.hand or []) | {f for f in diff if new[f] not in (None, "")}) - {f for f in diff if new[f] in (None, "")})
            ps.save()
            changed.append(f"{ps.key} ({', '.join(diff)})")
    if changed:
        audit(ctx, "Parts & specs changed: " + "; ".join(changed)[:900])
    return {"msg": f"Saved {len(changed)} part{'s' if len(changed) != 1 else ''}." if changed else "Nothing changed."}


@cmd("partsImport", "quality.tolerances")
def parts_import(p, ctx):
    """Quality › Parts & specs: part numbers pasted in (one per line, or separated by commas, spaces or tabs), each
    read from the asset database (Part specs and Drawing file in the Connector builder) into Parts & specs."""
    raw = p.get("parts")
    words = re.split(r"[\s,;]+", " ".join(raw) if isinstance(raw, list) else str(raw or ""))
    keys = list(dict.fromkeys(k for k in (part_key(w) for w in words) if k))
    need(keys, "Paste the part numbers to import.")
    need(len(keys) <= 500, f"That's {len(keys)} parts: import 500 or fewer at a time.")
    lib = specs_from_library()
    if not lib:
        need(SavedQuery.objects.filter(name__in=("part_spec", "part_drawing")).exists(),
             "Wire Part specs (and Drawing file) to the asset database or the 3D viewer part library first (Admin › Connector builder).")
        need(integrations.query_ready("part_spec", "part_drawing"), "The asset database isn't set up yet (Admin › Connections).")
    src = "the 3D filter library" if lib else "the asset database"
    done, missing, failed = [], [], []
    for k in keys:
        try:
            msg = pull_drawing(k, ctx) or ""
        except Exception as e:  # noqa: BLE001 - one part's trouble doesn't stop the rest
            failed.append(f"{k} ({str(e)[:80]})")
            continue
        loaded = "loaded from the 3D filter library" in msg if lib else (msg.startswith("Drawing rev") and "loaded" in msg)
        (done if loaded else missing).append(k)
    audit(ctx, f"Parts imported from {src}: {len(done)} of {len(keys)}" + (f"; not found: {', '.join(missing)[:400]}" if missing else ""))
    out = f"Imported {len(done)} of {len(keys)} part{'s' if len(keys) != 1 else ''}."
    if missing:
        out += f" No dimensions in {src} for: {', '.join(missing[:30])}{'…' if len(missing) > 30 else ''}."
    if failed:
        out += f" Couldn't read: {', '.join(failed[:5])}."
    return {"msg": out, "data": {"done": done, "missing": missing, "failed": failed}}


@cmd("partsRefresh", "quality.tolerances")
def parts_refresh(p, ctx):
    """Quality › Parts & specs › Refresh: connect to the asset database again and re-read every part listed (and every
    part an open MO runs), so the dimensions, rev and drawing link are the database's latest."""
    lib = specs_from_library()
    need(lib or integrations.assets_ready() or integrations.query_ready("part_spec", "part_drawing"), "The asset database isn't set up yet (Admin › Connections).")
    from django.core.cache import cache
    from django.db import connections
    for alias in ("assets",):   # a fresh connection: settings or the server may have changed
        if alias in connections.databases:
            try:
                connections[alias].close()
            except Exception:  # noqa: BLE001
                pass
    keys = list(PartSpec.objects.values_list("key", flat=True))
    keys += [part_key(x) for x in MO.objects.filter(status="OPEN").values_list("part", flat=True)]
    keys = list(dict.fromkeys(k for k in keys if k))[:2000]
    r = parts_import({"parts": keys}, ctx) if keys else {"msg": "No parts to refresh.", "data": {}}
    for k in keys:
        cache.delete("spec-fresh:" + k)
    if not lib:
        integrations.set_conn("assets", not (r.get("data") or {}).get("failed"), f"Refreshed {len(keys)} parts")
    return {"msg": ("Refreshed from the 3D filter library. " if lib else "Refreshed from the asset database. ") + r["msg"], "data": r.get("data")}


@cmd("assetUnitsSet", "quality.tolerances")
def asset_units_set(p, ctx):
    """Which dimensions the asset database keeps in millimetres: converted to inches as they're read."""
    from . import qc
    units = {f: "mm" for f in ("len", "wid", "ph", "sb", "tol", *(x["key"] for x in qc.features())) if p.get(f) == "mm"}
    st = settings_obj()
    st.config = {**st.config, "assetUnits": units}
    st.save(update_fields=["config"])
    audit(ctx, "Asset database units: " + (", ".join(f"{f} in mm" for f in units) or "all inches"))
    return {"msg": "Units saved. Parts read from the asset database from now on are converted; use Import again to re-read parts already on file."}


@cmd("partDel", "quality.tolerances")
def part_del(p, ctx):
    ps = PartSpec.objects.filter(key=p.get("k")).first()
    need(ps, "Part not found.")
    ps.delete()
    audit(ctx, f"Removed part {p['k']}")
    return {"msg": f"{p['k']} removed. Open MOs for it use the cost sheet pleat count and estimated specs until it is added back."}


@cmd("ruleSet", "lists.edit")
def rule_set(p, ctx):
    st = settings_obj()
    need(p.get("k") in st.config["rules"], "Unknown rule.")
    try:
        v = max(0, float(p.get("v")))
    except (TypeError, ValueError):
        v = 0
    st.config["rules"][p["k"]] = int(v) if v == int(v) else v
    st.save(update_fields=["config"])
    audit(ctx, f"Rule {p['k']} set to {v:g}")


SETTINGS = {"autoQC": "b", "dimsMm": "b", "qcEvery": "n", "s2kUrl": "s", "s2kSource": "s", "s2kEvery": "n", "peopleUrl": "s", "peopleEvery": "n", "assetsEvery": "n", "influxEvery": "n", "webhook": "s", "useDb": "b", "specsFrom": "s",
            "grafana.on": "b", "grafana.url": "s", "grafana.uid": "s", "grafana.slug": "s", "grafana.org": "n", "grafana.ppm": "n",
            "grafana.uptime": "n", "grafana.count": "n", "grafana.refresh": "s", "grafana.lineVar": "s",
            "paycom.auto": "b", "paycom.every": "n", "paycom.dept": "s", "paycom.position": "s", "paycom.positionExact": "b", "paycom.pinFrom": "s",
            "kiosk.layout": "s", "kiosk.range": "s", "kiosk.cols": "n", "kiosk.rotate": "n", "kiosk.panels": "j",
            "grafana.report": "j", "liveUpdates": "b"}


LEAD_SETTINGS = {"autoQC", "qcEvery", "dimsMm"}   # floor settings (day-to-day lists); the rest are connection settings


@cmd("settingSet", "user")
def setting_set(p, ctx):
    k = p.get("k")
    t = SETTINGS.get(k)
    need(t, "Unknown setting.")
    need(perms.can(ctx.user, "lists.edit" if k in LEAD_SETTINGS else "connections.edit"),
         f"{ctx.user.name} doesn't have permission to change this setting (Admin › Permissions).")
    v = p.get("v")
    if t == "b":
        v = bool(v)
    elif t == "n":
        try:
            v = max(0, float(v))
        except (TypeError, ValueError):
            v = 0
        v = int(v) if v == int(v) else v
    elif t == "j":
        need(isinstance(v, list), "Expected a list.")
    else:
        v = str("" if v is None else v).strip()
    if k == "specsFrom":
        need(v in ("3d", "db"), "Filter dimensions come from the 3D filter library or the asset database.")
    if k == "dimsMm":
        from .qc import mm_reset
        mm_reset()
    if k == "qcEvery":
        v = max(5, v or 30)
        if v != settings_obj().settings.get("qcEvery"):
            notify(f"QC checks are now every {v:g} minutes ({ctx.by})", "qc", go="qc-log")
    if k == "paycom.every":
        v = max(15, v or 60)
    if k in ("s2kEvery", "peopleEvery", "assetsEvery", "influxEvery"):
        need(v is not None and 0 <= v <= 24 * 60, "Enter a number of minutes from 0 to 1440.")
        v = round(v)
    if k == "influxEvery":
        v = max(1, v)
    if k in ("s2kUrl", "peopleUrl", "webhook", "grafana.url") and v:
        try:
            v = netsafety.check_url(v, {"s2kUrl": "The S2K address", "peopleUrl": "The people list address", "webhook": "The webhook address",
                                        "grafana.url": "The Grafana address"}[k])
        except netsafety.NotPrivate as e:
            raise Need(str(e))
    if k == "s2kSource":
        need(v in ("url", "db", "api"), "Unknown S2K source.")
    if k == "paycom.pinFrom":
        need(v in ("code", "badge", "none"), "Unknown PIN source.")
    if k == "kiosk.layout":
        need(v in ("panels", "dashboard"), "Unknown layout.")
    st = settings_obj()
    o = st.settings
    parts = k.split(".")
    for part in parts[:-1]:
        o = o[part]
    o[parts[-1]] = v
    conn_key = {"s2kUrl": "s2k", "s2kSource": "s2k", "peopleUrl": "people", "webhook": "webhook"}.get(k) or ("grafana" if k.startswith("grafana.") else "paycom" if k.startswith("paycom.") else None)
    if conn_key:
        st.conn.pop(conn_key, None)
    st.save(update_fields=["settings", "conn"])
    audit(ctx, f"Setting {k} set to {'(blank)' if v == '' else v}")


# ------------------------------------------------------------------ connections added after installation
def _db_fields(group, f):
    """The fields typed on the Admin page for a database; a blank password keeps the saved one."""
    from plant import liveconfig
    from plant.envfile import read_env
    prefix, what = liveconfig.DB_GROUPS[group]
    saved = read_env(liveconfig.env_path())
    f = f if isinstance(f, dict) else {}
    out = {"host": str(f.get("host") or "").strip(), "port": str(f.get("port") or "3306").strip(), "name": str(f.get("name") or "").strip(),
           "user": str(f.get("user") or "").strip(), "password": str(f.get("password") or ""), "internet": f.get("internet") in (True, "1", "on", "true"),
           "kind": str(f.get("kind") or "auto") if str(f.get("kind") or "auto") in ("auto", "mysql", "mssql", "postgres") else "auto"}
    if not out["password"] and saved.get(f"{prefix}_HOST"):
        out["password"] = saved.get(f"{prefix}_PASSWORD", "")
    need("\n" not in out["password"] and "\r" not in out["password"] and '"' not in out["password"],
         "That password has a character the settings file can't hold (a line break or a double quote).")
    return prefix, what, out


def _records_db():
    from django.db import connections
    db = connections.settings.get("default", {})
    return (db.get("HOST", ""), str(db.get("PORT", "")), str(db.get("NAME", ""))) if "mysql" in db.get("ENGINE", "") else None


def _db_bad(group, f):
    """Why this database login can never be used (it isn't saved); None if it can be saved."""
    from plant.dbcheck import precheck
    _, what, v = _db_fields(group, f)
    return precheck(v["host"], v["port"], v["name"], v["user"], what, records=_records_db(), internet=v["internet"])


def _db_test(group, f):
    from plant.dbcheck import test_read_only
    prefix, what, v = _db_fields(group, f)
    return prefix, what, v, test_read_only(v["host"], v["port"], v["name"], v["user"], v["password"], what, records=_records_db(), internet=v["internet"],
                                           kind=v["kind"])


@cmd("connInfo", "connections.edit")
def conn_info(p, ctx):
    from plant import liveconfig
    return {"data": liveconfig.info()}


def _influx_fields(f):
    """The InfluxDB settings typed on the Admin page; a blank token or password keeps the saved one."""
    from plant import liveconfig
    from plant.envfile import read_env
    from plant.liveconfig import TEXT_RE

    from . import influx
    saved = read_env(liveconfig.env_path())
    f = f if isinstance(f, dict) else {}
    c = {"url": str(f.get("url") or "").strip().rstrip("/"), "version": "1" if str(f.get("version")) == "1" else "2",
         "org": str(f.get("org") or "").strip(), "token": str(f.get("token") or "").strip(), "user": str(f.get("user") or "").strip(),
         "db": str(f.get("db") or "").strip(), "out": str(f.get("out") or "").strip()}
    need(c["url"], "Type the InfluxDB address, for example http://192.168.100.40:8086.")
    try:
        c["url"] = netsafety.check_url(c["url"], "The InfluxDB address").rstrip("/")
    except netsafety.NotPrivate as e:
        raise Need(str(e))
    if not c["token"] and saved.get("INFLUX_URL"):
        c["token"] = saved.get("INFLUX_TOKEN", "")
    for k, label in (("org", "organization"), ("token", "token"), ("user", "user name"), ("db", "database")):
        need(not c[k] or TEXT_RE.match(c[k]), f"That {label} has a character the settings file can't hold.")
    need(not c["out"] or influx.NAME_RE.match(c["out"]), "Use letters, numbers, _ - . or / for the bucket the suite writes to.")
    if c["version"] == "2":
        need(c["org"], "Type the InfluxDB organization (name or ID).")
        need(c["token"], "Paste an InfluxDB API token.")
    return c


@cmd("connTest", "connections.edit")
def conn_test(p, ctx):
    group = p.get("group")
    if group == "influx":
        from . import influx
        try:
            r = influx.test(_influx_fields(p.get("fields")))
        except influx.InfluxError as e:
            r = {"ok": False, "msg": str(e)}
        return {"data": r}
    need(group in ("assets", "s2k", "machines"), "Unknown connection.")
    *_, r = _db_test(group, p.get("fields"))
    return {"data": r}


@cmd("connSave", "connections.edit")
def conn_save(p, ctx):
    from plant import liveconfig
    from plant.liveconfig import TEXT_RE
    group, f = p.get("group"), p.get("fields") if isinstance(p.get("fields"), dict) else {}
    if group in ("assets", "s2k", "machines"):
        # saved even when the server doesn't answer yet (it can be fixed on the database side and tested later);
        # only a login that could never be used is refused
        prefix, what, v = _db_fields(group, f)
        need(not _db_bad(group, f), _db_bad(group, f))
        _, _, _, r = _db_test(group, f)
        from plant.dbkinds import KINDS
        kind = r.get("kind") or (v["kind"] if v["kind"] in KINDS else "mysql")
        liveconfig.save({f"{prefix}_HOST": v["host"], f"{prefix}_PORT": v["port"], f"{prefix}_NAME": v["name"],
                         f"{prefix}_USER": v["user"], f"{prefix}_PASSWORD": v["password"], f"{prefix}_INTERNET": "1" if v["internet"] else None,
                         f"{prefix}_KIND": kind})
        integrations.set_conn(group, r["ok"], f"{r.get('tables', 0)} tables (read-only)" if r["ok"] else r["msg"])
        audit(ctx, f"{what} connection set to {v['name']} on {v['host']}:{v['port']} as {v['user']} ({KINDS[kind]['label']})"
                   + (" (outside the plant network, allowed by this login)" if v["internet"] else "") + ("" if r["ok"] else " — not connecting yet"))
        if not r["ok"]:
            return {"msg": f"{what} saved, but it isn't connecting yet: {r['msg']}", "data": {**liveconfig.info(), "warn": True}}
        return {"msg": f"{what} saved. {r['msg']}" + (" Note: this login is allowed to change data; a read-only login is safer." if r.get("writable") else ""),
                "data": liveconfig.info()}
    if group == "s2kapi":
        from urllib.parse import urlsplit
        url = str(f.get("url") or "").strip()
        u = urlsplit(url)
        need(u.scheme == "https" and u.hostname and not (u.username or u.password) and len(url) <= 500,
             "Type the S2K API address, starting with https:// (e.g. https://api.aps.dev/datalake/api/open-mos/).")
        comp, loc = str(f.get("company") or "").strip(), str(f.get("location") or "").strip()
        need(re.fullmatch(r"[A-Za-z0-9_-]{1,20}", comp), "Type the company (e.g. 1).")
        need(re.fullmatch(r"[A-Za-z0-9_-]{1,20}", loc), "Type the location (e.g. 07).")
        token = str(f.get("token") or "").strip()
        saved = liveconfig.info()["s2kapi"]
        need(token or saved["hasToken"], "Paste the S2K API token.")
        need(not token or TEXT_RE.match(token), "That token has a character the settings file can't hold.")
        base = url.split("?")[0]
        liveconfig.save({"S2K_API_URL": base, "S2K_API_COMPANY": comp, "S2K_API_LOCATION": loc, **({"S2K_API_TOKEN": token} if token else {})})
        audit(ctx, f"S2K API set to {base} (company {comp}, location {loc})" + (", new token" if token else ""))
        return {"msg": "S2K API saved. Test it to see the open MOs it sends.", "data": liveconfig.info()}
    if group == "paycom":
        sid = str(f.get("sid") or "").strip()
        token = str(f.get("token") or "")
        saved = liveconfig.info()["paycom"]
        need(TEXT_RE.match(sid), "Type the Paycom SID.")
        need(token or saved["hasToken"], "Type the Paycom API token.")
        need(not token or TEXT_RE.match(token), "That token has a character the settings file can't hold.")
        liveconfig.save({"PAYCOM_SID": sid, **({"PAYCOM_TOKEN": token} if token else {})})
        audit(ctx, "Paycom login changed")
        return {"msg": "Paycom login saved. Use Test on the Paycom row to check it.", "data": liveconfig.info()}
    if group == "grafana":
        tok = str(f.get("token") or "").strip()
        need(re.match(r"^[A-Za-z0-9_=.-]{20,300}$", tok), "Paste the Grafana service account token (it starts with glsa_).")
        liveconfig.save({"GRAFANA_TOKEN": tok})
        audit(ctx, "Grafana token changed")
        return {"msg": "Grafana token saved. Reports can now show Grafana panels.", "data": liveconfig.info()}
    if group == "influx":
        from . import influx
        c = _influx_fields(f)
        try:
            r = {"ok": True, "msg": influx.test(c)["msg"]}
        except influx.InfluxError as e:
            r = {"ok": False, "msg": str(e)}
        liveconfig.save({"INFLUX_URL": c["url"], "INFLUX_VERSION": c["version"], "INFLUX_ORG": c["org"], "INFLUX_TOKEN": c["token"],
                         "INFLUX_USER": c["user"], "INFLUX_DB": c["db"], "INFLUX_WRITE_BUCKET": c["out"]})
        integrations.set_conn("influx", r["ok"], r["msg"])
        PlantSettings.bump()
        st = settings_obj()
        if (st.conn.get("influxOut") or {}).get("bucket") != c["out"]:
            st.conn["influxOut"] = {"bucket": c["out"]}  # a new bucket starts from the last 7 days again
            st.save(update_fields=["conn"])
        audit(ctx, f"InfluxDB connection set to {c['url']}" + (f", writing suite records to {c['out']}" if c["out"] else "")
                   + ("" if r["ok"] else " — not connecting yet"))
        if not r["ok"]:
            return {"msg": f"InfluxDB saved, but it isn't connecting yet: {r['msg']}", "data": {**liveconfig.info(), "warn": True}}
        return {"msg": f"InfluxDB saved. {r['msg']}." + (f" Suite records will be copied to {c['out']} every minute." if c["out"] else ""),
                "data": liveconfig.info()}
    if group == "github":
        from plant import ghupdates
        repo = str(f.get("repo") or "").strip() or ghupdates.DEFAULT_REPO
        token = str(f.get("token") or "").strip()
        saved = liveconfig.info()["github"]
        need(ghupdates.REPO_RE.match(repo), "The repository should look like owner/name, e.g. phazercil/Production-Suite.")
        need(token or saved["hasToken"], "Paste a GitHub token that can read the repository.")
        need(not token or re.match(r"^[A-Za-z0-9_]{20,255}$", token), "That doesn't look like a GitHub token (they start with github_pat_ or ghp_).")
        err = ""
        try:
            ghupdates.check({"repo": repo, "token": token or dj_settings.SUITE.get("GITHUB_UPDATES_TOKEN", ""), "daily": False})
        except ghupdates.GHError as e:
            err = str(e)
        liveconfig.save({"GITHUB_UPDATES_REPO": repo, "GITHUB_UPDATES_CHECK": "1" if f.get("daily") else None, **({"GITHUB_UPDATES_TOKEN": token} if token else {})})
        audit(ctx, f"Updates from GitHub set up ({repo}{', checked daily' if f.get('daily') else ''})" + (" — not working yet" if err else ""))
        if err:
            return {"msg": f"Updates from GitHub saved, but it isn't working yet: {err}", "data": {**liveconfig.info(), "warn": True}}
        return {"msg": "Updates from GitHub saved. The token works.", "data": liveconfig.info()}
    if group == "feed":
        key = str(f.get("key") or "").strip() or liveconfig.new_feed_key()
        need(re.match(r"^[A-Za-z0-9_-]{16,128}$", key), "Use 16 to 128 letters, numbers, - or _ for the feed key.")
        liveconfig.save({"FEED_KEY": key})
        audit(ctx, "Machine feed key changed")
        return {"msg": "Feed key saved. Machines that push readings must send it in the X-Feed-Key header.", "data": liveconfig.info(), "key": key}
    raise Need("Unknown connection.")


@cmd("connRemove", "connections.edit")
def conn_remove(p, ctx):
    from plant import liveconfig
    group = p.get("group")
    keys = {"assets": ["ASSET_DB_HOST", "ASSET_DB_PORT", "ASSET_DB_NAME", "ASSET_DB_USER", "ASSET_DB_PASSWORD", "ASSET_DB_INTERNET", "ASSET_DB_KIND"],
            "s2k": ["S2K_DB_HOST", "S2K_DB_PORT", "S2K_DB_NAME", "S2K_DB_USER", "S2K_DB_PASSWORD", "S2K_DB_INTERNET", "S2K_DB_KIND"],
            "machines": ["MACHINE_DB_HOST", "MACHINE_DB_PORT", "MACHINE_DB_NAME", "MACHINE_DB_USER", "MACHINE_DB_PASSWORD", "MACHINE_DB_INTERNET", "MACHINE_DB_KIND"],
            "paycom": ["PAYCOM_SID", "PAYCOM_TOKEN"], "s2kapi": ["S2K_API_URL", "S2K_API_COMPANY", "S2K_API_LOCATION", "S2K_API_TOKEN"], "feed": ["FEED_KEY"], "grafana": ["GRAFANA_TOKEN"],
            "github": ["GITHUB_UPDATES_REPO", "GITHUB_UPDATES_TOKEN", "GITHUB_UPDATES_CHECK"],
            "influx": ["INFLUX_URL", "INFLUX_VERSION", "INFLUX_ORG", "INFLUX_TOKEN", "INFLUX_USER", "INFLUX_DB", "INFLUX_WRITE_BUCKET"]}.get(group)
    need(keys, "Unknown connection.")
    liveconfig.save({k: None for k in keys})
    st = settings_obj()
    if group in st.conn or (group == "influx" and "influxOut" in st.conn):
        st.conn.pop(group, None)
        if group == "influx":
            st.conn.pop("influxOut", None)
        st.save(update_fields=["conn"])
    audit(ctx, f"Removed the {group} connection")
    return {"msg": "Connection removed.", "data": liveconfig.info()}


# ------------------------------------------------------------------ QC items per stage (Quality › QC checks)
def _qc_list(st, stage):
    from plant.models import STAGES

    from . import qc
    need(stage in dict(STAGES), "Unknown stage.")
    cur = []
    for i in qc.items_for(stage, st.config):
        if i["builtin"]:
            cur.append({"key": i["key"], **({"label": i["label"]} if i.get("std") else {})})
        elif i["type"] == "fv":
            cur.append({k: i[k] for k in ("key", "label", "type", "var", "minus", "plus")})
        else:
            cur.append({k: i[k] for k in ("key", "label", "type", "min", "max")})
    return cur


def _qc_store(st, stage, items, ctx, what):
    cfg = dict(st.config)
    cfg["qcItems"] = {**(cfg.get("qcItems") or {}), stage: items}
    st.config = cfg
    st.save(update_fields=["config"])
    audit(ctx, f"QC checks ({stage}): {what}")
    names = list(Machine.objects.filter(stage=stage, active=True).values_list("name", flat=True))
    if names:
        notify(f"QC check items changed by {ctx.by}: {what}", "qc", lines=names, go="qc-log")


@cmd("qcItemAdd", "quality.tolerances")
def qc_item_add(p, ctx):
    from . import qc
    st = settings_obj()
    stage = p.get("stage")
    items = _qc_list(st, stage)
    key = p.get("key") or ""
    feats = {f["key"]: f for f in qc.features(st.config)}
    if p.get("type") == "fv":   # a value from the filter's 3D library, measured against that filter's own value
        var = str(p.get("var") or "").strip()
        need(var in {n for n, _ in qc.fv_choices()}, "Pick a value from the 3D library.")
        lo, hi = (to_number(p.get(k)) if str(p.get(k) or "").strip() else None for k in ("minus", "plus"))
        need(lo is not None and hi is not None and lo >= 0 and hi >= 0, "Enter how far under and over that value it may measure (mm, 0 or more).")
        label = str(p.get("label") or "").strip()[:60] or var
        n = 1 + max([int(i["key"][1:]) for i in items if i["key"][:1] == "f" and i["key"][1:].isdigit()] + [0])
        items.append({"key": f"f{n}", "label": label, "type": "fv", "var": var, "minus": abs(lo), "plus": abs(hi)})
        what = f"{label} (3D library: {var})"
    elif key in qc.BUILTIN or key in feats:
        need(all(i["key"] != key for i in items), "That item is already on the list.")
        items.append({"key": key})
        what = (qc.BUILTIN.get(key) or feats[key])["label"]
    else:
        label = str(p.get("label") or "").strip()[:60]
        need(label, "Name the check.")
        typ = p.get("type")
        need(typ in qc.TYPES, "Pick what kind of check it is.")
        lo, hi = (to_number(p.get(k)) if str(p.get(k) or "").strip() else None for k in ("min", "max"))
        need(lo is None or hi is None or lo <= hi, "The lowest allowed value is above the highest.")
        n = 1 + max([int(i["key"][1:]) for i in items if i["key"][1:].isdigit()] + [0])
        items.append({"key": f"c{n}", "label": label, "type": typ, "min": lo if typ == "number" else None, "max": hi if typ == "number" else None})
        what = label
    _qc_store(st, stage, items, ctx, f"added {what}")


@cmd("qcItemName", "quality.tolerances")
def qc_item_name(p, ctx):
    """The name operators see for an item on the QC form; blank puts a standard item back to its own name."""
    st = settings_obj()
    stage = p.get("stage")
    items = _qc_list(st, stage)
    i = int(p.get("i")) if str(p.get("i", "")).strip().lstrip("-").isdigit() else -1
    need(0 <= i < len(items), "That item is no longer on the list.")
    name = str(p.get("label") or "").strip()[:60]
    it = items[i]
    if it["key"] in qc_builtin_keys(st):
        if name:
            it["label"] = name
        else:
            it.pop("label", None)
    else:
        need(name, "Give the check a name.")
        it["label"] = name
    _qc_store(st, stage, items, ctx, f"renamed {it['key']} to {name or 'its standard name'}")


def qc_builtin_keys(st):
    from . import qc
    return set(qc.BUILTIN) | {f["key"] for f in qc.features(st.config)}


@cmd("qcItemDel", "quality.tolerances")
def qc_item_del(p, ctx):
    st = settings_obj()
    stage = p.get("stage")
    items = _qc_list(st, stage)
    i = int(p.get("i") or -1)
    need(0 <= i < len(items), "That item is no longer on the list.")
    gone = items.pop(i)
    _qc_store(st, stage, items, ctx, f"removed {gone.get('label') or gone['key']}")


@cmd("qcItemMove", "quality.tolerances")
def qc_item_move(p, ctx):
    st = settings_obj()
    stage = p.get("stage")
    items = _qc_list(st, stage)
    i, d = int(p.get("i") or 0), int(p.get("d") or 0)
    j = i + d
    need(0 <= i < len(items) and 0 <= j < len(items), "Can't move that item further.")
    items[i], items[j] = items[j], items[i]
    _qc_store(st, stage, items, ctx, "reordered")


# ------------------------------------------------------------------ permissions (Admin > Permissions)
def _perm_cfg(st):
    cfg = dict(st.config)
    p = cfg.get("perms") if isinstance(cfg.get("perms"), dict) else {}
    p = {"roles": dict(p.get("roles") or {}), "people": {k: dict(v) for k, v in (p.get("people") or {}).items()}}
    cfg["perms"] = p
    return cfg, p


@cmd("permRole", "permissions.manage")
def perm_role(p, ctx):
    key, role, on = p.get("key"), p.get("role"), bool(p.get("v"))
    need(key in perms.PERMS, "Unknown permission.")
    need(role in dict(perms.ROLES), "Unknown role.")
    need((key, role) not in perms.LOCKED or on, "The Admin role always keeps Manage permissions.")
    st = settings_obj()
    cfg, pc = _perm_cfg(st)
    roles = [r for r, _ in perms.ROLES if (r == role and on) or (r != role and perms.role_has(key, r, cfg["perms"]))]
    pc["roles"][key] = roles
    st.config = cfg
    st.save(update_fields=["config"])
    audit(ctx, f"Permission {perms.PERMS[key]['label']}: {dict(perms.ROLES)[role]} {'allowed' if on else 'not allowed'}")


@cmd("permPerson", "permissions.manage")
def perm_person(p, ctx):
    key, v = p.get("key"), p.get("v") or ""
    u = Person.objects.filter(pk=p.get("id")).first()
    need(u, "Person not found.")
    need(key in perms.PERMS, "Unknown permission.")
    need(v in ("", "allow", "deny"), "Pick allow, deny or follow the role.")
    st = settings_obj()
    cfg, pc = _perm_cfg(st)
    rules = pc["people"].setdefault(str(u.pk), {})
    if v:
        rules[key] = v == "allow"
    else:
        rules.pop(key, None)
    if not rules:
        pc["people"].pop(str(u.pk), None)
    st.config = cfg
    st.save(update_fields=["config"])
    audit(ctx, f"Permission {perms.PERMS[key]['label']} for {u.name}: {'allowed' if v == 'allow' else 'denied' if v == 'deny' else 'follows their role'}")


@cmd("permReset", "permissions.manage")
def perm_reset(p, ctx):
    st = settings_obj()
    cfg = dict(st.config)
    cfg.pop("perms", None)
    st.config = cfg
    st.save(update_fields=["config"])
    audit(ctx, "Permissions reset to the defaults")


# ------------------------------------------------------------------ updates (Admin > Updates)
def _upd():
    from plant import updates
    return updates


def _upd_call(fn, *a):
    up = _upd()
    try:
        fn(*a)
    except up.UpdError as e:
        raise Need(str(e))
    return {"data": up.info()}


@cmd("updInfo", "updates.install")
def upd_info(p, ctx):
    return {"data": _upd().info()}


@cmd("updWhen", "updates.install")
def upd_when(p, ctx):
    r = _upd_call(_upd().schedule, str(p.get("when") or ""), str(p.get("at") or ""), ctx.by)
    audit(ctx, f"Update set to install {p.get('when')} {p.get('at') or ''}".strip())
    return r


@cmd("updCancel", "updates.install")
def upd_cancel(p, ctx):
    r = _upd_call(_upd().cancel, ctx.by)
    audit(ctx, "Waiting update removed")
    return r


@cmd("updGoBack", "updates.install")
def upd_goback(p, ctx):
    r = _upd_call(_upd().request_goback, ctx.by)
    audit(ctx, "Asked to go back to the previous version")
    return {**r, "msg": "Going back to the previous version within a minute. Screens reconnect by themselves."}


@cmd("updFolder", "updates.install")
def upd_folder(p, ctx):
    r = _upd_call(_upd().set_policy, str(p.get("when") or ""))
    audit(ctx, f"Update folder files install: {p.get('when')}")
    return r


# ------------------------------------------------------------------ incoming data sources
def _src_json(x):
    from . import inbound
    return {"id": x.id, "name": x.name, "kind": x.kind, "line": x.line, "mode": x.mode, "url": x.url, "every": x.every,
            "mapping": x.mapping or {}, "enabled": x.enabled, "hasKey": bool(x.key_hash), "lastAt": ms(x.last_at), "lastOk": x.last_ok,
            "lastMsg": x.last_msg, "received": x.received, "sample": x.sample, "fields": inbound.field_paths(x.sample or {})}


@cmd("srcList", "connections.edit")
def src_list(p, ctx):
    from .models import DataSource
    return {"data": [_src_json(x) for x in DataSource.objects.all()]}


@cmd("srcSave", "connections.edit")
def src_save(p, ctx):
    from . import inbound
    from .models import DataSource
    f = p.get("src") if isinstance(p.get("src"), dict) else {}
    x = DataSource.objects.filter(pk=f.get("id")).first() if f.get("id") else DataSource()
    need(x is not None, "That data source no longer exists.")
    name = str(f.get("name") or "").strip()
    need(inbound.NAME_RE.match(name), "Name the source with 2 to 60 letters, numbers, - or _ (it becomes part of its address), for example vision-barbara.")
    need(not DataSource.objects.filter(name__iexact=name).exclude(pk=x.pk).exists(), f"There is already a data source named {name}.")
    kind = f.get("kind") if f.get("kind") in ("qc", "readings") else "qc"
    mode = f.get("mode") if f.get("mode") in ("push", "poll") else "push"
    line = str(f.get("line") or "").strip()
    need(not line or Machine.objects.filter(name=line).exists(), "Pick a line from the list.")
    url = str(f.get("url") or "").strip()
    if mode == "poll":
        need(url, "Type the address to collect the data from.")
        try:
            url = netsafety.check_url(url, "The data source address")
        except netsafety.NotPrivate as e:
            raise Need(str(e))
    try:
        every = max(10, min(86400, int(float(f.get("every") or 60))))
    except (TypeError, ValueError):
        every = 60
    allowed = set(inbound.MEASURES) | {"time", "line", "part", "mo", "passed", "units", "id", "fields"}
    mapping = {}
    for k, v in (f.get("mapping") or {}).items() if isinstance(f.get("mapping"), dict) else []:
        if k not in allowed:
            continue
        if k == "fields":
            mapping[k] = [str(i).strip()[:120] for i in (v if isinstance(v, list) else str(v).split(",")) if str(i).strip()][:50]
        elif str(v or "").strip():
            mapping[k] = str(v).strip()[:120]
    if mapping.get("units") not in (None, "in", "mm"):
        mapping.pop("units")
    new = not x.pk
    x.name, x.kind, x.mode, x.line, x.url, x.every, x.mapping = name, kind, mode, line, url if mode == "poll" else "", every, mapping
    x.enabled = f.get("enabled") is not False
    key = None
    if mode == "push" and not x.key_hash:
        key = inbound.new_key()
        x.key_hash = inbound.key_hash(key)
    x.next_poll = None
    x.save()
    audit(ctx, f"{'Added' if new else 'Changed'} data source {name} ({kind}, {mode})")
    return {"msg": f"Data source {name} saved.", "data": _src_json(x), "key": key}


@cmd("srcNewKey", "connections.edit")
def src_new_key(p, ctx):
    from . import inbound
    from .models import DataSource
    x = DataSource.objects.filter(pk=p.get("id")).first()
    need(x, "That data source no longer exists.")
    key = inbound.new_key()
    x.key_hash = inbound.key_hash(key)
    x.save(update_fields=["key_hash"])
    audit(ctx, f"New key for data source {x.name}")
    return {"msg": "New key made. The old key stops working now.", "key": key, "data": _src_json(x)}


@cmd("srcDelete", "connections.edit")
def src_delete(p, ctx):
    from .models import DataSource
    x = DataSource.objects.filter(pk=p.get("id")).first()
    need(x, "That data source no longer exists.")
    name = x.name
    x.delete()  # data it already sent is kept (marked with the source's name)
    audit(ctx, f"Removed data source {name}")
    return {"msg": f"Data source {name} removed. The data it already sent is kept."}


@cmd("srcTest", "connections.edit")
def src_test(p, ctx):
    """Collect once without storing (poll), or show what the last data received would be read as (push)."""
    from . import inbound, integrations
    from .models import DataSource
    x = DataSource.objects.filter(pk=p.get("id")).first()
    need(x, "Save the data source first.")
    if x.mode == "poll":
        try:
            data = integrations.get_json(x.url)
        except integrations.ConnError as e:
            raise Need(str(e))
        items = data if isinstance(data, list) else (data.get("items") or data.get("data") or data.get("results") or [data]) if isinstance(data, dict) else []
        sample = items[-1] if items and isinstance(items[-1], dict) else None
        if sample:
            x.sample = {k: v for k, v in list(sample.items())[:60]}
            x.save(update_fields=["sample"])
        return {"data": {"count": len(items), "preview": inbound.preview(x, items[-10:]), "src": _src_json(x)}}
    need(x.sample, "Nothing received yet. Send a test from the other system, then try again.")
    return {"data": {"count": 1, "preview": inbound.preview(x, x.sample), "src": _src_json(x)}}


# ------------------------------------------------------------------ downtime alerts
def _contact_json(c):
    return {"id": c.id, "name": c.name, "email": c.email, "phone": c.phone, "lines": c.lines or [], "downAfter": c.down_after,
            "notifyBack": c.notify_back, "qcLate": c.qc_late, "qcFail": c.qc_fail, "pmDue": c.pm_due, "digest": c.digest, "lowStock": c.low_stock, "active": c.active}


@cmd("alertInfo", "alerts.edit")
def alert_info(p, ctx):
    from plant import liveconfig

    from .models import AlertContact, AlertLog
    info = liveconfig.info()
    return {"data": {"contacts": [_contact_json(c) for c in AlertContact.objects.all()], "smtp": info["smtp"], "sms": info["sms"],
                     "digestAt": str(((PlantSettings.load().settings or {}).get("digest") or {}).get("at") or ""),
                     "log": [{"t": ms(x.t), "kind": x.kind, "line": x.line, "contact": x.contact, "channel": x.channel, "to": x.to, "ok": x.ok,
                              "msg": x.msg} for x in AlertLog.objects.exclude(channel="none")[:40]]}}


@cmd("alertContactSave", "alerts.edit")
def alert_contact_save(p, ctx):
    from . import alerts
    from .models import AlertContact
    f = p.get("contact") if isinstance(p.get("contact"), dict) else {}
    c = AlertContact.objects.filter(pk=f.get("id")).first() if f.get("id") else AlertContact()
    need(c is not None, "That person is no longer on the list.")
    name = str(f.get("name") or "").strip()[:120]
    need(name, "Type the person's name.")
    email = str(f.get("email") or "").strip()[:200]
    need(not email or alerts.EMAIL_RE.match(email), f"{email} doesn't look like an email address.")
    try:
        phone = alerts.phone_e164(f.get("phone"))
    except alerts.AlertError as e:
        raise Need(str(e))
    need(email or phone, "Enter an email address, a mobile number, or both.")
    names = set(Machine.objects.values_list("name", flat=True))
    lines = [x for x in (f.get("lines") or []) if x in names] if isinstance(f.get("lines"), list) else []
    def minutes(v, default):
        try:
            return max(0, min(1440, int(float(v if v not in (None, "") else default))))
        except (TypeError, ValueError):
            return default
    after = minutes(f.get("downAfter"), 15)   # 0 = not told about stops
    c.name, c.email, c.phone, c.lines, c.down_after = name, email, phone, lines, after
    c.qc_late = minutes(f.get("qcLate"), 0)   # 0 = not told about overdue QC checks
    c.qc_fail, c.pm_due, c.digest, c.low_stock = bool(f.get("qcFail")), bool(f.get("pmDue")), bool(f.get("digest")), bool(f.get("lowStock"))
    need(not c.digest or email, "The daily digest goes by email: enter an email address.")
    need(after or c.qc_late or c.qc_fail or c.pm_due or c.digest or c.low_stock, "Pick at least one thing to tell this person about.")
    c.notify_back, c.active = f.get("notifyBack") is not False, f.get("active") is not False
    c.save()
    audit(ctx, f"Downtime alerts: saved {name}")
    return {"msg": f"{name} saved.", "data": _contact_json(c)}


@cmd("digestSet", "alerts.edit")
def digest_set(p, ctx):
    """Admin › Alerts › Daily digest: the time it goes out (blank = off)."""
    import re
    at = str(p.get("at") or "").strip()
    need(not at or re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", at), "Type the time like 06:30.")
    st = PlantSettings.load()
    st.settings = {**st.settings, "digest": {"at": at}}
    st.save(update_fields=["settings"])
    audit(ctx, f"Daily digest: {('at ' + at) if at else 'off'}")
    return {"msg": f"The daily digest goes out at {at}." if at else "The daily digest is off."}


@cmd("digestSend", "alerts.edit")
def digest_send(p, ctx):
    """Send the digest now to the people who get it (to check how it looks)."""
    from . import alerts
    from .models import AlertContact
    people = list(AlertContact.objects.filter(active=True, digest=True).exclude(email=""))
    need(people, "Nobody gets the digest yet: tick it for someone with an email address.")
    subject, body = alerts.digest(ctx.now)
    res = [r for c in people for r in alerts.deliver(c.name, c.email, "", subject, body, "digest", stop_key=f"digest-test|{ms(ctx.now)}")]
    bad = [r for r in res if not r["ok"]]
    need(not bad, f"Not sent: {bad[0]['msg']}" if bad else "")
    return {"msg": f"Digest sent to {len(res)} {'person' if len(res) == 1 else 'people'}."}


@cmd("alertContactDelete", "alerts.edit")
def alert_contact_delete(p, ctx):
    from .models import AlertContact
    c = AlertContact.objects.filter(pk=p.get("id")).first()
    need(c, "That person is no longer on the list.")
    c.delete()
    audit(ctx, f"Downtime alerts: removed {c.name}")
    return {"msg": f"{c.name} removed."}


@cmd("alertToggle", "alerts.edit")
def alert_toggle(p, ctx):
    """Turn one person's downtime alerts on or off without changing anything else (Admin › Alerts)."""
    from .models import AlertContact
    c = AlertContact.objects.filter(pk=p.get("id")).first()
    need(c, "That person is no longer on the list.")
    c.active = bool(p.get("on"))
    c.save(update_fields=["active"])
    audit(ctx, f"Downtime alerts for {c.name} turned {'on' if c.active else 'off'}")
    return {"msg": f"Alerts for {c.name} {'on' if c.active else 'off'}."}


@cmd("alertTest", "alerts.edit")
def alert_test(p, ctx):
    from . import alerts
    from .models import AlertContact
    c = AlertContact.objects.filter(pk=p.get("id")).first()
    need(c, "Save the person first.")
    res = alerts.deliver(c.name, c.email, c.phone, "Production Suite test", f"Test message from Production Suite, sent by {ctx.by}. "
                         "Downtime alerts will look like this.", "test")
    need(res, "This person has no email or mobile number.")
    bad = [r for r in res if not r["ok"]]
    if bad:
        raise Need("; ".join(f"{r['channel']} to {r['to']}: {r['msg']}" for r in bad))
    return {"msg": "Test sent: " + ", ".join(f"{r['channel']} to {r['to']}" for r in res)}


@cmd("alertConfigSave", "alerts.edit")
def alert_config_save(p, ctx):
    from plant import liveconfig
    from plant.liveconfig import TEXT_RE

    from . import alerts
    group = p.get("group")
    f = p.get("fields") if isinstance(p.get("fields"), dict) else {}
    if group == "smtp":
        host = str(f.get("host") or "").strip()
        need(re.match(r"^[A-Za-z0-9._-]{1,253}$", host), "Type the mail server's name or address.")
        port = str(f.get("port") or "25").strip()
        need(port.isdigit() and 0 < int(port) < 65536, "Use a port number like 25, 587 or 465.")
        sec = f.get("security") if f.get("security") in ("starttls", "ssl", "none") else "starttls"
        frm = str(f.get("from") or "").strip()
        need(alerts.EMAIL_RE.match(frm), "Type the address messages come from, e.g. plant-alerts@yourcompany.com.")
        user = str(f.get("user") or "").strip()
        pw = str(f.get("password") or "")
        need(not user or TEXT_RE.match(user), "That user name has a character the settings file can't hold.")
        need(not pw or TEXT_RE.match(pw), "That password has a character the settings file can't hold (a line break or a double quote).")
        internet = bool(f.get("internet"))
        if not internet:
            try:
                netsafety.check_host(host, "The mail server")
            except netsafety.NotPrivate as e:
                raise Need(f"{e} If your mail server is a cloud service (for example Office 365), tick \"the mail server is on the internet\".")
        changes = {"ALERT_SMTP_HOST": host, "ALERT_SMTP_PORT": port, "ALERT_SMTP_SECURITY": sec, "ALERT_FROM": frm,
                   "ALERT_SMTP_USER": user or None, "ALERT_SMTP_INTERNET": "1" if internet else None}
        if pw:
            changes["ALERT_SMTP_PASSWORD"] = pw
        elif not user:
            changes["ALERT_SMTP_PASSWORD"] = None
        liveconfig.save(changes)
        audit(ctx, f"Downtime alerts: mail server set to {host}:{port}" + (" (internet)" if internet else ""))
        return {"msg": "Mail server saved. Use Send a test on a person to check it.", "data": liveconfig.info()}
    if group == "sms":
        sid = str(f.get("sid") or "").strip()
        need(re.match(r"^AC[0-9a-fA-F]{32}$", sid), "The Twilio Account SID starts with AC followed by 32 letters and numbers.")
        tok = str(f.get("token") or "").strip()
        need(tok or liveconfig.info()["sms"]["hasToken"], "Type the Twilio auth token.")
        need(not tok or re.match(r"^[0-9a-zA-Z]{20,64}$", tok), "That doesn't look like a Twilio auth token.")
        try:
            frm = alerts.phone_e164(f.get("from"))
        except alerts.AlertError as e:
            raise Need(str(e))
        need(frm, "Type the Twilio phone number texts come from.")
        liveconfig.save({"TWILIO_SID": sid, "TWILIO_FROM": frm, **({"TWILIO_TOKEN": tok} if tok else {})})
        audit(ctx, "Downtime alerts: Twilio text messages set up")
        return {"msg": "Twilio saved. Use Send a test on a person to check it.", "data": liveconfig.info()}
    if group in ("smtp-remove", "sms-remove"):
        keys = (["ALERT_SMTP_HOST", "ALERT_SMTP_PORT", "ALERT_SMTP_SECURITY", "ALERT_SMTP_USER", "ALERT_SMTP_PASSWORD", "ALERT_FROM", "ALERT_SMTP_INTERNET"]
                if group == "smtp-remove" else ["TWILIO_SID", "TWILIO_TOKEN", "TWILIO_FROM"])
        liveconfig.save({k: None for k in keys})
        audit(ctx, f"Downtime alerts: {'mail server' if group == 'smtp-remove' else 'Twilio'} removed")
        return {"msg": "Removed.", "data": liveconfig.info()}
    raise Need("Unknown setting.")


@cmd("networkSet", "network.edit")
def network_set(p, ctx):
    """Change the plant network: the addresses screens may connect from, and that the server may connect to."""
    raw = p.get("allowed")
    need(isinstance(raw, list) and all(isinstance(x, str) for x in raw), "Expected a list of network ranges.")
    try:
        nets = netsafety.parse_networks(raw)
    except netsafety.BadNetwork as e:
        raise Need(str(e))
    # Never let a save lock out the screen making it (the server itself is always allowed, so it can fix anything).
    if not netsafety.is_loopback(ctx.client_ip):
        need(netsafety.is_allowed_ip(ctx.client_ip, nets),
             f"This device ({ctx.client_ip or 'unknown address'}) is not inside those ranges, so saving would lock it out. "
             "Include its range, or make this change on the server itself.")
    old = [str(n) for n in netsafety.current()]
    netsafety.save(nets, by=ctx.by, sync=False)
    new = [str(n) for n in nets]
    transaction.on_commit(netsafety.invalidate)
    transaction.on_commit(lambda: netsafety.sync_and_record(nets))
    audit(ctx, f"Plant network changed from {', '.join(old)} to {', '.join(new)}")
    return {"msg": "Plant network saved: " + ", ".join(new)}


@cmd("networkFirewallSync", "network.edit")
def network_firewall_sync(p, ctx):
    transaction.on_commit(lambda: netsafety.sync_and_record())
    return {"msg": "Checking Windows Firewall…"}


@cmd("configImport", "backup.manage")
def config_import(p, ctx):
    o = p.get("data") or {}
    need(isinstance(o.get("config"), dict) and isinstance(o.get("lines"), list), "Settings text is missing the machines or config section.")
    st = settings_obj()
    cfg = dict(o["config"])
    for k in LISTS:
        if isinstance(cfg.get(k), list):
            st.config[k] = cfg[k]
    if isinstance(cfg.get("rules"), dict):
        st.config["rules"].update(cfg["rules"])
    st.save(update_fields=["config"])
    for k, v in (cfg.get("parts") or {}).items():
        PartSpec.objects.update_or_create(key=part_key(k), defaults={f: v[f] for f in ("pleats", "len", "wid", "ph", "sb", "tol", "rev", "media") if f in v})
    for ln in o["lines"]:
        m = Machine.objects.filter(name=ln.get("id")).first()
        if m:
            m.code, m.ppm, m.color = ln.get("code", m.code), ln.get("rated", m.ppm), ln.get("color", m.color)
            m.save()
    for u in o.get("users") or []:
        ex = Person.objects.filter(name=u.get("name")).first()
        if not ex:
            ex = Person.objects.create(name=u.get("name"), role=u.get("role") or "operator", pin="")
        ex.trained.set(Machine.objects.filter(name__in=u.get("trained") or []))
    audit(ctx, "Loaded settings from another station")
    return {"msg": "Settings loaded"}


@cmd("configReset", "backup.manage")
def config_reset(p, ctx):
    st = settings_obj()
    rules_ = DEFAULT_CONFIG["rules"]
    st.config = {**{k: list(DEFAULT_CONFIG[k]) for k in LISTS}, "rules": dict(rules_)}
    st.save(update_fields=["config"])
    audit(ctx, "Restored default lists and rules")


@cmd("dataReset", "backup.manage")
def data_reset(p, ctx):
    if p.get("mode") == "demo":
        from plant.demo import seed_demo
        seed_demo(reset=True)
        return {"msg": "Demo data loaded", "relogin": True}
    from .models import RollTagPhoto
    for model in (ShiftRun, PpmReading, Downtime, QCCheck, RollTagPhoto, RollTag, Ticket, ShiftNote, MoRun, Notice, Event, ChangeoverCache, ToolingCache,
                  MachineError):
        model.objects.all().delete()
    MO.objects.all().delete()
    Machine.objects.filter(feed_type="demo").update(feed_type="none")
    LineState.objects.all().delete()
    st = settings_obj()
    st.demo = False
    st.save(update_fields=["demo"])
    audit(ctx, "Cleared MOs and records and went live")
    return {"msg": "Records cleared"}


# ---------------------------------------------------------- connections & asset database
@cmd("testConn", "connections.edit")
def test_conn(p, ctx):
    ok, msg = integrations.test(p.get("k"))
    return {"data": {"ok": ok, "msg": msg}}


@cmd("testAll", "connections.edit")
def test_all(p, ctx):
    keys = ["store", "grafana", "assets", "paycom", "s2k", "people", "webhook"] + [f"feed:{m.name}" for m in Machine.objects.filter(Machine.kiosk_q())]
    res = [integrations.test(k) for k in keys]
    return {"msg": f"{sum(1 for ok, _ in res if ok)} of {len(res)} connections OK"}


QUERY_DB = {"part_spec": "assets", "part_drawing": "assets", "part_tooling": "assets", "filter_3d": "assets", "s2k_mos": "s2k"}


def _which_db(p):
    db = p.get("db") or "assets"
    need(db in integrations.DB_NAMES, "Unknown database.")
    need(db in integrations.connections.databases, f"{integrations.DB_NAMES[db]} is not set up on the server. Run the installer again to add it.")
    return db


@cmd("dbSchema", "connections.edit")
def db_schema(p, ctx):
    try:
        return {"data": integrations.schema(_which_db(p))}
    except integrations.ConnError as e:
        raise Need(str(e))


@cmd("dbPreview", "connections.edit")
def db_preview(p, ctx):
    try:
        return {"data": integrations.preview(str(p.get("table") or ""), _which_db(p))}
    except integrations.ConnError as e:
        raise Need(str(e))


@cmd("dbTest", "connections.edit")
def db_test(p, ctx):
    db = _which_db(p)
    try:
        return {"data": integrations.run_saved(str(p.get("sql") or ""), p.get("params") or {}, limit=500, db=db)}
    except Need:
        raise
    except Exception as e:
        raise Need(str(e))


def _schema_of(db):
    try:
        return {t["name"]: {c["name"] for c in t["columns"]} for t in integrations.schema(db)["tables"]}
    except integrations.ConnError as e:
        raise Need(str(e))


def _apply_group(g, c, mp, ctx, slot_where=None, run2_name=None):
    """Save one data need as reading source card c (its table and filters) with these column links."""
    from . import connector
    db, table = c.db, c.table
    slots = {s_["k"]: s_ for s_ in g["slots"]}
    mp = {k: str(v) for k, v in (mp or {}).items() if k in slots and str(v or "").strip()}
    need(db in g["dbs"], f"{g['title']} needs a column from the {' or '.join(connector.DB_LABEL[d] for d in g['dbs'])}.")
    need(db in connector.ready_dbs(), f"{connector.DB_LABEL[db]} isn't set up yet (Admin › Connections).")
    sch = _schema_of(db)
    need(table in sch, f'There is no table "{table}" in the {connector.DB_LABEL[db]}.')
    bad = [x for x in [*mp.values(), *(f["col"] for f in c.filters or [])] if x not in sch[table]]
    need(not bad, f'The table "{table}" has no column ' + ", ".join(f'"{x}"' for x in dict.fromkeys(bad)) + ".")
    miss = [slots[k]["label"] for k in slots if slots[k]["req"] and not mp.get(k)]
    need(not miss, f"{g['title']}: still needed: " + ", ".join(miss) + ".")
    filters = [{"col": f["col"], "val": str(f.get("val", ""))} for f in c.filters or []]
    if g["kind"] == "machine":
        m = Machine.objects.select_for_update().get(pk=int(g["key"][2:]))
        sw = connector.clean_slot_where(g["state"].get("where") if slot_where is None else slot_where)
        sw = {k: v for k, v in sw.items() if mp.get(k)}
        bad = sorted({f["col"] for v in sw.values() for f in v if f["col"] not in sch[table]})
        need(not bad, f'The table "{table}" has no column ' + ", ".join(f'"{x}"' for x in bad) + ".")
        empty = [slots[k]["label"].split(" (")[0] for k, v in sw.items() if any(not f["val"] for f in v)]
        need(not empty, "Type the value to keep for: " + ", ".join(empty) + ".")

        def rows_of(f_card, f_slots):   # what tells a machine's own rows apart: its card's filter and its speed's own filter
            return connector.norm_filters(list(f_card or []) + list((f_slots or {}).get("ppm") or []))
        # one table can log every machine: each machine reads only its own rows
        mine = rows_of(filters, sw)
        others = [o for o in Machine.objects.filter(active=True, feed_type="db").exclude(pk=m.pk)
                  if (o.feed_src or {}).get("db", "machines") == db and (o.feed_src or {}).get("table") == table]
        need(not others or mine, f"{', '.join(o.name for o in others)} also read{'s' if len(others) == 1 else ''} {table}. "
                                 f"Give {m.name} a card with a filter for its rows (e.g. machine = {m.name}), or a filter on its speed "
                                 f"(e.g. tag = {m.name}_Speed).")
        same = [o.name for o in others if rows_of((o.feed_src or {}).get("where") or (
            [{"col": o.feed_src["keyCol"], "val": o.feed_src.get("keyVal", "")}] if (o.feed_src or {}).get("keyCol") else []),
            (o.feed_src or {}).get("slotWhere")) == mine]
        need(not same, f"{', '.join(same)} already read{'s' if len(same) == 1 else ''} exactly these rows of {table}. "
                       f"Give {m.name} its own card or speed filter for its rows (e.g. machine = {m.name}).")
        src = dict(m.feed_src or {}) if m.feed_type == "db" else {}
        src["slotWhere"] = sw
        if mp.get("run2"):   # a second machine running with this one: the line runs only while both do
            name = re.sub(r"\s+", " ", str(g["state"].get("run2Name", "") if run2_name is None else run2_name)).strip()[:60]
            need(name, "Name the second run signal (e.g. the machine running with " + m.name + ").")
            src["run2"] = {"field": mp["run2"], "name": name, "runWhen": (src.get("run2") or {}).get("runWhen") or "high"}
        else:
            src.pop("run2", None)
        src.update(db=db, table=table, orderCol=mp["orderCol"], source=c.pk, where=filters,
                   keyCol=filters[0]["col"] if len(filters) == 1 else "", keyVal=filters[0]["val"] if len(filters) == 1 else "")
        src.setdefault("maxAge", 3)
        m.feed_type, m.feed_src = "db", src
        m.feed_ppm_field, m.feed_count_field, m.feed_recipe_field = mp["ppm"], mp.get("count", ""), mp.get("recipe", "")
        up = dict(m.uptime_src or {})
        if mp.get("run"):
            m.uptime_src = {"type": "feed", "field": mp["run"], "runWhen": up.get("runWhen") or "high"}
        elif up.get("type") == "feed":
            m.uptime_src = {}
        er = dict(m.error_src or {})
        if mp.get("errCode") or mp.get("errText"):
            m.error_src = {"type": "feed", "field": mp.get("errCode", ""), "textField": mp.get("errText", ""), "ok": er.get("ok", "")}
        elif er.get("type") == "feed":
            m.error_src = {}
        m.save()
        LineState.objects.filter(machine=m).update(feed={})
        audit(ctx, f"Connector builder: {m.name} reads card \"{c.title}\" ({table}" + "".join(f", {f['col']} = {f['val']}" for f in filters)
                   + " in the " + connector.DB_LABEL[db] + "): " + ", ".join(f"{slots[k]['label'].split(' (')[0]} = {v}" for k, v in mp.items()))
        return f"{m.name} now reads its data from {c.title}"
    from . import kadmin
    try:
        if g["kind"] == "s2k":
            sql = kadmin.s2k_build_sql({"table": table, **mp, "where": filters})
            name = "s2k_mos"
        else:
            name = g["key"][2:]
            sw = connector.clean_slot_where(g["state"].get("where") if slot_where is None else slot_where, keys=set(g.get("filterable") or []))
            bad = sorted({f["col"] for v in sw.values() for f in v if f["col"] not in sch[table]})
            need(not bad, f'The table "{table}" has no column ' + ", ".join(f'"{x}"' for x in bad) + ".")
            sql = kadmin.build_codata_sql(name, {"table": table, **mp, "where": filters, "slotWhere": sw}, integrations.kind_of(db))
            if db == "viewer":
                sql = integrations.VIEWER_TAG + sql
    except ValueError as e:
        raise Need(str(e))
    db_save({"name": name, "sql": sql, "params": {"source": c.pk}}, ctx)
    if g["kind"] == "s2k":
        st = settings_obj()
        st.settings["s2kSource"] = "db"
        st.save(update_fields=["settings"])
    return f"{g['title']} saved: {c.title}"


def _disconnect(g, ctx):
    """Take a data need off the database: a machine stops reading its table (no machine data until it gets another
    source), S2K's open MOs and changeover queries go back to having no query."""
    if g["kind"] == "machine":
        m = Machine.objects.select_for_update().get(pk=int(g["key"][2:]))
        if m.feed_type != "db":   # it reads its data some other way (URL, push, InfluxDB): leave that alone
            return f"{m.name} isn't wired to a database table; nothing to disconnect."
        m.feed_type, m.feed_src = "none", {}
        if (m.uptime_src or {}).get("type") == "feed":
            m.uptime_src = {}
        if (m.error_src or {}).get("type") == "feed":
            m.error_src = {}
        m.save()
        LineState.objects.filter(machine=m).update(feed={})
        audit(ctx, f"Connector builder: {m.name} disconnected from its table")
        return f"{m.name} disconnected: it has no machine data until it's wired again."
    name = "s2k_mos" if g["kind"] == "s2k" else g["key"][2:]
    SavedQuery.objects.filter(name=name).delete()
    if g["kind"] == "s2k":
        st = settings_obj()
        if st.settings.get("s2kSource") == "db":
            st.settings["s2kSource"] = ""
            st.save(update_fields=["settings"])
    audit(ctx, f"Connector builder: {g['title']} disconnected")
    return f"{g['title']} disconnected."


@cmd("connectorSave", "connections.edit")
def connector_save(p, ctx):
    """Save one data need from the connector builder: a machine's readings, S2K's open MOs or a changeover query,
    reading the source card its columns were wired from."""
    from . import connector
    from .models import SourceCard
    gs = {g["key"]: g for g in connector.groups()}
    g = gs.get(str(p.get("group") or ""))
    need(g, "Unknown data need.")
    mp = p.get("map") if isinstance(p.get("map"), dict) else {}
    if not any(str(v or "").strip() for v in mp.values()):   # every wire taken off: disconnect this need
        return {"msg": _disconnect(g, ctx)}
    c = SourceCard.objects.filter(pk=p.get("src") or 0).first() if str(p.get("src") or "").isdigit() else None
    need(c, "Drag a column in first: the box reads the card its columns come from.")
    return {"msg": _apply_group(g, c, p.get("map") if isinstance(p.get("map"), dict) else {}, ctx,
                                slot_where=p.get("where") if isinstance(p.get("where"), dict) else {},
                                run2_name=str(p.get("run2Name") or ""))}


def _clean_filters(raw, cols):
    out = []
    for f in raw if isinstance(raw, list) else []:
        col, val = str((f or {}).get("col") or "").strip(), str((f or {}).get("val") or "").strip()[:120]
        if not col and not val:
            continue
        need(col in cols, f'Pick the column for the filter "{val}".' if not col else f'The table has no column "{col}".')
        need(val, f'Type the value to keep in "{col}", or remove that filter.')
        out.append({"col": col, "val": val})
    return out


@cmd("sourceCardSave", "connections.edit")
def source_card_save(p, ctx):
    """Add or change a source card of the connector builder: its title, the columns it shows and the rows it keeps.
    The data needs wired to it are saved again with its new filters."""
    from . import connector
    from .models import SourceCard
    c = SourceCard.objects.select_for_update().filter(pk=p["id"]).first() if str(p.get("id") or "").isdigit() else None
    need(c or not p.get("id"), "That card was removed. Reload the page.")
    db, table = (c.db, c.table) if c else (str(p.get("db") or ""), str(p.get("table") or ""))
    need(db in connector.ready_dbs(), f"{connector.DB_LABEL.get(db, 'That database')} isn't set up yet (Admin › Connections).")
    sch = _schema_of(db)
    need(table in sch, f'There is no table "{table}" in the {connector.DB_LABEL[db]}.')
    cols = sch[table]
    title = re.sub(r"\s+", " ", str(p.get("title") or "")).strip()[:80] if "title" in p else (c.title if c else table)
    need(title, "Give the card a title.")
    pick = [x for x in (p.get("columns") if isinstance(p.get("columns"), list) else (c.columns if c else [])) if x in cols]
    pick = [] if set(pick) == cols else list(dict.fromkeys(pick))
    filters = _clean_filters(p["filters"], cols) if "filters" in p else (c.filters if c else [])
    gs = connector.groups()
    connector.link_cards(gs, create=False)
    users = [g for g in gs if c and g.get("src") == c.pk]
    if pick:
        gone = sorted({f"{g['title']} uses {v}" for g in users for v in g["state"]["map"].values() if v not in pick})
        need(not gone, "Keep the columns that are wired: " + "; ".join(gone) + ".")
    if not c:
        c = SourceCard(db=db, table=table, sort=(SourceCard.objects.aggregate(m=Max("sort"))["m"] or 0) + 1)
    old_filters = connector.norm_filters(c.filters) if c.pk else None
    c.title, c.columns, c.filters, c.updated_by, c.updated_at = title, pick, filters, ctx.by, ctx.now
    c.save()
    again = []
    if old_filters is not None and old_filters != connector.norm_filters(filters):
        for g in users:   # the boxes reading this card follow its new filters
            _apply_group(g, c, g["state"]["map"], ctx)
            again.append(g["title"])
    audit(ctx, f"Connector builder: card \"{title}\" ({table} in the {connector.DB_LABEL[db]}"
               + "".join(f", {f['col']} = {f['val']}" for f in filters) + ")" + (f"; saved again: {', '.join(again)}" if again else ""))
    return {"msg": f"Card \"{title}\" saved" + (f"; {', '.join(again)} now read{'s' if len(again) == 1 else ''} its new filter." if again else "."),
            "id": c.pk}


@cmd("sourceCardDelete", "connections.edit")
def source_card_delete(p, ctx):
    from . import connector
    from .models import SourceCard
    c = SourceCard.objects.filter(pk=p.get("id") or 0).first() if str(p.get("id") or "").isdigit() else None
    need(c, "That card was already removed.")
    gs = connector.groups()
    connector.link_cards(gs, create=False)
    users = [g["title"] for g in gs if g.get("src") == c.pk]
    need(not users, f"{', '.join(users)} read{'s' if len(users) == 1 else ''} this card. Wire {'it' if len(users) == 1 else 'them'} to another card first.")
    audit(ctx, f"Connector builder: removed card \"{c.title}\" ({c.table})")
    c.delete()
    return {"msg": f"Card \"{c.title}\" removed."}


@cmd("dbSave", "connections.edit")
def db_save(p, ctx):
    name = p.get("name")
    need(name in QUERY_DB, "Unknown query.")
    if not p.get("sql"):
        SavedQuery.objects.filter(name=name).delete()
        audit(ctx, f"Stopped using the {name} query")
        return
    db = "viewer" if integrations.is_viewer_sql(p["sql"]) else _which_db({"db": QUERY_DB[name]})
    try:
        r = integrations.run_saved(p["sql"], p.get("params") or {}, limit=1, db=db)
    except Exception as e:
        raise Need(f"The query failed: {e}")
    if name == "s2k_mos":
        cols = {c.lower() for c in r["columns"]}
        missing = [c for c in ("mo", "item", "qty") if c not in cols]
        need(not missing, "The S2K query needs columns named " + ", ".join(missing) + " (use AS to rename them).")
    SavedQuery.objects.update_or_create(name=name, defaults={"sql": p["sql"], "params": p.get("params") or {}, "saved_by": ctx.by, "saved_at": ctx.now})
    audit(ctx, f"Saved the {name} query")


@cmd("dbQueries", "connections.edit")
def db_queries(p, ctx):
    return {"data": {q.name: {"sql": q.sql, "savedBy": q.saved_by, "savedAt": ms(q.saved_at)} for q in SavedQuery.objects.all()}}


# ------------------------------------------------------------------ dispatcher
def execute(name, p, ctx):
    fn = CMD.get(name)
    if not fn:
        return {"ok": False, "error": f'Unknown action "{name}".'}
    role = ROLE[name]
    if role != "none" and not ctx.user:
        return {"ok": False, "error": "Log in first.", "login": True}
    if role in perms.PERMS and not perms.can(ctx.user, role):   # Admin › Permissions
        what = perms.PERMS[role]["label"]
        return {"ok": False, "error": f"{ctx.user.name} doesn't have permission for this ({what}). Log in as someone who does.",
                "admin": True, "perm": role}
    token = _running.set(name)
    try:
        with transaction.atomic():
            r = fn(p or {}, ctx) or {}
        PlantSettings.bump()
        return {"ok": True, **r}
    except Need as e:
        return {"ok": False, "error": str(e)}
    except integrations.ConnError as e:
        return {"ok": False, "error": str(e)}
    except IntegrityError as e:
        if "active_machine" in str(e):   # the one-active-log key: another screen started a log on it a moment ago
            return {"ok": False, "error": "That machine already has a log running (started a moment ago on another screen). Refresh and try again."}
        if "open_pm" in str(e):
            return {"ok": False, "error": "That PM task already has an open request."}
        log.exception("command %s failed", name)
        return {"ok": False, "error": "The server hit an error and nothing was changed. Try again; if it keeps happening, tell the shift lead."}
    except Exception:
        # Anything unexpected: the transaction above has already rolled back, so nothing half-changed is kept.
        log.exception("command %s failed", name)
        return {"ok": False, "error": "The server hit an error and nothing was changed. Try again; if it keeps happening, tell the shift lead."}
    finally:
        _running.reset(token)
