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

from django.db import IntegrityError, transaction
from django.db.models import F, Q, Sum

from plant import perms
from plant.models import MO, STAGES, Machine, PlantSettings, part_key  # noqa: F401  (part_key: quality/viewer.py uses engine.part_key)
from plant.util import from_ms, ms, now, part_spec

from . import stagework
from . import integrations
from .models import (PlannedTime, AuditLog, ChangeoverPiece, Downtime, Event, LineState, MoRun, Notice, PpmReading, ShiftRun)

log = logging.getLogger("plant")


TIME_RE = re.compile(r"^([01]?\d|2[0-3]):[0-5]\d$")


class Need(Exception):
    """A rule was not met. The message is shown to the operator as-is."""


class Confirm(Need):
    """A rule that a person may say yes to: sent again with p[key] = "1" it goes through. The screen shows a button."""
    def __init__(self, msg, key, yes):
        super().__init__(msg)
        self.key, self.yes = key, yes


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
               ("Orders & schedule", r"^(mo|importMOs|floor(Assign|Clear)|ran|runCrop)"),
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
# to a window: one of the machine's shifts (Planning › Plant Calendar), or "No shift" for the time between them. A run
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
    if (old.rx or {}).get("off") or (old.rx or {}).get("auto"):   # changed recipe: the hold (and when it began) goes on into the next log
        out["rx"] = dict(old.rx)
    if getattr(old, "_stopped_at", None):   # stopped at the change: the stop goes on in the new log
        out.update(stop_start=at, stop_what=old._stopped_what or "")
    return out


CO_ENDED = {"window": "shift change", "operator change": "operator change", "tapped in": "operator change", "tapped back": "operator change"}


def co_steps(co, line=""):
    return (co or {}).get("steps") or []   # (picked from the work instructions when the next MO is chosen)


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


def co_planned(sh):
    """The time a changeover doesn't count: the scheduled breaks, lunch (unless the line runs through it) and
    authorized downtimes in it, and any time no shift is scheduled. The start-up allowance does count: setting up
    then is changeover work."""
    return [(a, b) for a, b, k in planned_windows(sh, kinds=True) if k != "Start-up"]


def co_minutes(sh, start, end):
    """A changeover's minutes from `start` to `end`, without its scheduled breaks and lunch (co_planned)."""
    if not start or not end or end <= start:
        return 0
    return round(sum((e - s).total_seconds() for s, e in minus_planned(start, end, co_planned(sh), shortest=0)) / 60)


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
                last.note = " · ".join(x for x in (last.note, "finalized later; time ends when the machine ran", note) if x)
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
    mins = co_minutes(sh, s0, end)   # (a scheduled break or lunch in it isn't changeover time)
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
    if sh.mo and (sh.person_id or (sh.rx or {}).get("auto")):   # (an MO linked by itself: hmi/autolink.py)
        cut, _ = recipe_cut(sh)
        MoRun.objects.create(shift=sh, line=sh.line, mo=sh.mo.number, item=sh.mo.part, qty=sh.mo_count, start_time=sh.mo_start or sh.start,
                             end_time=min(end, cut) if cut else end)
    if sh.state != "changeover":
        close_stop(sh, end)
    co_piece(sh, end, CO_ENDED.get(why, why), note)   # (a stop during a changeover is Changeover downtime)
    st = shift_stats(sh)
    sh.active, sh.end, sh.state = False, end, "idle"
    sh.uptime, sh.down_mins = uptime_down(st)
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


def left_at_change(sh, t):
    """The operator of the shift before was asked whether they're working into this one and hasn't said for Rules ›
    shiftLogout minutes (0: they aren't logged out): they've gone home without logging out. The log stays nobody's from
    the shift change on, and it's noted on the shift they worked. Their screen signs out too (kviews.signed_out)."""
    wait = float(rules().get("shiftLogout", 5) or 0)
    if not wait or not sh.offer or not unattended(sh) or (t - sh.start).total_seconds() < wait * 60:
        return
    from plant.models import Person

    from .models import ShiftNote
    who = Person.objects.filter(pk=int(sh.offer) if sh.offer.isdigit() else 0).values_list("name", flat=True).first() or "The operator"
    last = ShiftRun.objects.filter(machine=sh.machine, active=False, end__lte=sh.start).order_by("-end", "-id").first()
    text = (f"{who} didn't log out at the end of {(last.shift_name if last else '') or 'the shift'}: logged out by itself at {fmt_t(t)}. "
            f"Nobody is on {sh.line} since {fmt_t(sh.start)}.")
    sh.offer = ""
    sh.save(update_fields=["offer"])
    ShiftNote.objects.create(shift=last, t=t, line=sh.line, by="Production Suite", text=text)
    audit(Ctx(t=t), text)
    event("shift_logout", {"line": sh.line, "user": who, "shift": last.shift_name if last else "", "at": t})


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


