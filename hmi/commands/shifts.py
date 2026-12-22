"""Shift commands: starting and ending a shift, operator changes, pass-overs, notes, downtime reasons and notices."""
import uuid
from datetime import timedelta
from django.db.models import Sum

from hmi.commands import changeover
from hmi import engine, stagework
from hmi.engine import Ctx, Need, _carried, active_run, add_rolls, audit, claim, close_log, close_stop, cmd, co_piece, config, event, fmt_t, line_of, machine_window, need, to_number, no_floor_mo, notify, open_log, pick_order, queued_elsewhere, recipe_cut, running_elsewhere, shift_of, shift_stats, take_rolls, unattended, uptime_down
from hmi.models import ChangeoverPiece, Downtime, MoRun, Notice, PpmReading, ShiftNote, ShiftRun
from plant import perms
from plant.models import Machine, Person, STAGES
from plant.util import ms


@cmd("startShift")
def start_shift(p, ctx):
    m = line_of(p.get("line") or ctx.line)
    need(m, "Pick which machine this screen is for.")
    m = Machine.objects.select_for_update().get(pk=m.pk)  # two screens can't start a shift on one machine at once
    if not m.active:
        from hmi.kscreen import lockout_for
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
    from hmi import pm as _pm
    pm_done = _pm.log_ticked(m.name, p.get("pmTasks") if isinstance(p.get("pmTasks"), list) else [], ctx.now, ctx.by)   # PM due, ticked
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
        changeover.may_run_without_mo(m, ctx)
        part = changeover._filter_number(p)
        qty = str(p.get("qty") or "").strip()
        need(not qty or (qty.isdigit() and 0 < int(qty) <= 10_000_000), "Enter how many as a whole number, or leave it blank.")
        mo = changeover.make_floor_mo(m, part, qty, ctx)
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
    before = sh.user_name
    hand_over(sh, ctx.user, ctx, "operator change")
    return {"msg": f"{ctx.user.name} took over {m.name} from {before}"}


def hand_over(sh, person, ctx, why, relief_for=None):
    """The line goes to `person` from now: the log so far stays with the one before, a new log carries on with the
    same MO (and changeover) under `person`. Change Operator, Tap In and tapping back all use this."""
    m = sh.machine
    before, mo, was_co = sh.user_name, sh.mo, bool(sh.co) and (sh.state == "changeover" or bool(sh.co.get("ranAt")))
    sh._stopped_at, sh._stopped_what = sh.stop_start, sh.stop_what
    close_log(sh, ctx.now, why=why)
    co = dict(sh.co) if was_co else None
    new = ShiftRun.objects.create(machine=m, line=m.name, person=person, user_name=person.name, shift_name=sh.shift_name, start=ctx.now,
                                  mo=mo if mo and mo.status == "OPEN" else None, mo_start=ctx.now,
                                  state="changeover" if co and not co.get("ranAt") else "running", relief_for=relief_for,
                                  co=co, qc_last=ctx.now, safety=sh.safety, pm=sh.pm, **_carried(sh, ctx.now))
    audit(ctx, f"Operator change on {m.name}: {before} → {person.name}" + (f" (covering for {relief_for.name})" if relief_for else ""))
    event("shift_start", {"line": m.name, "mo": new.mo.number if new.mo else None, "user": person.name, "change": before})
    return new


@cmd("tapIn")
def tap_in(p, ctx):
    """Tap In: someone covers the line for a while (the operator's lunch or break) and the machine keeps running. What
    runs while they cover is theirs; the operator taps back in with their PIN and carries on."""
    m = line_of(p.get("line") or ctx.line)
    need(m, "Pick which machine this screen is for.")
    sh = ShiftRun.objects.select_for_update().select_related("mo", "relief_for").filter(machine=m, active=True).first()
    need(sh and sh.person_id and not unattended(sh), f"Nobody is running {m.name} to cover for. Start a shift or use Change operator.")
    main = sh.relief_for or sh.person
    need(sh.person_id != ctx.user.pk, f"{ctx.user.name} is already on {m.name}.")
    need(main.pk != ctx.user.pk, f"{ctx.user.name}: you're the operator being covered. Use the \"tap back in\" button at the top of the screen.")
    hand_over(sh, ctx.user, ctx, "tapped in", relief_for=main)
    return {"msg": f"{ctx.user.name} is covering {m.name} for {main.name}"}


@cmd("tapBack")
def tap_back(p, ctx):
    """The operator a relief was covering for taps back in: the line is theirs again from now."""
    m = line_of(p.get("line") or ctx.line)
    need(m, "Pick which machine this screen is for.")
    sh = ShiftRun.objects.select_for_update().select_related("mo", "relief_for").filter(machine=m, active=True).first()
    need(sh and sh.relief_for_id, f"Nobody is covering {m.name} right now.")
    need(sh.relief_for_id == ctx.user.pk, f"{sh.user_name} is covering for {sh.relief_for.name}: only {sh.relief_for.name} can tap back in. "
                                           "To take the line over yourself, use Change operator.")
    relief = sh.user_name
    hand_over(sh, ctx.user, ctx, "tapped back")
    return {"msg": f"Welcome back, {ctx.user.name}. {relief} covered {m.name}."}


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


def needs_counter(sh):
    """End shift asks for the machine's counter on a machine whose counter the suite reads (a running or lifetime
    total), so the supervisor has the operator's reading beside the machine data's."""
    m = sh.machine if sh else None
    return bool(m and m.feed_count_field and m.count_kind in ("total", "lifetime"))


