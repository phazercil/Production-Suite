"""Planned (preventive) maintenance: Maintenance › PM schedule.

A PM task is a job on a machine (or other equipment) done every so many days, run hours or filters made:
"Grease the pleater chain every 80 run hours", "Change the glue filter every 25,000 filters", "Check the
compressor drain every 7 days". Run hours are the minutes the machine's own readings say it was running
(hmi_ppm.run); filters made are its counted units. Equipment that isn't a machine with readings can only go by days.

When a task falls due the server opens a maintenance request for it (type "PM · <task>"), so it shows on every
Maintenance page with the other requests, and the people ticked for it in Admin › Alerts are told. Completing that
request starts the count again from then. A task can also be logged done early (Maintenance › PM schedule), which
is kept the same way: a completed request for the task.
"""
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import Count, Sum

from .models import PMTask, PpmReading, Ticket, TicketNote

UNITS = dict(PMTask.UNITS)
SOON = 0.85          # a task is "due soon" once 85% of its interval is used
RATE_DAYS = 14       # how far back to look for how fast a machine uses up run hours / filters


def is_machine(name):
    from plant.models import Machine
    return Machine.objects.filter(name=name).exists()


def start_of(task):
    """Where the count starts: when it was last done, or when it was added."""
    return task.last_done or task.created


def day_of(task, t):
    """The day a time counts as, for whole-day PMs: its date, except that for an operator's task on a machine, a time
    in a shift (or within 30 minutes after one ends: End shift pressed just after midnight) counts as the day that
    shift started, so 2nd shift's End shift is the same day whenever it's pressed."""
    from plant.util import local
    if task.operator_at and is_machine(task.machine):
        from plant.models import Machine
        from .engine import machine_window
        m = Machine.objects.filter(name=task.machine).first()
        if m:
            w = machine_window(m, t - timedelta(minutes=30))
            if not w["noShift"]:
                return local(w["s"]).date()
    return local(t).date()


def used(task, now, start=None):
    """How much of the interval is used since the task was last done: days, run hours or filters. Whole days count by
    calendar day (day_of), so "every 1 day" is due on the next day's shift whatever time it was done; part days count
    by the clock."""
    a = start or start_of(task)
    if task.unit == "days":
        if start is None and float(task.every or 0) >= 1 and float(task.every).is_integer():
            return float(max(0, (day_of(task, now) - day_of(task, a)).days))
        return max(0.0, (now - a).total_seconds() / 86400)
    if task.unit == "meter":   # a meter (Maintenance › Assets): how far it moved since the task was last done
        m = task.meter
        if not m:
            return 0.0
        if start is not None:   # (for the rate: the readings since then)
            from maintenance.models import MeterReading
            first = MeterReading.objects.filter(meter=m, t__gte=start).order_by("t").first()
            return max(0.0, m.value - first.value) if first else 0.0
        return max(0.0, m.value - (task.meter_at if task.meter_at is not None else m.value))
    qs = PpmReading.objects.filter(line=task.machine, t__gte=a, t__lt=now)
    if task.unit == "hours":
        return (qs.filter(run=True).aggregate(n=Count("id"))["n"] or 0) / 60   # one reading per minute
    return float(qs.aggregate(n=Sum("units"))["n"] or 0)


def rate(task, now):
    """Run hours or filters a day, from the last two weeks (None for days, or with no readings)."""
    if task.unit == "days":
        return 1.0
    a = now - timedelta(days=RATE_DAYS)
    r = used(task, now, a) / RATE_DAYS
    return r or None


def status(task, now, open_ticket=None):
    """Everything a PM schedule row shows: used, left, % used, state and an estimate of when it falls due."""
    u = used(task, now)
    every = max(task.every or 0, 0.0001)
    left = every - u
    pct = min(999, round(100 * u / every))
    if open_ticket is not None:
        state = "open"
    elif not task.active:
        state = "off"
    elif left <= 0:
        state = "due"
    elif u >= SOON * every:
        state = "soon"
    else:
        state = "ok"
    eta = None
    if task.active and left > 0:
        r = rate(task, now)
        if r and left / r <= 3650:   # beyond 10 years at this pace: no date (and none past year 9999)
            eta = now + timedelta(days=left / r)
    return {"used": u, "left": left, "pct": pct, "state": state, "eta": eta, "ticket": open_ticket}


def fmt_amount(v, unit, meter=None):
    if unit == "meter":
        return f"{v:,.0f} {meter.unit if meter else 'on the meter'}"
    if unit == "days":
        return f"{v:.1f} days" if abs(v) < 10 and v != int(v) else f"{round(v)} days"
    if unit == "hours":
        return f"{v:.1f} run h" if abs(v) < 10 else f"{round(v):,} run h"
    return f"{round(v):,} filters"


def open_ticket(task):
    return task.tickets.exclude(status="Closed").order_by("-t").first()