def spec_for(item, stage=None):
    """The part's drawing spec (part_spec); with a machine's stage, its sizes as the filter leaves that stage."""
    return part_spec(item, stage=stage)


def has_counter(machine, sample=None):
    """True when the machine reports a parts counter: its feed has a count field, or the reading carries a count."""
    return bool(machine.feed_count_field) or (sample or {}).get("count") not in (None, "")


def lifetime_counter(machine):
    """The machine's counter is its lifetime total, which operators can't clear: set so on the machine (The counter value
    is), or, on the "running total" every machine starts with, the tag or column the count is read from says lifetime
    (SALV_lifetime_count)."""
    if not machine or machine.count_kind != "total":
        return bool(machine) and machine.count_kind == "lifetime"
    own = ((machine.feed_src or {}).get("slotWhere") or {}).get("count") or []
    return "lifetime" in " ".join([machine.feed_count_field or ""] + [str(f.get("val") or "") for f in own]).lower()


def counter_check(sh):
    """Changeover: has the machine's parts counter been cleared? None when it isn't checked: the rule is off or only
    reminds, the machine's counter isn't one operators can clear (a lifetime total) or isn't read, or there's no machine data right now.
    Otherwise {"cleared": True/False, "reads": what it read last}."""
    m = sh.machine if sh else None
    if int(rules().get("coCounter", 2) or 0) < 2 or not m or not sh.co or not m.feed_count_field or m.count_kind != "total" or lifetime_counter(m):
        return None
    ls = LineState.objects.filter(machine=m).first()
    if not ls or ls.gap or not ls.last_tick or (now() - ls.last_tick).total_seconds() > 180:
        return None   # no readings coming in: it can't be checked, so it doesn't hold up Finish
    return {"cleared": bool(sh.co.get("cleared")) or sh.last_count == 0, "reads": sh.last_count}


def units_of(machine):
    from plant import units
    return units.unit(machine)


def pleats_for(sh):
    """Speed-minutes one part takes on this run's machine (pleats per part on a pleater; see plant/units.py), so
    speed readings add up to parts when the machine has no counter. 0 when it can't be told."""
    from plant import units
    pleats = float(sh.override["pleats"]) if sh.override and sh.override.get("pleats") else None
    return units.per_part(sh.machine, spec_for(sh.mo.part if sh.mo else "", sh.machine.stage if sh.machine else None), pleats)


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


def planned_windows(sh, kinds=False, worked=False):
    """Time the line is not meant to run during this shift run, from the machine schedule (Planning › Plant Calendar)
    of every shift the machine runs over the whole run, not only the shift it started in:
    - each shift's lunch, breaks and authorized downtimes (start-up, shut-down), and the start-up allowance
      (Rules > startGrace minutes after each shift starts);
    - any time no shift of the machine is scheduled (e.g. midnight to 7 am), so a run left open overnight
      doesn't pile up downtime;
    - breaks an Admin or shift lead added for the day.
    Stops inside these are not downtime: they are not logged, need no reason and don't count against uptime.
    worked=True instead: the lunches the line runs through [(start, end, label)], where a stop is downtime of its own."""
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
    occ, out, ran = [], [], []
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
                bo = (hm(br["start"]) - hm(x["start"])) % 1440
                bl = (hm(br["end"]) - hm(br["start"])) % 1440
                if x.get("id") in through and is_lunch(br.get("label")):
                    if bl and bo < length:   # the line runs through lunch, so a stop then is downtime (kept apart)
                        ran.append((s0 + timedelta(minutes=bo), s0 + timedelta(minutes=min(bo + bl, length)), br.get("label") or "Lunch"))
                    continue
                if bl and bo < length:
                    out.append((s0 + timedelta(minutes=bo), s0 + timedelta(minutes=min(bo + bl, length)), br.get("label") or "Break"))
        day += timedelta(days=1)
    if worked:
        return sorted((max(s0, a), min(e0, b), k) for s0, e0, k in ran if e0 > a and s0 < b)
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
    from plant import practice
    ck = (practice.on(), sh.id)   # the practice plant's shifts have their own ids
    hit = _planned_cache.get(ck)
    if hit and (t - hit[0]).total_seconds() < 600 and hit[2] == ver:
        return hit[1]
    win = planned_windows(sh, kinds=True)
    if not hit or hit[1] != win:
        PlannedTime.objects.filter(shift=sh).delete()
        PlannedTime.objects.bulk_create([PlannedTime(shift=sh, line=sh.line, start=a, end=b, kind=k[:60]) for a, b, k in win])
    if len(_planned_cache) > 200:
        _planned_cache.clear()
    _planned_cache[ck] = (t, win, ver)
    return win


