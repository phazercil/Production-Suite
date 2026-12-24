"""Floor commands: QC checks, media rolls, maintenance requests, PM tasks, and the QC items per stage (Quality › QC checks)."""
import re
from datetime import timedelta
from django.db.models import F

from hmi import engine
from hmi.commands import parts
from hmi.engine import Need, active_run, audit, cmd, config, event, fmt_t, line_of, need, notify, settings_obj, shift_of, spec_for, to_number, valid_date
from hmi.models import QCCheck, RollTag, Ticket
from plant.models import Machine, MO


def scrap_by(p, items, vals):
    """Scrap sorted by reason (Quality › QC checks › Scrap reasons): each reason's count (scrapBy0, scrapBy1…) is kept
    in the check's values, and the scrap is their total."""
    reasons = config().get("scrapReasons") or []
    if not reasons or not any(it["key"] == "scrap" for it in items) or not any(f"scrapBy{i}" in p for i in range(len(reasons))):
        return
    by = {}
    for i, r in enumerate(reasons):
        raw = str(p.get(f"scrapBy{i}") if p.get(f"scrapBy{i}") is not None else "").strip()
        if raw in ("", "0"):
            continue
        n = to_number(raw)
        need(n is not None and n >= 0 and n == int(n) and n <= 1_000_000, f"Scrap for {r}: enter a whole number (0 for none).")
        if n:
            by[r] = int(n)
    vals["scrapBy"] = by
    vals["scrap"] = sum(by.values())


def _qc_values(sh, p):
    """The stage's QC items (Quality › QC checks), the values submitted for them, and the part's spec."""
    from hmi import qc
    item = sh.mo.part if sh.mo else (MO.objects.get(pk=sh.co["newMo"]).part if sh.co and sh.co.get("newMo") else "")
    need(item, "No MO is running on this line, so there's no part to check against. Start an MO in Change over "
               "(or a supervisor runs it by filter number) first.")
    parts.refresh_part(item, force=True)   # judged against the drawing as it is now
    stage = sh.machine.stage if sh.machine else ""
    P = {**spec_for(item, stage), "item": item}   # the filter's sizes as it leaves this machine's stage; item: its 3D library values
    items = qc.items_for_part(stage or "s1", item)   # what this filter has, only
    try:
        vals = qc.parse(items, p)
    except ValueError as e:
        raise Need(str(e))
    scrap_by(p, items, vals)
    vals["sizesAt"] = stage   # the stage it was judged at, kept with the check (qc.check_spec)
    ok, fails = qc.judge(items, vals, P)
    cols = {k: vals.get(k) for k in ("len", "wid", "ph", "sbl", "sbr")}
    cols.update(glue=vals.get("glue", ""), cut=vals.get("cut", ""), scrap=int(vals.get("scrap") or 0))
    return P, vals, ok, fails, cols


@cmd("qcSave")
def qc_save(p, ctx):
    from hmi import qc
    sh = shift_of(p, ctx)
    P, vals, ok, fails, cols = _qc_values(sh, p)
    due = qc.due_at(sh, settings_obj().settings, ctx.now)
    late = qc.late_by(sh, settings_obj().settings, engine.rules(), ctx.now)
    reason = str(p.get("lateReason") or "").strip()
    need(not late or reason, f"This check is {late} min late. Say why it wasn't done on time.")
    # the MO it was judged against: the running one, or during a changeover the one being set up
    mo = sh.mo or (MO.objects.filter(pk=sh.co.get("newMo")).first() if sh.co and sh.co.get("newMo") else None)
    q = QCCheck.objects.create(shift=sh, t=ctx.now, line=sh.line, mo=mo.number if mo else "", item=P["key"], by=ctx.by, passed=ok,
                               values=vals, fails=fails, due_at=due, late_reason=reason[:500] if late else "", review="" if ok else "pending", **cols)
    if mo and cols["scrap"]:
        MO.objects.filter(pk=mo.pk).update(scrap=F("scrap") + cols["scrap"])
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
    from hmi import qc
    stage = q.shift.machine.stage if q.shift.machine else ""
    items = qc.items_for_part(stage or "s1", q.item, vals=q.recorded())
    try:
        vals = qc.parse(items, p)
    except ValueError as e:
        raise Need(str(e))
    scrap_by(p, items, vals)
    vals["sizesAt"] = stage
    need(q.item, "This check has no part, so it can't be judged. Correct its part in Supervisor › History › Edit.")
    parts.refresh_part(q.item, force=True)
    P = {**spec_for(q.item, stage), "item": q.item}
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
        from hmi.models import RollTagPhoto
        RollTagPhoto.objects.filter(pk=p.get("photo"), roll__isnull=True, kind="", line=sh.line, t__gte=ctx.now - timedelta(hours=12)).update(roll=r)
    event("roll", {"line": sh.line, "roll": rid, "lot": r.lot, "material": r.material, "mo": r.mo})
    return {"msg": f"Roll {rid} added"}


