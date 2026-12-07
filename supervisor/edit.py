"""Corrections to past records from Supervisor › History: shift logs, downtime, QC checks, changeover pieces and MO
runs. Each change is an engine command (permission "Correct history"), and every field changed is kept in
HistoryEdit with who, when, the old and new value and why."""
from datetime import datetime

from django.utils import timezone

from hmi import engine
from hmi.engine import Need, audit, cmd, fmt_t, need
from hmi.models import ChangeoverPiece, Downtime, MoRun, QCCheck, ShiftRun
from plant.models import Person
from plant.util import local

from .models import HistoryEdit

PERM = "history.edit"
KINDS = {"log": ShiftRun, "downtime": Downtime, "qc": QCCheck, "co": ChangeoverPiece, "morun": MoRun}
LABEL = {"log": "Shift log", "downtime": "Downtime", "qc": "QC check", "co": "Changeover", "morun": "MO run"}


def parse_dt(v, what):
    v = str(v or "").strip()
    try:
        d = datetime.fromisoformat(v)
    except ValueError:
        raise Need(f"Pick the {what} date and time.")
    return timezone.make_aware(d) if timezone.is_naive(d) else d


def keep(v, old, what):
    """A date-time from the form (to the minute): the stored time, seconds and all, when the box wasn't changed."""
    if old is not None and str(v or "").strip() == local(old).strftime("%Y-%m-%dT%H:%M"):
        return old
    return parse_dt(v, what)


def show(v):
    if isinstance(v, datetime):
        return local(v).strftime("%m/%d/%Y %I:%M %p")
    if v is None:
        return ""
    return str(v)


def get(kind, pk):
    need(kind in KINDS, "Unknown record.")
    x = KINDS[kind].objects.filter(pk=pk).first()
    need(x, "That record is no longer on file.")
    return x


def log_of(kind, x):
    if kind == "log":
        return x
    return getattr(x, "shift", None)


def restat(sh):
    """A closed log's stored downtime and uptime follow its downtime entries after a correction."""
    if not sh or sh.active:
        return
    down = sum(d.minutes or 0 for d in Downtime.objects.filter(shift=sh))
    n = engine.shift_stats(sh)["mins"]
    sh.down_mins = down
    sh.uptime = max(0, min(100, round((n - down) / n * 100))) if n else 100
    sh.save(update_fields=["down_mins", "uptime"])


def note(ctx, kind, x, changes, why):
    line = getattr(x, "line", "") or ""
    for f, old, new in changes:
        HistoryEdit.objects.create(t=ctx.now, by=ctx.by, kind=kind, obj_id=x.pk, line=line, field=f, old=show(old), new=show(new), why=why)
    if changes:
        audit(ctx, f"Corrected {LABEL[kind].lower()} #{x.pk} on {line}: " + "; ".join(f"{f} {show(o) or '—'} → {show(n) or '—'}" for f, o, n in changes)
              + (f" ({why})" if why else ""))


def setf(x, changes, attr, label, new):
    old = getattr(x, attr)
    same = (old or "") == (new or "") if isinstance(new, str) or new is None else old == new
    if not same:
        changes.append((label, old, new))
        setattr(x, attr, new)


# ------------------------------------------------------------------ the fields of each kind
def edit_downtime(x, p, ch):
    reason = str(p.get("reason") or "").strip()[:120]
    setf(x, ch, "reason", "Reason", reason or None)
    setf(x, ch, "notes", "Notes", str(p.get("notes") or "").strip())
    setf(x, ch, "mo", "MO", str(p.get("mo") or "").strip()[:40])
    a, b = keep(p.get("start"), x.start_time, "start"), keep(p.get("end"), x.end_time, "end")
    need(b >= a, "The end is before the start.")
    moved = (a, b) != (x.start_time, x.end_time)
    setf(x, ch, "start_time", "Start", a)
    setf(x, ch, "end_time", "End", b)
    if moved:   # (an untouched stop keeps its minutes as they were counted)
        setf(x, ch, "minutes", "Minutes", round((b - a).total_seconds() / 60))


def shift_names(current=""):
    """The shifts a record can be put on: the plant's shifts, No shift (between shifts), and the one it has now if
    that is an older name, so a pick from the list can't be mistyped."""
    from plant.models import Shift
    return list(dict.fromkeys([*Shift.objects.order_by("sort", "start").values_list("name", flat=True), engine.NO_SHIFT,
                               *([current] if current else [])]))


def pick_shift(x, p):
    v = str(p.get("shift_name") or "").strip()[:60]
    need(v in shift_names(x.shift_name), "Pick the shift from the list.")
    return v