def minus_planned(start, end, windows, shortest=60):
    """Pieces of [start, end) outside the planned windows (pieces under `shortest` seconds left out)."""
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
    return [(s, e) for s, e in pieces if (e - s).total_seconds() >= shortest]


def split_worked(pieces, worked):
    """Downtime pieces cut where a lunch the line runs through begins and ends, so the part during lunch is its own
    downtime with its own reason: [(start, end, lunch label or "")]. Pieces under a minute are left out."""
    out = []
    for s, e in pieces:
        cuts = sorted({s, e, *(x for a, b, _ in worked for x in (a, b) if s < x < e)})
        for a, b in zip(cuts, cuts[1:]):
            if (b - a).total_seconds() >= 60:
                out.append((a, b, next((k for ws, we, k in worked if ws <= a and b <= we), "")))
    return out


def split_logged_lunch_stops():
    """Once (1.9.27): stops logged before downtime was split at a run-through lunch, still without a reason, are split
    the same way now. Stops that already have a reason are left as they were. Returns how many were split."""
    st = settings_obj()
    if (st.config or {}).get("lunchSplitDone"):
        return 0
    n = 0
    for d in (Downtime.objects.filter(Q(reason__isnull=True) | Q(reason=""), shift__machine__isnull=False)
              .select_related("shift__machine")):
        sh = d.shift
        if not sh.machine.lunch_shifts:
            continue
        pieces = split_worked([(d.start_time, d.end_time)], planned_windows(sh, worked=True))
        if len(pieces) < 2:
            continue
        for s, e, during in pieces:
            Downtime.objects.create(shift=sh, line=d.line, mo=d.mo, start_time=s, end_time=e, minutes=max(1, round((e - s).total_seconds() / 60)),
                                    notes=" · ".join(x for x in (d.notes, f"During {during.lower()} (run through)" if during else "") if x), by=d.by)
        d.delete()
        n += 1
    st.config = {**(st.config or {}), "lunchSplitDone": True}
    st.save(update_fields=["config"])
    return n


def add_down(sh, start, end, reason=None):
    """Log a stop as downtime. Planned time (breaks, lunch, start-up) inside it is left out; what remains is
    logged only if it adds up to the Rules > minDown minutes (changeovers are always logged)."""
    if not start or not end or end <= start:
        return None   # nothing to log (a stop that began after its end: a boundary inside a minute)
    if reason == "Changeover":   # a changeover's time leaves out scheduled breaks and lunch, not the start-up allowance
        pieces = minus_planned(start, end, co_planned(sh))
    else:
        pieces = minus_planned(start, end, planned_windows(sh))
    total = sum((e - s).total_seconds() for s, e in pieces) / 60
    if not pieces or (reason != "Changeover" and total < rules()["minDown"]):
        return None
    worked = planned_windows(sh, worked=True) if reason != "Changeover" else []
    d = None
    for s, e, during in split_worked(pieces, worked):
        notes = [f"{sh.stop_what} stopped" if reason != "Changeover" and sh.stop_what and sh.stop_what != sh.line else "",
                 f"During {during.lower()} (run through)" if during else ""]
        d = Downtime.objects.create(shift=sh, line=sh.line, mo=sh.mo.number if sh.mo else "", start_time=s, end_time=e,
                                    minutes=max(1, round((e - s).total_seconds() / 60)), reason=reason,
                                    notes=" · ".join(x for x in notes if x))
        event("downtime", {"line": d.line, "start": s, "end": e, "minutes": d.minutes, "reason": reason})
    return d