@cmd("rollOff")
def roll_off(p, ctx):
    """The roll on the line was taken off (used up, or put away part-used) without another one going on yet."""
    sh = shift_of(p, ctx)
    from hmi import trace
    r = trace.current_roll(sh.line)
    need(r, "There's no roll on this line to take off.")
    r.off_t, r.off_by = ctx.now, ctx.by
    r.save(update_fields=["off_t", "off_by"])
    event("roll_off", {"line": sh.line, "roll": r.roll})
    return {"msg": f"Roll {r.roll} taken off"}


def machine_choices(names):
    """A machine picker's choices: each line or piece of equipment, then everything on it in Maintenance › Assets that's
    in service (machines, their assemblies and components, gauges) as its path, "Barbara › Bander › Glue Head RH", so a
    request names exactly what's broken. [{v, label, machine, sub}]; v is "Barbara" or "Barbara|<asset id>"."""
    from maintenance.models import Asset
    on, by_id = {}, {}
    for a in Asset.objects.filter(template=False).only("id", "name", "machine", "parent_id", "active", "retired", "tag"):
        by_id[a.pk] = a
    for a in by_id.values():
        up, ok = a, True
        while up and ok:   # in service, and so is everything it's under
            ok = up.active and not up.retired
            up = by_id.get(up.parent_id)
        if ok:
            on.setdefault(a.machine, []).append(a)

    def path(a):
        names = []
        while a:
            names.append(a.name)
            a = by_id.get(a.parent_id)
        return " › ".join(reversed(names))
    out = []
    for m in names:
        out.append({"v": m, "label": m, "machine": m, "sub": False})
        out += [{"v": f"{m}|{a.pk}", "label": f"{m} › {p}" + (f" ({a.tag})" if a.tag else ""), "machine": m, "sub": True}
                for p, a in sorted(((path(a), a) for a in on.get(m, [])), key=lambda x: x[0].lower())]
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
    linked = _attach_stops(t, sh, p, ctx)
    event("maintenance", {"id": t.id, "machine": machine, "type": t.type, "priority": t.priority})
    from maintenance.cmms import link_to_ca
    ca = link_to_ca(t)   # the same failure with a corrective action open: attached to it
    return {"msg": "Maintenance ticket sent" + (f" with {linked}" if linked else "")
                   + (f" (it's happened before: corrective action #{ca.id} is open for it)" if ca else ""),
            "data": {"id": t.id}}


