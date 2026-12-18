"""Rejoin a shift that was cut at the wrong time (Supervisor › History builder, on a log's page).

When a shift runs longer than the calendar said (the calendar had 2nd shift end at 8 pm, and the line ran to
midnight), the kiosk closed the shift's log at 8 pm and opened a "No shift" log for the rest of the night. Fixing the
calendar afterwards doesn't touch logs that have already closed. Rejoining does:

1. The log after it (on the same machine, starting when it ended) is cut at the shift's real end, when that's inside
   it; what's after stays a log of its own.
2. The piece before the cut joins this log: its minute readings, stops, MO runs, QC, rolls, notes, requests, issues,
   recorded values and troubleshooting runs move over, and this log ends where the piece ended.
3. The minute readings follow the schedule as it is now (planned breaks), and stops in the joined time that were never
   logged (it wasn't scheduled time when they happened) are made from the minute readings, with no reason, by the same
   rule as on the kiosk (add_down: planned time left out, the Rules' shortest stop).
4. Count, planned time, uptime and downtime are worked out again for both logs. Every change is kept in the history
   with who, when and why.

The real end is the shift's end on the calendar now (the default), or a time typed in."""
from datetime import timedelta

from hmi import engine
from hmi.engine import cmd, fmt_t, need
from hmi.models import Downtime, PlannedTime, PpmReading, ShiftRun
from plant.util import local

from .build import kept, not_scheduled, refigure, replan, split_log
from .edit import PERM

SLACK = timedelta(minutes=1)   # the next log starts when this one ended, give or take a minute


def next_log(sh):
    """The closed log on the same machine that starts when this one ended, or None."""
    if not sh or sh.active or not sh.end or not sh.machine_id:
        return None
    return (ShiftRun.objects.filter(machine_id=sh.machine_id, active=False, end__isnull=False, start__gte=sh.end - SLACK,
                                    start__lte=sh.end + SLACK).exclude(pk=sh.pk).order_by("start").first())


def scheduled_end(sh):
    """When this log's shift ends on the calendar as it is now (None for a log between shifts)."""
    w = engine.log_window(sh, sh.start + timedelta(minutes=1))
    return None if w.get("noShift") else w["e"]


def offer(sh):
    """What the log's page offers: {"next", "end", "endLocal", "whole"} when the log after it can be joined on, else None.
    end is the shift's end on the calendar now, kept inside the next log; whole: the whole next log joins."""
    nxt = next_log(sh)
    if not nxt:
        return None
    end = scheduled_end(sh)
    end = nxt.end if not end or end <= sh.end or end >= nxt.end else end
    return {"next": nxt, "end": end, "endLocal": local(end).strftime("%Y-%m-%dT%H:%M"), "whole": end >= nxt.end}


def stops_from_readings(sh, a, b):
    """Log the stops between a and b that the minute readings show and no stop covers. A reading at t is the minute
    ending at t. Returns how many were logged."""
    made = 0
    covered = [(d.start_time, d.end_time) for d in Downtime.objects.filter(shift=sh, end_time__gt=a, start_time__lt=b)]
    run_start = None
    prev = None

    def close(s, e):
        nonlocal made
        if any(cs < e and ce > s for cs, ce in covered):
            return
        if engine.add_down(sh, s, e):
            made += 1

    for r in PpmReading.objects.filter(shift=sh, t__gt=a, t__lte=b).order_by("t"):
        stopped = not r.run and not r.planned
        if stopped and run_start is None:
            run_start = r.t - timedelta(minutes=1)
        if not stopped and run_start is not None:
            close(run_start, prev)
            run_start = None
        prev = r.t
    if run_start is not None:
        close(run_start, prev)
    return made


