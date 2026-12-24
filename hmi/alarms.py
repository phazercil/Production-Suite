"""Alarms from a report table with one value per row (the Mec-Vil loggers), on any line whose inputs are wired in the
Connector builder:
  - "Alarm active" (1 while the machine has an active alarm, 0 when clear): each 1 → 0 is a period in alarm, kept in
    the machine errors table (source "alarm"). The value is repeated every few minutes, so a period starts and ends
    at the row where the value changed, not at the newest row. When the data stops coming the period ends at the last
    minute read, and a new one starts if it's still on when data returns: time with no data is never time in alarm;
  - "Alarm code" (a row each time an alarm comes on) or "Alarm code and text" ("1005: REPAIR OPEN 74FC1"): each row
    is an alarm event (source "log"), with the description when the machine sends one (never another line's). Code 0
    is a real alarm. Alarms already on when a logger starts aren't sent as events, so a period can have none: it
    shows as "Alarm (no code reported)".
Events and periods attach to downtime like any machine error (machineerrors.for_downtime); the operator still picks
the downtime reason."""
import re
from datetime import timedelta

from . import machinedata
from .models import MachineError

NO_CODE = "Alarm (no code reported)"
EVENT_SLACK = timedelta(seconds=15)   # an alarm's code can be logged just before the lamp's own row


def split(v):
    """'1005: REPAIR OPEN 74FC1' → ('1005', 'REPAIR OPEN 74FC1'); a bare code → (code, '')."""
    t = machinedata.text(v, 300)
    m = re.match(r"^\s*(-?\d+)\s*[:\-–]\s*(.*)$", t)
    return (m.group(1), m.group(2).strip()) if m else (t, "")


def collect(m, s, prev, t):
    """One minute of a line's alarms. Returns (state to keep, what the screens show)."""
    fields = machinedata.slot_fields(m)
    x = dict(prev or {})
    cur = MachineError.objects.filter(line=m.name, source="alarm", end__isnull=True).order_by("-start").first()
    if s is None:
        if not x.get("quiet"):   # the data stopped: how long it stays in alarm from here isn't known, so it isn't counted
            x["quiet"], x["show"] = True, {}
            if cur:
                cur.end = max(cur.start, t - timedelta(minutes=1))
                cur.save(update_fields=["end"])
        return x, x.get("show") or {}
    from .belt import _keep, _mark
    ev = "alarmText" if "alarmText" in fields else "alarmOn" if "alarmOn" in fields else None
    if ev:
        rows, mark = machinedata.rows_since(m, ev, _mark(x.get("evMark")))
        x["evMark"] = _keep(mark)
        for _, when, v in rows:
            if v is None or machinedata.text(v) == "":
                continue
            code, words = split(v) if ev == "alarmText" else (machinedata.text(v, 80), "")
            MachineError.objects.create(machine=m, line=m.name, start=when or t, end=when or t, code=code[:80], text=words[:300], source="log")
    if "alarm" in fields:
        back = x.pop("quiet", False)
        raw = (s.get("extra") or {}).get("alarm")
        on = machinedata.signal(raw) if raw is not None else None

        def start(at):
            return MachineError.objects.create(machine=m, line=m.name, start=at, code="", text="In alarm", source="alarm")

        def stop(at):
            cur.end = max(cur.start, at)
            cur.save(update_fields=["end"])
        rows, mark = machinedata.rows_since(m, "alarm", _mark(x.get("alMark")))   # each change, so a short alarm has its time too
        x["alMark"] = _keep(mark)
        for _, when, v in rows:
            now_on = machinedata.signal(v)
            if now_on is None:
                continue
            on = now_on   # (read after the minute's newest value, so it's the later one)
            if on and not cur:
                cur = start(when or t)
            elif not on and cur:
                stop(when or t)
                cur = None
        if on and not cur:   # on already when the reading started, or still on when the data came back
            start(t if back else machinedata.changed_at(m, "alarm", raw) or t)
        elif on is False and cur:
            stop(machinedata.changed_at(m, "alarm", raw) or t)
    x["show"] = current(m)
    return x, x["show"]


def current(m):
    """The line's alarm now: {"since", "code", "text"} while in alarm (the latest event in the period), else {}."""
    from plant.util import ms
    cur = MachineError.objects.filter(line=m.name, source="alarm", end__isnull=True).order_by("-start").first()
    if not cur:
        return {}
    from .machineerrors import hide_off
    last = hide_off(MachineError.objects.filter(line=m.name, source="log", start__gte=cur.start - EVENT_SLACK)).order_by("-start").first()
    return {"since": ms(cur.start), "code": last.code if last else "", "text": (last.text if last else "") or ("" if last else NO_CODE)}