def edit_log(x, p, ch):
    who = str(p.get("operator") or "").strip()[:120]
    if who != (x.user_name or ""):
        person = Person.objects.filter(name=who).first() if who else None
        ch.append(("Operator", x.user_name, who))
        x.user_name, x.person = who, person
    setf(x, ch, "shift_name", "Shift", pick_shift(x, p))
    try:
        count = int(float(p.get("count") or 0))
    except ValueError:
        raise Need("Type the units as a number.")
    need(count >= 0, "Units can't be below 0.")
    setf(x, ch, "count", "Units", count)
    a = keep(p.get("start"), x.start, "start")
    setf(x, ch, "start", "Start", a)
    if not x.active:
        b = keep(p.get("end"), x.end, "end")
        need(b > a, "The end is before the start.")
        need(b <= timezone.now(), "The end hasn't happened yet.")
        setf(x, ch, "end", "End", b)
    setf(x, ch, "issues", "Start-of-shift issue", str(p.get("issues") or "").strip())
    setf(x, ch, "end_issues", "End-of-shift issue", str(p.get("end_issues") or "").strip())


def edit_qc(x, p, ch):
    import re

    from hmi import qc
    from plant.models import part_key
    items = qc.items_for(x.shift.machine.stage if x.shift and x.shift.machine else "s1")
    try:
        vals = qc.parse(items, p)
    except ValueError as e:
        raise Need(str(e))
    item = re.sub(r"\s+", "", str(p.get("item") if p.get("item") is not None else x.item)).upper()[:40]
    need(item, "Enter the part (filter number) the check was for: it's judged against that part's drawing.")
    setf(x, ch, "item", "Part", item)
    engine.refresh_part(item, force=True)   # the drawing as it is now
    ok, fails = qc.judge(items, vals, {**engine.spec_for(part_key(item)), "item": item})
    old_vals = dict(x.values or {}) or {k: getattr(x, k) for k in ("len", "wid", "ph", "sbl", "sbr", "glue", "cut", "scrap")}
    for it in items:
        k = it["key"]
        if str(old_vals.get(k, "")) != str(vals.get(k, "")):
            ch.append((it["label"], old_vals.get(k, ""), vals.get(k, "")))
    for k in ("len", "wid", "ph", "sbl", "sbr"):
        setattr(x, k, vals.get(k))
    x.glue, x.cut = vals.get("glue", ""), vals.get("cut", "")
    setf(x, ch, "scrap", "Scrap", int(vals.get("scrap") or 0))
    x.values, x.fails = vals, fails
    setf(x, ch, "passed", "Result", ok)
    review = str(p.get("review") or "")
    need(review in ("", "pending", "approved", "disapproved"), "Pick a review status.")
    if not ok and not review:
        review = "pending"
    setf(x, ch, "review", "Review", review)
    setf(x, ch, "by", "Checked by", str(p.get("by") or x.by).strip()[:120])
    setf(x, ch, "late_reason", "Late reason", str(p.get("late_reason") or "").strip())


def edit_co(x, p, ch):
    setf(x, ch, "by", "Who", str(p.get("by") or "").strip()[:120])
    setf(x, ch, "shift_name", "Shift", pick_shift(x, p))
    a, b = keep(p.get("start"), x.start, "start"), keep(p.get("end"), x.end, "end")
    need(b >= a, "The end is before the start.")
    moved = (a, b) != (x.start, x.end)
    setf(x, ch, "start", "Start", a)
    setf(x, ch, "end", "End", b)
    if moved:
        setf(x, ch, "minutes", "Minutes", round((b - a).total_seconds() / 60))
    setf(x, ch, "ended", "How it ended", str(p.get("ended") or "").strip()[:40])
    setf(x, ch, "note", "Note", str(p.get("note") or "").strip())


def edit_morun(x, p, ch):
    setf(x, ch, "mo", "MO", str(p.get("mo") or "").strip()[:40])
    setf(x, ch, "item", "Item", str(p.get("item") or "").strip()[:40])
    for f, lbl in (("qty", "Qty"), ("scrap", "Scrap")):
        try:
            n = int(float(p.get(f) or 0))
        except ValueError:
            raise Need(f"Type the {lbl.lower()} as a number.")
        need(n >= 0, f"{lbl} can't be below 0.")
        setf(x, ch, f, lbl, n)
    a, b = keep(p.get("start"), x.start_time, "start"), keep(p.get("end"), x.end_time, "end")
    need(b >= a, "The end is before the start.")
    setf(x, ch, "start_time", "Start", a)
    setf(x, ch, "end_time", "End", b)


EDIT = {"downtime": edit_downtime, "log": edit_log, "qc": edit_qc, "co": edit_co, "morun": edit_morun}