@cmd("logRejoin", PERM)
def log_rejoin(p, ctx):
    """Join the log after this one onto it, up to the shift's real end (see the module's docstring).
    p: {id, end (local "YYYY-MM-DDTHH:MM", optional: the shift's end on the calendar now), why}"""
    from datetime import datetime
    from django.utils import timezone
    sh = ShiftRun.objects.select_for_update().select_related("machine").filter(pk=p.get("id")).first()
    need(sh, "That log is no longer on file.")
    need(not sh.active and sh.end, "That log is still running: rejoin it once its shift has ended.")
    nxt = next_log(sh)
    need(nxt, "There's no log right after this one on the same machine to join on.")
    need(not not_scheduled(nxt), "The log after it is marked not scheduled to run: take that back first.")
    why = str(p.get("why") or "").strip()[:200]
    raw = str(p.get("end") or "").strip()
    if raw:
        try:
            end = datetime.fromisoformat(raw)
            end = timezone.make_aware(end) if timezone.is_naive(end) else end
        except ValueError:
            raise engine.Need("Pick when the shift really ended.")
    else:
        end = offer(sh)["end"]
    need(end > sh.end, f"Pick a time after this log ends ({fmt_t(sh.end)}).")
    need(end <= nxt.end + SLACK, f"Pick a time before the log after it ends ({fmt_t(nxt.end)}).")
    end = min(end, nxt.end)
    piece, rest = (split_log(nxt, [end]) if end < nxt.end else [nxt, None])
    if rest:
        kept(ctx, "log", rest, "Split from", f"#{nxt.pk}", f"{fmt_t(rest.start)} – {fmt_t(rest.end)}", why)
        rest.shift_name = nxt.shift_name
        rest.save(update_fields=["shift_name"])
    who_a, who_b = (sh.user_name or "").strip(), (piece.user_name or "").strip()
    need(not who_b or who_b == who_a, f"{who_b} was logged in on the log after it, so it isn't the same shift's log. "
                                      "Leave them as two logs, or change its operator first.")
    was_end, a = sh.end, piece.start
    by_hand = sh.count + piece.count   # the count when neither has machine data to add up
    for rel in ShiftRun._meta.related_objects:   # every record kept with the piece moves to this log
        if rel.related_model is PlannedTime:
            continue   # worked out again below
        rel.related_model.objects.filter(**{rel.field.name: piece}).update(**{rel.field.name: sh})
    for f in ("issues", "end_issues"):
        extra = (getattr(piece, f) or "").strip()
        if extra:
            setattr(sh, f, ((getattr(sh, f) or "").strip() + "\n" + extra).strip())
    if piece.mo_id and piece.mo_id != sh.mo_id:
        sh.mo, sh.mo_start = piece.mo, piece.mo_start
    sh.end = piece.end
    sh.save(update_fields=["end", "issues", "end_issues", "mo", "mo_start"])
    kept(ctx, "log", sh, "Rejoined", f"ended {fmt_t(was_end)}", f"ends {fmt_t(sh.end)} (log #{piece.pk} joined on)", why)
    kept(ctx, "log", piece, "Joined into", f"{piece.shift_name or engine.NO_SHIFT} {fmt_t(piece.start)} – {fmt_t(piece.end)}", f"#{sh.pk}", why)
    piece.delete()
    replan(sh)   # minute readings follow the schedule as it is now
    made = stops_from_readings(sh, a, sh.end)
    refigure(sh, None if PpmReading.objects.filter(shift=sh).exists() else by_hand)
    if rest:
        refigure(rest)
    engine.audit(ctx, f"{sh.line} log #{sh.pk} rejoined: now {fmt_t(sh.start)} – {fmt_t(sh.end)}"
                      + (f", {made} stop{'s' if made != 1 else ''} made from the machine data" if made else "") + (f" ({why})" if why else ""))
    return {"msg": f"Rejoined: {sh.shift_name or 'the log'} now runs {fmt_t(sh.start)} – {fmt_t(sh.end)}."
                   + (f" {made} stop{'s' if made != 1 else ''} in the joined time {'were' if made != 1 else 'was'} added from the machine data, with no reason yet." if made else "")
                   + (f" From {fmt_t(rest.start)} it stays a log of its own." if rest else ""),
            "data": {"id": sh.pk}}