def _attach_stops(t, sh, p, ctx):
    """The stops ticked on Call maintenance (this shift's, on this line; "now": the stop going on) and the error codes
    shown during them or now, kept with the request (hmi/ticketstops.py). Returns what was attached, as words."""
    from hmi import ticketstops
    from hmi.models import Downtime
    ids = p.get("stops") if isinstance(p.get("stops"), list) else []
    if not sh or not ids:
        return ""
    picked = list(Downtime.objects.filter(shift=sh, ticket__isnull=True, pk__in=[int(i) for i in ids if str(i).isdigit()]))
    codes = []
    for d in picked:
        codes += ticketstops.codes_between(sh.line, d.start_time, d.end_time)
    now = "now" in ids and sh.stop_start
    if now:
        t.stop_from = sh.stop_start
        codes += ticketstops.codes_between(sh.line, sh.stop_start, ctx.now)
    t.codes = list(dict.fromkeys(codes))[:40]
    t.save(update_fields=["stop_from", "codes"])
    n = ticketstops.attach(t, picked)
    words = [f"{n} stop{'s' if n != 1 else ''}" if n else "", "the stop going on now" if now else "",
             f"error code{'s' if len(t.codes) != 1 else ''} {', '.join(t.codes)}" if t.codes else ""]
    return " and ".join(w for w in words if w)


@cmd("ticketStatus", "tickets.work")
def ticket_status(p, ctx):
    from hmi.models import TicketNote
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
        from hmi import pm
        pm.completed(t, ctx.now, ctx.by)
    event("maintenance_status", {"id": t.id, "status": t.status})
    notify((f"Maintenance completed on {t.machine} · {t.type} by {ctx.by}" + (f": {note}" if note else "")) if t.status == "Closed"
           else f"Maintenance started on {t.machine} · {t.type} ({ctx.by})", "maint", lines=[t.line or t.machine, t.machine], go="maintenance")
    return {"msg": "Marked complete" if t.status == "Closed" else "Work started"}


@cmd("ticketNote", "tickets.work")
def ticket_note(p, ctx):
    from hmi.models import TicketNote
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


def _pm_number(v, what, lo=0.0001, hi=10_000_000):
    n = to_number(v)
    need(n is not None and lo <= n <= hi, what)
    return n


@cmd("pmSave", "pm.edit")
def pm_save(p, ctx):
    """Add or change a PM task."""
    from hmi import pm
    from hmi.models import PMTask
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
    if "operator_at" in p:   # who does it: maintenance (a request), or the operator at shift start / end
        need(p.get("operator_at") in dict(t.OPERATOR_AT), "Pick who does it.")
        t.operator_at = p["operator_at"]   # a request already open for it stays
    if "shifts" in p:   # the operator's shifts it's on; none ticked = any shift
        from plant.models import Shift
        names = set(Shift.objects.values_list("name", flat=True))
        picked = [x for x in dict.fromkeys(str(x).strip() for x in (p.get("shifts") or [])) if x in names]
        t.shifts = picked if t.operator_at else []
    if "at_break" in p or t.operator_at == "break":   # in a scheduled break: which one (the break's name on the shift)
        from plant.models import ShiftBreak
        brk = re.sub(r"\s+", " ", str(p.get("at_break") or "")).strip()[:60]
        if t.operator_at == "break":
            need(brk, "Pick the scheduled break it's done in, e.g. Shut-down.")
            known_breaks = {b.lower() for b in ShiftBreak.objects.values_list("label", flat=True)}
            need(brk.lower() in known_breaks, f"No shift has a break called {brk}. Pick one from the list (Planning › Plant Calendar).")
        t.at_break = brk if t.operator_at == "break" else ""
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
    added, skipped = pm_copy_to(t, p.get("also") if isinstance(p.get("also"), list) else [], ctx)
    more = (f" Also added on {', '.join(added)}." if added else "") + (f" Already on {', '.join(skipped)}: left as it was." if skipped else "")
    return {"msg": f"{title} saved.{more}", "data": {"id": t.id}}


