"""Admin › Shifts: shifts, day variants and breaks."""
from datetime import timedelta

from hmi.engine import Need, TIME_RE, _date, audit, cmd, need, refresh_schedule
from plant.models import Machine, Shift, ShiftBreak


def _shift(i):
    sh = list(Shift.objects.all())
    need(0 <= int(i) < len(sh), "Shift not found.")
    return sh[int(i)]


@cmd("shiftAdd", "schedule.edit")
def shift_add(p, ctx):
    from django.utils import timezone as _tz
    s = Shift.objects.create(name=f"Shift {Shift.objects.count() + 1}", start="23:00", end="06:00", days=[1, 2, 3, 4, 5], sort=Shift.objects.count(),
                             created_on=_tz.localdate())   # not worked on the days before it was added
    for m in Machine.objects.all():
        m.shifts.add(s)
    audit(ctx, "Added a shift")


@cmd("shiftSet", "schedule.edit")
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


@cmd("shiftDel", "schedule.edit")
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


@cmd("varAdd", "schedule.edit")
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


@cmd("varSet", "schedule.edit")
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


@cmd("varBreak", "schedule.edit")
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


@cmd("varDel", "schedule.edit")
def var_del(p, ctx):
    v = _variant(p)
    name = v.name
    v.delete()
    audit(ctx, f"Removed seasonal variant {name}")
    refresh_schedule("a shift change")


def _mins_to_hm(mins):
    mins %= 1440
    return f"{mins // 60:02d}:{mins % 60:02d}"


@cmd("breakAdd", "schedule.edit")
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


@cmd("breakSet", "schedule.edit")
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


@cmd("breakDel", "schedule.edit")
def break_del(p, ctx):
    s = _shift(p.get("s"))
    brs = list(s.breaks.all())
    need(0 <= int(p.get("b", -1)) < len(brs), "Break not found.")
    b = brs[int(p["b"])]
    b.delete()
    audit(ctx, f"Removed {b.label} from {s.name}")
    refresh_schedule("a break change")