def open_request(task, now, by="PM schedule"):
    """Open the maintenance request for a task that has fallen due."""
    from .engine import event, notify
    t = Ticket.objects.create(t=now, line=task.machine if is_machine(task.machine) else "", by=by, machine=task.machine,
                              type=f"PM · {task.title}"[:80], priority=task.priority, pm=task, asset=task.asset, est_hours=task.est_hours,
                              checklist=[{"text": s.strip(), "done": False} for s in (task.steps or "").splitlines() if s.strip()],
                              notes=(f"Planned maintenance, every {fmt_amount(task.every, task.unit, task.meter)}.\n" + (task.steps or "")).strip())
    from maintenance.cmms import reserve_pm_parts
    reserve_pm_parts(t, task, now, by)
    event("maintenance", {"id": t.id, "machine": t.machine, "type": t.type, "priority": t.priority, "pm": task.id})
    notify(f"Planned maintenance due on {task.machine}: {task.title}", "maint", lines=[task.machine], go="maintenance")
    return t


def check(now):
    """Called by the ticker: open a request for every active task that has fallen due and has none open.
    Returns the requests opened."""
    opened = []
    busy = set(Ticket.objects.filter(pm__isnull=False).exclude(status="Closed").values_list("pm_id", flat=True))
    for task in PMTask.objects.filter(active=True, operator_at="").exclude(pk__in=busy):   # the operator's: Start / End shift
        if used(task, now) >= task.every:
            try:
                with transaction.atomic():     # the open_pm key: another process opened it a moment ago
                    opened.append(open_request(task, now))
            except IntegrityError:
                pass
    return opened


def completed(ticket, now, by):
    """A PM request was completed: the task's count starts again."""
    if ticket.pm_id:
        PMTask.objects.filter(pk=ticket.pm_id).update(last_done=now, last_by=str(by)[:120])
        task = PMTask.objects.filter(pk=ticket.pm_id).select_related("meter").first()
        if task and task.meter:   # a meter PM counts again from the meter's value now
            PMTask.objects.filter(pk=task.pk).update(meter_at=task.meter.value)


def shift_name(machine, now):
    """The shift starting or running on the machine now; a little before it starts, that next one."""
    from plant.models import Machine
    from .engine import machine_window
    m = Machine.objects.filter(name=machine).first()
    if not m:
        return None
    w = machine_window(m, now)
    return machine_window(m, w["e"])["name"] if w["noShift"] else w["name"]


def due_on(machine, now, when="start", shift=None):
    """The operator's PM tasks due on this machine at shift start (or end): on that checklist until one is ticked. A task
    set to certain shifts waits for one of them."""
    return [t for t in PMTask.objects.filter(active=True, operator_at=when, machine=machine).select_related("asset", "meter")
            if used(t, now) >= t.every and (not t.shifts or shift in t.shifts)]


def due_at_start(machine, now):
    return due_on(machine, now, "start", shift_name(machine, now))


def break_started(sh, name, now):
    """When the scheduled break of this name started on this log, if it has by now (None if it hasn't, or the shift
    has no break of that name). Break names match ignoring case and spaces (Shut-down, shut-down)."""
    from .engine import planned_windows
    key = "".join(str(name or "").lower().split())
    if not sh or not key:
        return None
    got = [a for a, b, kind in planned_windows(sh, kinds=True) if "".join(str(kind or "").lower().split()) == key and sh.start <= b and a <= now]
    return max(got) if got else None


def due_in_break(sh, now):
    """The operator's PM tasks tied to a scheduled break that has started on this log: shown on the kiosk from the
    break's start until ticked, and on End shift if still not done. A task set to certain shifts waits for one of them."""
    if not sh:
        return []
    return [t for t in PMTask.objects.filter(active=True, operator_at="break", machine=sh.line).select_related("asset", "meter")
            if (not t.shifts or sh.shift_name in t.shifts) and break_started(sh, t.at_break, now) and used(t, now) >= t.every]


def log_ticked(machine, ids, now, by, when="start", shift=None, sh=None):
    """The PM tasks ticked on Start shift, End shift (with the break ones still due) or in a break (sh: the log): each
    logged done (as a completed request, with its history). Their titles."""
    ids = {str(i) for i in ids or []}
    if when == "start":
        due = due_at_start(machine, now)
    elif when == "break":
        due = due_in_break(sh, now)
    else:
        due = due_on(machine, now, when, shift) + due_in_break(sh, now)
    note = {"start": "Done by the operator at the start of the shift", "break": "Done by the operator in the scheduled break"}.get(
        when, "Done by the operator at the end of the shift")
    out = []
    for t in due:
        if str(t.pk) in ids:
            log_done(t, now, by, note)
            out.append(t.title)
    return out


def log_done(task, now, by, note=""):
    """Done without waiting for it to fall due (or its open request completed from here): kept as a completed request."""
    t = open_ticket(task)
    if not t:
        t = Ticket.objects.create(t=now, line=task.machine if is_machine(task.machine) else "", by=by, machine=task.machine,
                                  type=f"PM · {task.title}"[:80], priority=task.priority, pm=task, notes=task.steps or "")
    t.status, t.updated, t.updated_by, t.closed_at = "Closed", now, by, now
    t.save(update_fields=["status", "updated", "updated_by", "closed_at"])
    TicketNote.objects.create(ticket=t, t=now, by=by, kind="closed", text=note or "Completed")
    completed(t, now, by)
    return t


def history(task=None, since=None, limit=300):
    """Completed PM requests, newest first, with whether each was done on time."""
    qs = Ticket.objects.filter(pm__isnull=False, status="Closed").select_related("pm")
    if task:
        qs = qs.filter(pm=task)
    if since:
        qs = qs.filter(closed_at__gte=since)
    return list(qs.order_by("-closed_at")[:limit])
