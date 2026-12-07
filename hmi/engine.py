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
from plant.models import MO, PALETTE, STAGES, Machine, PartSpec, Person, PlantSettings, Shift, ShiftBreak, part_key, DEFAULT_CONFIG
from plant.util import Catalog, default_ops, from_ms, ms, now, part_spec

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
    """Planned windows for a running shift, written to hmi_planned when they change (so Grafana can leave the same
    time out). Kept until the settings' version moves, which the ticker does every minute: the minute's tick looks
    them up fresh, and kiosk screens checking a stop in that minute reuse them."""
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


# ------------------------------------------------------------------ planned maintenance (Maintenance › PM schedule)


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


# ---------------------------------------------------------- orders from S2K
def valid_date(s):
    from datetime import date
    try:
        return date.fromisoformat(s) if s and re.match(r"^\d{4}-\d{2}-\d{2}$", s) else None
    except ValueError:
        return None


# ---------------------------------------------------------- people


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


def _date(v, what):
    from datetime import date as _date
    try:
        return _date.fromisoformat(str(v or "").strip())
    except ValueError:
        raise Need(f"Pick the {what} date.")


# ------------------------------------------------------------------ connections added after installation


# ------------------------------------------------------------------ QC items per stage (Quality › QC checks)


# ------------------------------------------------------------------ permissions (Admin > Permissions)


# ------------------------------------------------------------------ updates (Admin > Updates)


# ------------------------------------------------------------------ incoming data sources


# ------------------------------------------------------------------ downtime alerts


# ---------------------------------------------------------- connections & asset database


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


# command modules: importing them registers their commands (they import what they use from here, so this stays last)
from .commands import sources_alerts  # noqa: E402,F401
from .commands import connections  # noqa: E402,F401
from .commands.connections import _which_db  # noqa: E402,F401
from .commands import calendar  # noqa: E402,F401
from .commands import machines  # noqa: E402,F401
from .commands.machines import machine_params, tag_param, tag_systems  # noqa: E402,F401
from .commands import settings  # noqa: E402,F401
from .commands import orders_people  # noqa: E402,F401
from .commands.orders_people import apply_paycom, apply_people, import_mos, s2k_on, s2k_rows  # noqa: E402,F401
from .commands import parts  # noqa: E402,F401
from .commands.parts import _first_row, _spec_number, pull_drawing, refresh_part, specs_from_library  # noqa: E402,F401
from .commands import floor  # noqa: E402,F401
from .commands.floor import machine_choices, pm_done, qc_review, split_machine, ticket_note  # noqa: E402,F401
from .commands import changeover  # noqa: E402,F401
from .commands.changeover import _filter_number, make_floor_mo, may_run_without_mo, nothing_scheduled, run_scrap  # noqa: E402,F401