def pm_copy_to(t, machines, ctx, asset=None):
    """Put a copy of a PM task on other machines (or one asset): each its own task with its own count from now, its
    parts too. The asset is the one of the same name on that machine, when it has one. A machine that already has a
    task of the same title is left as it is. Returns (machines added, machines skipped)."""
    from hmi import pm
    from hmi.models import PMTask
    from maintenance.models import Asset, PMPart
    added, skipped = [], []
    targets = [(asset.machine, asset)] if asset else [(m, None) for m in dict.fromkeys(str(x).strip() for x in machines) if m and m != t.machine]
    known = set(Machine.objects.values_list("name", flat=True)) | set(config().get("equipment", []))
    for m, a in targets:
        need(m in known, f"{m} isn't a machine or equipment on the list.")
        need(t.unit != "meter", "A PM task on a meter can't be copied to other machines: their meters are their own. Add it on each.")
        need(t.unit == "days" or pm.is_machine(m), f"{m} has no machine readings, so it can only take tasks that go by days.")
        if a is None and t.asset_id:
            a = Asset.objects.filter(machine=m, name=t.asset.name, retired__isnull=True, template=False).first()
        if PMTask.objects.filter(machine=m, title__iexact=t.title, asset=a).exists():
            skipped.append(f"{m}{' › ' + a.name if a else ''}")
            continue
        c = PMTask.objects.create(machine=m, asset=a, title=t.title, steps=t.steps, every=t.every, unit=t.unit, priority=t.priority,
                                  est_hours=t.est_hours, active=t.active, operator_at=t.operator_at, shifts=list(t.shifts or []),
                                  at_break=t.at_break, created=ctx.now, updated_by=ctx.by)
        for part in PMPart.objects.filter(task=t):
            PMPart.objects.create(task=c, item=part.item, qty=part.qty)
        added.append(f"{m}{' › ' + a.name if a else ''}")
        audit(ctx, f"PM schedule: copied {t.machine} · {t.title} to {added[-1]}")
    return added, skipped


@cmd("pmDelete", "pm.edit")
def pm_delete(p, ctx):
    from hmi.models import PMTask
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
    from hmi import pm
    from hmi.models import PMTask
    t = PMTask.objects.select_for_update().filter(pk=p.get("id")).first()
    need(t, "That PM task is no longer on file.")
    note = str(p.get("note") or "").strip()
    need(len(note) <= 4000, "Keep the note under 4,000 characters.")
    pm.log_done(t, ctx.now, ctx.by, note)
    notify(f"Planned maintenance done on {t.machine}: {t.title} ({ctx.by})", "maint", lines=[t.machine], go="maintenance")
    return {"msg": f"{t.title} logged as done. The count starts again from now."}


@cmd("pmBreakDone")
def pm_break_done(p, ctx):
    """The operator ticked PM tasks done in a scheduled break on the kiosk (hmi/pm.py due_in_break)."""
    from hmi import pm
    sh = shift_of(p, ctx)
    need(sh, "Start the shift first.")
    ids = p.get("tasks") if isinstance(p.get("tasks"), list) else []
    need(ids, "Tick what you've done.")
    done = pm.log_ticked(sh.line, ids, ctx.now, ctx.by, "break", sh.shift_name, sh=sh)
    need(done, "Those aren't due any more.")
    audit(ctx, f"PM done in the break on {sh.line}: {', '.join(done)}")
    return {"msg": f"Logged as done: {', '.join(done)}."}


@cmd("pmOpenNow", "pm.edit")
def pm_open_now(p, ctx):
    """Open the request for a task now, before it falls due."""
    from hmi import pm
    from hmi.models import PMTask
    t = PMTask.objects.filter(pk=p.get("id")).first()
    need(t, "That PM task is no longer on file.")
    need(not pm.open_ticket(t), "This task already has an open request.")
    pm.open_request(t, ctx.now, by=ctx.by)
    return {"msg": f"Request opened for {t.title}."}