@cmd("histEdit", PERM)
def hist_edit(p, ctx):
    kind = p.get("kind")
    x = get(kind, p.get("id"))
    ch = []
    EDIT[kind](x, p, ch)
    if not ch:
        return {"msg": "Nothing changed."}
    x.save()
    note(ctx, kind, x, ch, str(p.get("why") or "").strip())
    if kind == "log" and any(c[0] in ("Start", "End") for c in ch):
        from .build import planned_rebuild
        planned_rebuild(x)          # its planned time (for Grafana) follows the new start and end
    restat(log_of(kind, x))
    return {"msg": f"{LABEL[kind]} corrected: {len(ch)} change{'s' if len(ch) != 1 else ''}."}


BATCH_MAX = 500


@cmd("downBatch", PERM)
def down_batch(p, ctx):
    """Supervisor › Downtime › Set the reason of every ticked stop at once. Each stop's change is kept in its history
    (who, when, the old and new reason, why), the same as editing them one by one."""
    ids = [int(x) for x in (p.get("ids") or []) if str(x).isdigit()][:BATCH_MAX]
    need(ids, "Tick the stops to change first.")
    reason = str(p.get("reason") or "").strip()[:120]
    need(reason, "Pick the reason to give them.")
    why = str(p.get("why") or "").strip()
    changed, logs = 0, set()
    for x in Downtime.objects.select_for_update().filter(pk__in=ids):
        ch = []
        setf(x, ch, "reason", "Reason", reason)
        if ch:
            x.save(update_fields=["reason"])
            note(ctx, "downtime", x, ch, why)
            changed += 1
            logs.add(x.shift_id)
    for sh in ShiftRun.objects.filter(pk__in=[i for i in logs if i]):
        restat(sh)
    return {"msg": f"{changed} stop{'s' if changed != 1 else ''} set to {reason}." + (f" ({len(ids) - changed} already had it.)" if changed < len(ids) else "")}


@cmd("downBatchDelete", PERM)
def down_batch_delete(p, ctx):
    """Delete the ticked stops (e.g. time logged as downtime when no shift was scheduled); each one is kept in the
    history with why."""
    ids = [int(x) for x in (p.get("ids") or []) if str(x).isdigit()][:BATCH_MAX]
    need(ids, "Tick the stops to delete first.")
    why = str(p.get("why") or "").strip()
    need(why, "Say why they're being deleted (kept in the history).")
    logs, n = set(), 0
    for x in Downtime.objects.select_for_update().filter(pk__in=ids):
        HistoryEdit.objects.create(t=ctx.now, by=ctx.by, kind="downtime", obj_id=x.pk, line=x.line or "", field="Deleted",
                                   old=summary("downtime", x), new="", why=why)
        logs.add(x.shift_id)
        x.delete()
        n += 1
    audit(ctx, f"Deleted {n} downtime entries ({why})")
    for sh in ShiftRun.objects.filter(pk__in=[i for i in logs if i]):
        restat(sh)
    return {"msg": f"{n} stop{'s' if n != 1 else ''} deleted."}


@cmd("logBatch", PERM)
def log_batch(p, ctx):
    """History › Shift logs: give every ticked log the operator and/or shift picked. Each change is kept in that log's
    history (who, when, old and new, why), the same as editing them one by one. A log still running is left alone:
    its operator is whoever starts the shift at the kiosk."""
    ids = [int(x) for x in (p.get("ids") or []) if str(x).isdigit()][:BATCH_MAX]
    need(ids, "Tick the shift logs to change first.")
    who = str(p.get("operator") or "").strip()[:120]
    shift = str(p.get("shift_name") or "").strip()[:60]
    need(who or shift, "Pick the operator or the shift to give them.")
    person = Person.objects.filter(name=who).first() if who else None
    need(not who or person, "Pick the operator from the list.")
    need(not shift or shift in shift_names(), "Pick the shift from the list.")
    why = str(p.get("why") or "").strip()
    changed = running = 0
    for x in ShiftRun.objects.select_for_update().filter(pk__in=ids):
        if x.active:
            running += 1
            continue
        ch = []
        if who and who != (x.user_name or ""):
            ch.append(("Operator", x.user_name, who))
            x.user_name, x.person = who, person
        if shift:
            setf(x, ch, "shift_name", "Shift", shift)
        if ch:
            x.save(update_fields=["user_name", "person", "shift_name"])
            note(ctx, "log", x, ch, why)
            changed += 1
    what = " and ".join([f"operator {who}"] * bool(who) + [f"shift {shift}"] * bool(shift))
    return {"msg": f"{changed} shift log{'s' if changed != 1 else ''} given {what}."
            + (f" {len(ids) - changed - running} already had it." if len(ids) - changed - running > 0 else "")
            + (f" {running} still running left alone: its operator is whoever starts the shift." if running else "")}