@cmd("endShift")
def end_shift(p, ctx):
    sh = shift_of(p, ctx)
    reasons = p.get("reasons") if isinstance(p.get("reasons"), dict) else {}
    mine = {str(i) for i in Downtime.objects.filter(shift=sh, pk__in=[k for k in reasons if str(k).isdigit()]).values_list("pk", flat=True)}
    for did, reason in reasons.items():   # stops given a reason in the End shift dialog (same rules as the Downtime page)
        if str(did) in mine and str(reason or "").strip():
            downtime_set({"id": did, "reason": reason}, ctx)
    if sh.co and sh.co.get("start") and sh.person_id and (sh.state == "changeover" or sh.co.get("ranAt")):
        # ending a shift in the middle of a changeover passes it over (it is never lost), also once the machine has run
        # on it and it only waits for Finish, as the automatic shift change does
        sh.end_issues = str(p.get("issues") or "").strip()
        sh.save(update_fields=["end_issues"])
        pass_over(sh, ctx, "shift ended", sh.end_issues)
        return {"msg": f"Shift ended on {sh.line}. The changeover was passed over to the next operator."}
    if sh.mo:   # the MO carries on into the next shift: the roll it was left on
        sh.end_roll = str(p.get("endRoll") or "").strip()[:80]
        need(sh.end_roll or not int(engine.rules().get("rollsLog", 1) or 0),   # Supervisor › Rules: rolls logged
             f"Enter the roll you left off on for MO {sh.mo.floor_number}.")
    if needs_counter(sh):   # a backup of the machine data: what the machine's own counter shows, as the operator reads it
        raw = str(p.get("counter") if p.get("counter") is not None else "").replace(",", "").strip()
        need(raw != "", f"Enter what {sh.line}'s counter reads now (the number on the machine's screen).")
        n = to_number(raw)
        need(n is not None and float(n).is_integer() and 0 <= n <= 10_000_000_000, "Enter the counter as a whole number, as the machine shows it.")
        sh.op_counter, sh.log_counter = int(n), sh.last_count
    if sh.mo:
        rolls = take_rolls(p, sh.mo)
        add_rolls(sh.mo, rolls)
        from .changeover import run_scrap
        MoRun.objects.create(shift=sh, line=sh.line, mo=sh.mo.number, item=sh.mo.part, qty=sh.mo_count, rolls=rolls, machine_qty=sh.mo_count,
                             scrap=run_scrap(sh, sh.mo),   # the scrap logged in it (QC checks, disapprovals): it was left out
                             start_time=sh.mo_start or sh.start, end_time=ctx.now)
    close_stop(sh, ctx.now)
    from hmi import pm as _pm
    pm_done = _pm.log_ticked(sh.line, p.get("pmTasks") if isinstance(p.get("pmTasks"), list) else [], ctx.now, ctx.by,
                             "end", sh.shift_name, sh=sh)   # PM due at shift end (and break ones still due), ticked
    sh.end_issues = str(p.get("issues") or "").strip()
    st = shift_stats(sh)
    sh.active, sh.end, sh.mo, sh.state, sh.co = False, ctx.now, None, "idle", None
    sh.uptime, sh.down_mins = uptime_down(st)
    sh.save()
    event("shift_end", {"line": sh.line, "count": sh.count, "uptime": st["uptime"], "down": st["down"]})
    return {"msg": f"Shift ended on {sh.line}" + (f". PM logged done: {', '.join(pm_done)}" if pm_done else "")}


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


@cmd("downtimeSplit", "downtime.reason")
def downtime_split(p, ctx):
    """The kiosk's Downtime page: split a stop in two at a time when part of it had another cause (part changeover,
    part maintenance). The first part keeps its reason; the second part gets its own."""
    from datetime import datetime as _dt

    from django.utils import timezone as tz
    d = Downtime.objects.filter(pk=p.get("id")).first()
    need(d, "That stop is no longer on file.")
    raw = str(p.get("at") or "").strip()
    try:
        hh, mm = (int(x) for x in raw.split(":")[:2])
        start = tz.localtime(d.start_time)
        at = tz.make_aware(_dt(start.year, start.month, start.day, hh, mm))
        if at <= d.start_time:   # a stop over midnight: the time is on the next day
            at += timedelta(days=1)
    except (ValueError, TypeError):
        raise Need("Pick the time to split at.")
    need(d.start_time + timedelta(minutes=1) <= at <= d.end_time - timedelta(minutes=1),
         f"Pick a time between {fmt_t(d.start_time)} and {fmt_t(d.end_time)}, at least a minute from each end.")
    end = d.end_time
    d.end_time, d.minutes = at, max(1, round((at - d.start_time).total_seconds() / 60))
    d.save(update_fields=["end_time", "minutes"])
    y = Downtime.objects.create(shift=d.shift, line=d.line, mo=d.mo, start_time=at, end_time=end,
                                minutes=max(1, round((end - at).total_seconds() / 60)))
    audit(ctx, f"Downtime on {d.line} split at {fmt_t(at)}: {d.minutes} min{' (' + d.reason + ')' if d.reason else ''} and {y.minutes} min")
    event("downtime_update", {"id": d.id})
    return {"msg": f"Split into {d.minutes} and {y.minutes} min. Give the second part its reason."}


@cmd("ackNotices", "none")
def ack_notices(p, ctx):
    """Mark notices read on this machine's screen (other machines still see theirs). With no machine, for everyone."""
    from hmi.models import NoticeRead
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