def _qc_list(st, stage):
    from plant.models import STAGES

    from hmi import qc
    need(stage in dict(STAGES), "Unknown stage.")
    cur = []
    for i in qc.items_for(stage, st.config):
        if i["builtin"]:
            cur.append({"key": i["key"], **({"label": i["label"]} if i.get("std") else {})})
        elif i["type"] == "fv":
            cur.append({k: i[k] for k in ("key", "label", "type", "var", "minus", "plus")})
        else:
            cur.append({k: i[k] for k in ("key", "label", "type", "min", "max")})
        if i.get("only"):
            cur[-1]["only"] = i["only"]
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
    from hmi import qc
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
    """The name operators see for an item on the QC form (blank puts a standard item back to its own name), and which
    filters it's asked on: every one, or only those with a feature."""
    from quality.viewer import FEATURES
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
    what = f"renamed {it['key']} to {name or 'its standard name'}"
    if "only" in p:
        only = str(p.get("only") or "")
        need(not only or only in dict(FEATURES), "Pick which filters the check is for from the list.")
        if only != (it.pop("only", "") or ""):
            what = f"{name or it['key']} is asked on " + (f"filters with {dict(FEATURES)[only].lower()} only" if only else "every filter")
        if only:
            it["only"] = only
    _qc_store(st, stage, items, ctx, what)


def qc_builtin_keys(st):
    from hmi import qc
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


# ------------------------------------------------------------------ Submit quality issue
QI_FEATURES = ["Media / pleats", "Pleat count or spacing", "Side band", "End band", "Band", "Glue bead", "Foam / gasket", "Inkjet print",
               "Size (length, width, height)", "Other"]   # (the 3D viewer's pick mode names the same features)


@cmd("qualityIssue")
def quality_issue(p, ctx):
    """The run screen's Submit quality issue: what's wrong, the feature (picked on the running part's 3D model or
    from the list), where it was tapped, and notes; the pictures are added by the screen after (QualityIssuePhoto).
    Listed in Quality › Quality report; shows on the line's screen until Quality reviews it."""
    from hmi.models import QualityIssue
    sh = shift_of(p, ctx)
    issue = str(p.get("issue") or "").strip()[:80]
    need(issue, "Pick what's wrong with the filter.")
    need(issue in (config().get("qualityIssues") or []) or issue == "Other", "Pick what's wrong from the list.")
    notes = str(p.get("notes") or "").strip()[:2000]
    need(issue != "Other" or notes, "Describe the issue in the notes (you picked Other).")
    feature = str(p.get("feature") or "").strip()[:60]
    need(not feature or feature in QI_FEATURES, "Pick the feature from the list.")
    point = None
    raw = str(p.get("point") or "").strip()
    if raw:
        try:
            point = [round(float(x), 1) for x in raw.split(",")][:3]
        except ValueError:
            point = None
        point = point if point and len(point) == 3 else None
    mo = sh.mo if sh else None
    q = QualityIssue.objects.create(line=sh.line, shift=sh, mo=mo.number if mo else "", part=mo.part if mo else "", issue=issue,
                                    feature=feature, point=point, notes=notes, by=ctx.by, t=ctx.now)
    event("quality_issue", {"line": sh.line, "mo": q.mo, "issue": issue, "feature": feature, "by": ctx.by})
    audit(ctx, f"Quality issue on {sh.line}: {issue}{' · ' + feature if feature else ''}{' · MO ' + q.mo if q.mo else ''}")
    return {"msg": "Quality issue sent to Quality.", "data": {"id": q.pk}}


@cmd("qualityIssueReview", "quality.tolerances")
def quality_issue_review(p, ctx):
    """Quality › Quality report: mark a submitted quality issue reviewed (it leaves the line's screen)."""
    from hmi.models import QualityIssue
    q = QualityIssue.objects.filter(pk=p.get("id")).first() if str(p.get("id") or "").isdigit() else None
    need(q, "That quality issue is no longer on file.")
    q.reviewed_by, q.reviewed_at = ctx.by, ctx.now
    q.save(update_fields=["reviewed_by", "reviewed_at"])
    audit(ctx, f"Quality issue #{q.pk} on {q.line} reviewed")
    return {"msg": "Marked reviewed."}