@cmd("logBatchDelete", PERM)
def log_batch_delete(p, ctx):
    """Delete the ticked shift logs (old or bad data), each kept in the history with why, the same as deleting them
    one by one. A log still running is left alone."""
    ids = [int(x) for x in (p.get("ids") or []) if str(x).isdigit()][:BATCH_MAX]
    need(ids, "Tick the shift logs to delete first.")
    why = str(p.get("why") or "").strip()
    need(why, "Say why they're being deleted (kept in the history).")
    n = running = 0
    for x in ShiftRun.objects.select_for_update().filter(pk__in=ids):
        if x.active:
            running += 1
            continue
        hist_delete({"kind": "log", "id": x.pk, "why": why}, ctx)
        n += 1
    return {"msg": f"{n} shift log{'s' if n != 1 else ''} deleted." + (f" {running} still running left alone." if running else "")}


@cmd("histDelete", PERM)
def hist_delete(p, ctx):
    kind = p.get("kind")
    x = get(kind, p.get("id"))
    need(not (kind == "log" and x.active), "That log is still running: end it at the kiosk first.")
    sh = log_of(kind, x)
    why = str(p.get("why") or "").strip()
    HistoryEdit.objects.create(t=ctx.now, by=ctx.by, kind=kind, obj_id=x.pk, line=getattr(x, "line", "") or "", field="Deleted",
                               old=summary(kind, x), new="", why=why)
    audit(ctx, f"Deleted {LABEL[kind].lower()} #{x.pk} on {getattr(x, 'line', '')}: {summary(kind, x)}" + (f" ({why})" if why else ""))
    cleared = 0
    if kind == "co":
        # the line really was stopped then, so the stops stay; they just weren't a changeover: their reason is
        # cleared for someone to give the right one (each change kept in that stop's history)
        for d in Downtime.objects.filter(line=x.line, reason="Changeover", start_time__lt=x.end, end_time__gt=x.start):
            HistoryEdit.objects.create(t=ctx.now, by=ctx.by, kind="downtime", obj_id=d.pk, line=d.line, field="Reason", old="Changeover", new="",
                                       why=f"changeover #{x.pk} deleted" + (f": {why}" if why else ""))
            d.reason = None
            d.save(update_fields=["reason"])
            cleared += 1
    x.delete()
    if kind != "log":
        restat(sh)
    return {"msg": f"{LABEL[kind]} deleted." + (f" {cleared} stop{'s' if cleared != 1 else ''} in its time had Changeover as the reason: "
                                                 "cleared, so the right reason can be given (Downtime › Not entered)." if cleared else "")}


@cmd("downSplit", PERM)
def down_split(p, ctx):
    """Split a downtime entry in two at a time (e.g. a stop left open overnight): each part gets its own reason."""
    x = get("downtime", p.get("id"))
    at = parse_dt(p.get("at"), "split")
    need(x.start_time < at < x.end_time, "Pick a time between the stop's start and end.")
    old_end = x.end_time
    x.end_time = at
    x.minutes = round((at - x.start_time).total_seconds() / 60)
    x.save()
    y = Downtime.objects.create(shift=x.shift, line=x.line, mo=x.mo, start_time=at, end_time=old_end,
                                minutes=round((old_end - at).total_seconds() / 60), reason=x.reason, notes=x.notes, by=x.by)
    why = str(p.get("why") or "").strip()
    note(ctx, "downtime", x, [("Split at", None, at), ("End", old_end, at)], why)
    HistoryEdit.objects.create(t=ctx.now, by=ctx.by, kind="downtime", obj_id=y.pk, line=y.line, field="Split from",
                               old=f"#{x.pk}", new=f"{fmt_t(at)} – {fmt_t(old_end)}", why=why)
    restat(x.shift)
    return {"msg": f"Split into {x.minutes} and {y.minutes} min.", "data": {"id": y.pk}}


def summary(kind, x):
    if kind == "downtime":
        return f"{show(x.start_time)} – {show(x.end_time)}, {x.minutes} min, {x.reason or 'no reason'}"
    if kind == "log":
        return f"{x.shift_name} {x.user_name or 'nobody'} {show(x.start)} – {show(x.end)}, {x.count} units"
    if kind == "qc":
        return f"{show(x.t)} {x.mo} {x.item} by {x.by}, {'pass' if x.passed else 'fail'}"
    if kind == "co":
        return f"{x.by or 'nobody'} {show(x.start)} – {show(x.end)}, {x.minutes} min"
    return f"MO {x.mo} {x.item} {x.qty} pcs {show(x.start_time)} – {show(x.end_time)}"