def tick(machine, sample, t):
    """One minute of machine data. sample = {"ppm": .., "count": .., "recipe": .., "run": True/False} or None when
    the feed is offline. "run" is the machine's run signal (High/Low) when it has one; without it the line counts
    as stopped at or below the stop speed."""
    ls, _ = LineState.objects.get_or_create(machine=machine)
    ls.last_tick = t
    sh = ShiftRun.objects.select_for_update().filter(machine=machine, active=True).select_related("mo").first()
    if sh and sample is None and not (sh.person_id or sh.mo_id or sh.co) and rules().get("autoRuns", True) is not False \
            and sh.machine_id and t > log_window(sh, t)["e"]:
        # its window is over with no machine data and nobody on it (a line with no feed): close it, and don't start
        # the next window's log until readings come (or someone starts a shift)
        close_log(sh, log_window(sh, t)["e"])
        sh = None
    if sh:
        sh = roll_over(sh, t)   # its window (shift, or the time between shifts) is over: the next window's log
        if sh:
            left_at_change(sh, t)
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
                from .ticketstops import stop_ended
                stop_ended(sh, sh.stop_start)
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
    pl = to_number(sample.get("pleats"))   # the machine's own pleats per filter, when it reports it
    reading = PpmReading.objects.create(machine=machine, line=machine.name, shift=sh, t=t, ppm=ppm, planned=planned, run=running,
                                        recipe=recipe, pleats=pl if pl and 0 < pl < 10000 else None)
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
        if sh.co and not sh.co.get("cleared") and (c == 0 or (sh.last_count is not None and c < sh.last_count)):
            sh.co = {**sh.co, "cleared": ms(t)}   # the counter was cleared during the changeover (Finish checks it)
        if sh.last_count is not None:
            # went down: the counter was reset (or rolled over), so what it reads now was made since then
            units = c - sh.last_count if c >= sh.last_count else c
            if c < sh.last_count:
                # keep what it read before the drop: a logger or gateway restarting can send 0 (or a low value) for a
                # minute or two and then the true total again, which isn't a reset
                # (plus what's counted meanwhile, so a glitch to a low value isn't counted twice)
                sh.count_drop = max(sh.last_count, sh.count_drop or 0) + units
            elif sh.count_drop is not None:
                if c >= sh.count_drop:
                    units = c - sh.count_drop   # back at or past the reading before the drop: only what's new counts
                    sh.count_drop = None
                elif c > sh.last_count:
                    sh.count_drop = None        # counting up again from a real reset
            cap = sample.get("countCap")
            if cap is not None and units > cap:   # a belt line's counter jumped (hmi/belt.py): not filters made
                notify(f"{machine.name}: the counter jumped from {sh.last_count:,} to {c:,}, far more than the line can make. "
                       f"Not counted: counting goes on from {c:,}.", "machine")
                units = 0
        sh.last_count = c
    elif not machine.count_from_speed:
        pass   # no counter, and counting from the speed is off for this machine (Maintenance › Machines)
    else:
        sh.acc += ppm
        per = reading.pleats if reading.pleats and units_of(machine) == "ppm" else pleats_for(sh)   # the machine's own pleat count first
        units = int(sh.acc // per) if per > 0 else 0
        sh.acc = sh.acc - units * per if per > 0 else 0.0
    from . import autolink
    held = autolink.ink_watch(sh, recipe, t, units) or recipe_watch(sh, recipe, t, units)
    if units > 0:
        reading.units = units
        reading.save(update_fields=["units"])
        sh.count += units
        if sh.mo and held:
            pass   # made on another recipe than the MO's: kept in sh.rx for the MO it turns out to be
        elif sh.mo:
            stagework.add_made(sh.machine, sh.mo_id, units)
            sh.mo_count += units
        elif sh.co and sh.co.get("step", 0) >= 2:
            co_units(sh, units, recipe, t)   # during a changeover: every filter counted goes to an MO
    if running or (sh.mo_id and not sh.person_id):   # (stopped: only an MO nobody is running can change, when its recipe did)
        was = sh.mo, sh.mo_start, sh.mo_count, sh.rx
        try:   # the scheduled MO this machine turns out to be running (never stops the minute)
            with transaction.atomic():
                autolink.link(sh, recipe, t, units)
        except Exception:  # noqa: BLE001
            log.exception("linking the scheduled MO")
            sh.mo, sh.mo_start, sh.mo_count, sh.rx = was
    if not running:
        if co and sh.co and (sh.co.get("runSince") or not sh.co.get("stopped")):
            sh.co = {**sh.co, "stopped": True}   # stopped to change over: from now on, running again means it's done
            sh.co.pop("runSince", None)   # a short run: the changeover goes on (its filters were counted all the same)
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
            was = recipe_before(sh, sh.stop_start) if r.get("rxStopCo") and not co and recipe else ""
            if co:
                add_down(sh, sh.stop_start, end, "Changeover")   # stopped during the changeover
            elif was and was != recipe:   # Rules › rxStopCo: back running on another recipe, so the stop was a changeover
                d = add_down(sh, sh.stop_start, end, "Changeover")
                if d:
                    Downtime.objects.filter(shift=sh, start_time__gte=sh.stop_start, end_time__lte=end, reason="Changeover").update(
                        notes=f"Recipe {was} → {recipe} while stopped", by="Machine data")
                if sh.stop_start <= sh.start + timedelta(minutes=1):
                    changeover_before(sh, sh.start, f"Recipe {was} → {recipe} while stopped")
            elif (end - sh.stop_start).total_seconds() / 60 >= r["minDown"]:
                add_down(sh, sh.stop_start, end)
            from .ticketstops import stop_ended
            stop_ended(sh, sh.stop_start)   # a maintenance request sent during it gets its downtime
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
                sh.co = {**sh.co, "ranAt": since}
                sh.state, co = "running", False
                sh.qc_after_co, sh.qc_due_at = True, ran
                event("co_ran", {"line": sh.line, "at": since})
                notify(f"{sh.line} is running: the changeover's time ended at {fmt_t(ran)}. "
                       "Finish the changeover (steps and next MO) on the kiosk.", "co", lines=[sh.line])
        if not co:
            sh.state = "running"
            if sh.qc_after_co and not sh.qc_due_at:   # first running minute after a changeover: QC is due now
                sh.qc_due_at = t - timedelta(minutes=1)
    sh.save(update_fields=["count", "mo_count", "acc", "last_count", "count_drop", "stop_start", "state", "qc_due_at", "qc_after_co", "stop_what", "co", "rx"])
    try:   # the misprint indicator: the machine's count against the inkjet's (never stops the minute)
        from . import inkjet
        inkjet.watch(sh, config(), t)
    except Exception:  # noqa: BLE001
        log.exception("inkjet misprint check")


def co_units(sh, units, recipe, t):
    """Filters counted during a changeover (after End order). Every one goes to an MO; nothing is a test piece.
    - Inkjet-only changeover (same filter, the line keeps running): the new MO's, from the tap on changeover.
    - Full changeover: the machine's recipe decides. On the old MO's recipe it's still the old filter (running out):
      the old MO's. On any other recipe it's the new filter: the new MO's. With no recipe reported, the tap decides:
      the new MO's.
    Before the next MO is picked, whether it's an inkjet changeover isn't known yet: filters on the old recipe are
    kept aside ("sameRx") and settled at Finish; the new MO's are held ("pending") and given to it at Finish."""
    co = dict(sh.co)
    old_rx = co.get("oldRecipe")
    same = bool(recipe and old_rx and recipe == old_rx)
    if co.get("newMo"):
        if co.get("inkjet") or co.get("rxSame") or not same:   # the recipe can't tell old from new: the tap does
            stagework.add_made(sh.machine, co["newMo"], units)
            co["made"] = int(co.get("made") or 0) + units
        else:
            co_to_old(sh, co, units, t)
    elif same:
        co["sameRx"] = int(co.get("sameRx") or 0) + units
    else:
        co["pending"] = int(co.get("pending") or 0) + units
    sh.co = co


def co_to_old(sh, co, units, t):
    """Filters the old MO's recipe made after End order (a full changeover running out the old filter): the old MO's,
    on its run's record too."""
    from plant.models import MO
    old = MO.objects.filter(pk=co.get("oldMo")).first() if co.get("oldMo") else None
    if not old or units <= 0:
        return
    stagework.add_made(sh.machine, old.pk, units)
    run = MoRun.objects.filter(shift=sh, mo=old.number).order_by("-end_time", "-id").first()
    if run:
        MoRun.objects.filter(pk=run.pk).update(qty=F("qty") + units, machine_qty=F("machine_qty") + units, end_time=max(run.end_time, t))
    co["oldMade"] = int(co.get("oldMade") or 0) + units


RECIPE_CONFIRM = 2   # minutes in a row on another recipe before the MO is taken to have ended


def recipe_watch(sh, recipe, t, units):
    """The machine reports the recipe it runs. The MO's recipe is the one the machine ran when the MO began; a change
    to another recipe (2 minutes in a row, so a glance at another recipe doesn't count) means the old filter isn't
    being made any more: the MO's time ends at the change, and what is made from then on is held for the next MO
    (given to it when it's scanned or the changeover finishes). An inkjet-only change keeps the recipe, so it's
    timed as before. Returns True when this minute's units are held."""
    if sh.co:   # during a changeover: when the machine left the old filter's recipe (the full changeover's switch)
        co = sh.co
        if recipe and co.get("step", 0) >= 2 and co.get("oldRecipe") and recipe != co["oldRecipe"] and not co.get("recipeAt"):
            sh.co = {**co, "recipeAt": ms(t - timedelta(minutes=1))}
        return False
    if not recipe or not sh.mo_id:
        return False
    rx = dict(sh.rx or {})
    from .recipes import recipe_ok, recipe_wrong
    if rx.get("mo") != sh.mo_id:
        if recipe_wrong(sh.mo.part, sh.line, recipe):
            # the machine isn't on the recipe set for this filter (its information sheet): nothing counts for the MO
            # until it is (what's made meanwhile is held, as after a recipe change: it goes to this MO once the right
            # recipe runs, or to the MO scanned next)
            sh.rx = {"mo": sh.mo_id, "recipe": "", "check": True, "to": recipe, "n": 1, "off": True, "held": units,
                     "changed": ms(t - timedelta(minutes=1))}
            notify(f"{sh.line} is running recipe {recipe}, which isn't the recipe for MO {sh.mo.number} ({sh.mo.part}). Nothing counts "
                   f"for the MO until the right recipe is loaded; what's made meanwhile is held.", "co", lines=[sh.line])
            return True
        sh.rx = {"mo": sh.mo_id, "recipe": recipe}   # the recipe this MO runs with (right, or none set for it: learned)
        return False
    if rx.get("check") and recipe_ok(sh.mo.part, sh.line, recipe):
        rx["recipe"] = recipe   # the right recipe is loaded now: the MO runs with it
    if recipe == rx.get("recipe"):
        if rx.get("off"):   # back on the MO's recipe: what was held is this MO's after all
            held = int(rx.get("held") or 0)
            if held:
                stagework.add_made(sh.machine, sh.mo_id, held)
                sh.mo_count += held
        sh.rx = {"mo": sh.mo_id, "recipe": recipe, **({"auto": True} if rx.get("auto") else {})}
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


def next_mo(sh, mo, at, made):
    """The log goes from its MO to `mo` at `at`: the old one's run is recorded with its count, and the `made` filters
    that are the new one's (given to no MO yet) go to it. The caller saves the log."""
    MoRun.objects.create(shift=sh, line=sh.line, mo=sh.mo.number, item=sh.mo.part, qty=sh.mo_count, start_time=sh.mo_start or sh.start, end_time=at)
    if made:
        stagework.add_made(sh.machine, mo.pk, made)
    sh.mo, sh.mo_start, sh.mo_count, sh.rx = mo, at, made, None


def recipe_since(sh, after=None):
    """The recipe the machine is on and since when, from this log's minute readings (after `after` only, when given):
    {"recipe", "at", "made" (filters counted since), "whole" (it was already on it when the log began)}, or None when
    the machine doesn't report one."""
    log_ = PpmReading.objects.filter(shift=sh)
    if after:
        log_ = log_.filter(t__gt=after)
    recipe = log_.exclude(recipe="").order_by("-t").values_list("recipe", flat=True).first()
    if not recipe:
        return None
    other = log_.exclude(recipe__in=("", recipe)).order_by("-t").values_list("t", flat=True).first()
    if other:
        log_ = log_.filter(t__gt=other)
    first = log_.filter(recipe=recipe).order_by("t").values_list("t", flat=True).first()
    if not first:
        return None
    return {"recipe": recipe, "at": max(first - timedelta(minutes=1), sh.start), "whole": not other,
            "made": int(log_.filter(t__gte=first).aggregate(n=Sum("units"))["n"] or 0)}


def check_recipe(p, machine, mo, ctx):
    """Someone says the machine runs this MO: ask when the recipe it reported in the last 5 minutes is another filter's
    (recipes.names_another). Going on anyway is logged."""
    from .recipes import names_another
    loaded = (PpmReading.objects.filter(line=machine.name, t__gte=ctx.now - timedelta(minutes=5), t__lte=ctx.now).exclude(recipe="")
              .order_by("-t").values_list("recipe", flat=True).first())
    if not mo or not loaded or not names_another(mo.part, machine.name, loaded):
        return
    if str(p.get("rxOk") or "") != "1":
        raise Confirm(f"{machine.name} is on recipe {loaded}, but MO {mo.floor_number} is {mo.part}. Is this the right MO?", "rxOk", "Yes, it's the right MO")
    audit(ctx, f"{machine.name}: MO {mo.number} ({mo.part}) picked with recipe {loaded} loaded, confirmed by {ctx.by}")


def recipe_before(sh, t):
    """The last recipe the machine reported at or before t on this log ("" when it reported none). A stop carried on from the log before (it
    began as this one did): the last one on that line before it, up to a day back."""
    was = PpmReading.objects.filter(shift=sh, t__lte=t).exclude(recipe="").order_by("-t").values_list("recipe", flat=True).first()
    if not was and t <= sh.start + timedelta(minutes=1):
        was = (PpmReading.objects.filter(line=sh.line, t__lte=t, t__gt=t - timedelta(days=1)).exclude(recipe="").order_by("-t")
               .values_list("recipe", flat=True).first())
    return was or ""


def changeover_before(sh, start, notes):
    """A stop that turned out to be a changeover had begun on the log before: that log's part of it, cut at the shift change with no reason
    yet, is Changeover too (and the part before that, when it ran over two). A reason someone gave stays."""
    at = start
    while True:
        d = (Downtime.objects.filter(line=sh.line, end_time__gte=at - timedelta(minutes=1), end_time__lte=at + timedelta(minutes=1), start_time__lt=at)
             .exclude(shift=sh).order_by("-end_time").first())
        if not d or d.reason:
            return
        d.reason, d.by, d.notes = "Changeover", "Machine data", " · ".join(x for x in (d.notes, notes) if x)
        d.save(update_fields=["reason", "by", "notes"])
        at = d.start_time


def close_stop(sh, t):
    if sh.stop_start:
        if (t - sh.stop_start).total_seconds() / 60 >= rules()["minDown"]:
            add_down(sh, sh.stop_start, t)
            from .ticketstops import stop_ended
            stop_ended(sh, sh.stop_start)   # a maintenance request sent during it gets its downtime
        sh.stop_start = None
        sh.stop_what = ""


def shift_stats(sh):
    """A log's minutes, running and stopped, from the machine's minute readings (planned stops out). On a finished log a minute with no reading
    in a logged stop counts as stopped too: a machine switched off for the rest of the shift sends nothing, but it was down."""
    if not sh:
        return {"mins": 0, "run": 0, "down": 0, "uptime": 100}
    win = planned_windows(sh)
    n = r = 0
    if not sh.active and sh.end:
        stops = [(max(a, sh.start), min(b, sh.end)) for a, b in Downtime.objects.filter(shift=sh).values_list("start_time", "end_time") if b]
        have = {t.replace(second=0, microsecond=0) for t in PpmReading.objects.filter(shift=sh).values_list("t", flat=True)} if stops else ()
        off = set()
        for a, b in stops:
            t = a.replace(second=0, microsecond=0) + timedelta(minutes=1)
            while t <= b:
                if t not in have and not any(x < t <= y for x, y in win):
                    off.add(t)
                t += timedelta(minutes=1)
        n = len(off)
    for t, running in PpmReading.objects.filter(shift=sh).values_list("t", "run"):
        if not running and any(a < t <= b for a, b in win):
            continue  # stopped for a planned break or start-up: not downtime
        n += 1
        r += bool(running)
    return {"mins": n, "run": r, "down": n - r, "uptime": round(r / n * 100) if n else 100}


def uptime_down(st):
    """A log's uptime % and downtime minutes as kept and listed: none (shown as —) when it has no machine readings
    at all (a line with no feed), rather than 100% up."""
    return (st["uptime"], st["down"]) if st["mins"] else (None, None)


# every record that names a machine or line as text (tests/test_rename_machine.py checks no model is missing)
RENAMED = (("hmi.ShiftRun", "line"), ("hmi.PpmReading", "line"), ("hmi.Downtime", "line"), ("hmi.QCCheck", "line"),
           ("hmi.RollTag", "line"), ("hmi.ShiftNote", "line"), ("hmi.MoRun", "line"), ("hmi.MachineError", "line"), ("hmi.ErrorFix", "line"), ("hmi.QualityIssue", "line"),
           ("hmi.Ticket", "machine"), ("hmi.Ticket", "line"), ("hmi.PMTask", "machine"), ("hmi.RollTagPhoto", "line"),
           ("hmi.DataSource", "line"), ("hmi.AutoQC", "line"), ("hmi.InboundRecord", "line"), ("hmi.AlertLog", "line"),
           ("hmi.PlannedTime", "line"), ("hmi.ChangeoverPiece", "line"), ("supervisor.HistoryEdit", "line"),
           ("maintenance.InventoryMove", "machine"), ("maintenance.Asset", "machine"), ("maintenance.Meter", "machine"),
           ("maintenance.ErrorPart", "line"), ("instructions.Ack", "machine"), ("instructions.Done", "machine"), ("instructions.Capture", "machine"), ("instructions.TsRun", "line"), ("packkiosk.PalletTag", "line"), ("sensors.Sensor", "machine"),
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
    # settings kept by the machine's name: its own checklists, inkjet set-up and target
    st = PlantSettings.load()
    c, moved = st.config or {}, False
    maps = [m for m in (c.get("machineLists") or {}).values() if isinstance(m, dict)]
    maps += [m for m in (c.get("inkjet"), c.get("targets")) if isinstance(m, dict)]
    for m in maps:
        if old in m:
            m[new] = m.pop(old)
            moved = True
    if moved:
        st.config = c
        st.save(update_fields=["config"])
    from plant import specs as on_file   # each filter's own speed on the machine (Quality › Filter catalog)
    from plant.models import FilterModel3D
    for x in FilterModel3D.objects.filter(spec__has_key="speedBy"):
        by = dict((x.spec or {}).get("speedBy") or {})
        if old in by:
            by[new] = by.pop(old)
            on_file.save(x, speedBy=by)


# ------------------------------------------------------------------ commands
# The handlers are in hmi/commands/ (one module per topic); the registry, and helpers several of them share, are here.
CMD, ROLE = {}, {}


def cmd(name, role="user"):
    # a role that isn't "user", "none" or a permission key would skip the permission check in execute() (bug 11)
    assert role in ("user", "none") or role in perms.PERMS, f"@cmd({name!r}): unknown permission {role!r}"

    def deco(fn):
        CMD[name], ROLE[name] = fn, role
        return fn
    return deco


def refresh_schedule(by):
    from scheduler.engine import refresh_floor_queue
    refresh_floor_queue(by=by)


def take_rolls(p, mo):
    """Rolls used on this order in this run, as the operator entered it: required (Supervisor › Rules › rollsLog) unless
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


def valid_date(s):
    from datetime import date
    try:
        return date.fromisoformat(s) if s and re.match(r"^\d{4}-\d{2}-\d{2}$", s) else None
    except ValueError:
        return None


LISTS = ["reasons", "safety", "pm", "issueTypes", "equipment"]


def _list(k):
    need(k in LISTS, "Unknown list.")
    st = settings_obj()
    return st, st.config[k]


def _date(v, what):
    from datetime import date as _date
    try:
        return _date.fromisoformat(str(v or "").strip())
    except ValueError:
        raise Need(f"Pick the {what} date.")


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
    from plant import practice
    if role in practice.SERVER_PERMS and practice.on():
        return {"ok": False, "error": "This changes the server itself, so it is not available in the practice plant. Go back to the live plant first."}
    token = _running.set(name)
    try:
        with transaction.atomic():
            r = fn(p or {}, ctx) or {}
        PlantSettings.bump()
        return {"ok": True, **r}
    except Need as e:
        return {"ok": False, "error": str(e), **({"confirm": {"key": e.key, "yes": e.yes}} if isinstance(e, Confirm) else {})}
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


# importing the command modules registers their commands. They import what they use from here, so this stays last.
from .commands import (calendar, changeover, connections, floor, machines, orders_people, parts,  # noqa: E402,F401
                       pending, settings, shifts, sources_alerts)
# names other code (kiosk, Scheduler, Quality, the ticker, tests) still reaches as engine.X
from .commands.changeover import nothing_scheduled, run_scrap  # noqa: E402,F401
from .commands.connections import _which_db  # noqa: E402,F401
from .commands.floor import machine_choices, qc_review, split_machine, ticket_note  # noqa: E402,F401
from .commands.machines import machine_params, tag_param, tag_systems  # noqa: E402,F401
from .commands.orders_people import apply_paycom, apply_people, import_mos, left_out, s2k_on, s2k_rows  # noqa: E402,F401
from .commands.parts import _first_row, _spec_number, pull_drawing, refresh_part, specs_from_library  # noqa: E402,F401
from .commands.shifts import handoffs  # noqa: E402,F401
from . import pull  # noqa: E402,F401  (pullDone)
