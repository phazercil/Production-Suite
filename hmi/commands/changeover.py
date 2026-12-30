"""Changeover and order commands: End order, picking the next MO or part, the changeover steps, closing and reopening orders."""
import re
import uuid
from datetime import timedelta
from django.db.models import F, Sum
from django.db.models.functions import Greatest

from hmi import engine
from hmi.commands import parts
from hmi import stagework
from hmi.engine import audit, claim, cmd, co_counts, co_piece, co_shown, co_steps, event, inkjet_change, log, need, no_floor_mo, notify, open_mo, pick_order, queued_elsewhere, recipe_cut, refresh_schedule, running_elsewhere, shift_of, take_rolls, to_number
from hmi.models import ChangeoverPiece, Downtime, MoRun, PpmReading, QCCheck, RollTag, ShiftRun
from plant import perms
from plant import specs as on_file
from plant.mofamily import pick_by_name
from plant.models import MO, part_key
from plant.util import Catalog, default_ops, from_ms, ms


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
        from instructions.cmds import end_steps
        n = len(end_steps(sh.machine, mo.part))   # End of order work instruction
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
        MoRun.objects.create(shift=sh, line=sh.line, mo=mo.number, item=mo.part, qty=q, scrap=sc, rolls=rolls, machine_qty=sh.mo_count,
                             start_time=sh.mo_start or sh.start, end_time=cut or ctx.now)
        if cut:   # the machine changed recipe before End order: what it made since is the next MO's
            co["pending"] = int(co.get("pending") or 0) + held
            co["inkAt" if sh.rx.get("ink") else "recipeAt"] = ms(cut)
        # the operator's count is the old MO's. What the machine counted beyond it (made while they read the
        # counter and typed) is the new MO's on an inkjet changeover, settled at Finish once that's known
        co["surplus"] = max(0, sh.mo_count - q - held)
        co["oldRecipe"] = (sh.rx or {}).get("recipe") or ""   # the old filter's recipe: filters on it after now are the old MO's
        co["endAt"] = ms(ctx.now)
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
                                 machine_qty=sh.mo_count, start_time=sh.mo_start or sh.start, end_time=ctx.now)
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
                for k in ("wi", "inkjet", "cacheT", "made"):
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
    """Steps and settings for the new part: its approved changeover work instruction (Quality › Work instructions)
    and nothing else. With none approved for this machine and filter there are no steps, and the kiosk says so."""
    from instructions.cmds import also_read, note_cards
    old = MO.objects.filter(pk=co.get("oldMo")).first() if co.get("oldMo") else None
    new = MO.objects.filter(pk=co.get("newMo")).first() if co.get("newMo") else None
    co["inkjet"] = inkjet_change(old, new)
    co.pop("cacheT", None)
    co.pop("wi", None)
    from hmi.recipes import same_recipe
    co["rxSame"] = "" if co["inkjet"] or not (old and new) else same_recipe(old.part, new.part, sh.line)
    from instructions.cmds import kind_checklist
    newp, oldp = (new.part if new else ""), (old.part if old else "")
    kind = "samerecipe" if co["rxSame"] else "inkjet" if co["inkjet"] else "changeover"
    got = kind_checklist(kind, sh.machine, newp, oldp)   # its work instruction (Quality › Work instructions)
    if kind == "samerecipe" and not got:   # no same-recipe instruction for it: an ordinary changeover
        co["rxSame"], kind = "", "changeover"
        got = kind_checklist(kind, sh.machine, newp, oldp)
    if kind == "samerecipe" and newp != oldp:   # the part number changes: the inkjet steps follow
        ink = kind_checklist("inkjet", sh.machine, newp, oldp)
        if ink:
            n = len(got[0])
            for st in ink[0]:
                if st.get("gate"):
                    st["gate"] = [[q + n, a] for q, a in st["gate"]]
            got = (got[0] + ink[0], got[1] + ink[1], got[2] or ink[2])
    steps, sets, wi = got or ([], [], None)
    src = "wi" if wi else "none"
    co.update({"steps": steps, "settings": sets, "src": src, "err": ""}, **({"wi": wi} if wi else {}))
    from instructions.models import Revision
    r = Revision.objects.filter(pk=wi["rev"]).first() if wi else None
    # special note cards for this filter (e.g. its 2 mm side bands) come first, each ticked like a step
    part = new.part if new else ""
    inline = {s["card"] for s in (r.steps if r else []) if s.get("card")}
    from instructions.formula import on_machine
    with on_machine(sh.line):
        notes = note_cards(sh.machine, part, old.part if old else "", inline)
    for st in co["steps"]:   # a step's questions are counted from the top of the list: the cards go first
        if st.get("gate"):
            st["gate"] = [[q + len(notes), a] for q, a in st["gate"]]
    co["steps"] = notes + co["steps"]
    co["answers"] = {}
    co["alsoRead"] = also_read(sh.machine, part, r.instruction if r else None)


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
    m = MO.objects.create(number=number, part=part, qty=int(qty) if qty else 0, status="OPEN", source="floor", line=machine,
                          ops=default_ops(item), process=((machine.code if machine else "") or "")[:12])
    pick_by_name(m)
    return m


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


def move_records(f, m, ctx):
    """Everything made under MO f moves to MO m: its counts, MO runs, QC checks, downtime, roll tags, quality issues,
    pallet tags and changeovers, and a shift running f (or changing over to it) runs m from now on. Returns those lines.
    Used when a run without an MO, or a Pending MO, gets its real MO."""
    m.produced, m.scrap = m.produced + f.produced, m.scrap + f.scrap
    m.rolls_used = (m.rolls_used or 0) + (f.rolls_used or 0)
    m.save(update_fields=["produced", "scrap", "rolls_used"])
    from hmi.models import AutoQC, QualityIssue
    from packkiosk.models import PalletTag
    for model in (MoRun, QCCheck, Downtime, RollTag, AutoQC, QualityIssue, PalletTag):
        model.objects.filter(mo=f.number).update(mo=m.number)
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
    ShiftRun.objects.filter(active=False, mo=f).update(mo=m)   # ended shifts' logs name it too
    for sh in ShiftRun.objects.filter(active=True).exclude(co=None):   # a changeover heading to it
        co = sh.co or {}
        if co.get("newMo") == f.pk:
            sh.co = {**co, "newMo": m.pk}
            sh.save(update_fields=["co"])
    return lines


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
    if part_key(f.part) not in (part_key(m.part), part_key(m.asked)) and not why:
        raise engine.Confirm(f"MO {m.number} is for {m.part}, but {f.part} was run. Say why it's still this MO.", "rxOk", "Yes, it's the right MO")
    need(not ShiftRun.objects.filter(active=True, mo=m, machine__stage="s1").exclude(mo=f).exists(),
         f"MO {m.number} is running on another line right now. Assign it once that run ends.")
    n = f.produced
    lines = move_records(f, m, ctx)
    MO.objects.filter(pk=f.pk).update(status="CLOSE", line=None, seq=0, produced=0, scrap=0, rolls_used=0)
    Job.objects.filter(mo=f).delete()
    audit(ctx, f"{f.number} ({f.part}) assigned to MO {m.number} ({m.part}): {n:,} made moved to it"
               + (f"; still running on {', '.join(lines)}" if lines else "") + (f". {why}" if why else ""))
    refresh_schedule("an MO assigned to a run without one")
    return {"msg": f"{f.number} is MO {m.number} now: {n:,} made moved to it" + (f", and {', '.join(lines)} runs it from here" if lines else "") + "."}


@cmd("floorClear", "runs.nomo")
def floor_clear(p, ctx):
    """Clear a run by filter number off the lists that wait for its MO: a test, or one nobody will match any more. Its MO runs, QC checks and stops
    stay in the history under its own number; it counts to no order. Not while a line is on it."""
    from scheduler.models import Job
    f = MO.objects.select_for_update().filter(pk=to_number(p.get("id")) or 0, source="floor").first()
    need(f and (f.status == "OPEN" or f.produced), "That run was already assigned or cleared. Reload the page.")
    sh = ShiftRun.objects.filter(active=True, mo=f).first()
    need(not sh, f"{sh.line if sh else ''} is running {f.number} now. Clear it once that run ends, or assign its MO.")
    need(not any((x.co or {}).get("newMo") == f.pk for x in ShiftRun.objects.filter(active=True).exclude(co=None)), f"A line is changing over to {f.number} now.")
    n = f.produced
    MO.objects.filter(pk=f.pk).update(status="CLOSE", line=None, seq=0, produced=0, scrap=0, rolls_used=0)
    Job.objects.filter(mo=f).delete()
    audit(ctx, f"{f.number} ({f.part}) cleared without an MO: its {n:,} made count to no order")
    refresh_schedule("a run without an MO cleared")
    return {"msg": f"{f.number} cleared." + (f" Its {n:,} made count to no order; its records stay in the history." if n else "")}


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
    for k in ("newMo", "noMo", "madeMo", "inkjet", "rxSame", "override", "made"):   # "made" was that MO's count: it isn't the next one's
        co.pop(k, None)
    co.update({"step": 2, "done": [], "steps": None, "settings": []})
    sh.co = co
    sh.save(update_fields=["co"])


def known_part(part):
    """True when the suite knows this filter: the Filter catalog (or cost sheet) or the asset database has it."""
    if (Catalog().matches(part) or [None])[0] or on_file.exists(part):
        return True
    if parts.specs_from_library() or engine.integrations.query_ready("part_spec", "part_drawing"):
        try:
            parts.pull_drawing(part_key(part))
        except Exception as e:  # noqa: BLE001
            log.warning("asset lookup for %s failed: %s", part, e)
        return on_file.exists(part)
    return False


def _filter_number(p):
    part = re.sub(r"\s+", "", str(p.get("part") or "")).upper()[:40]
    need(part, "Enter the filter number to run.")
    need(re.fullmatch(r"[A-Z0-9][A-Z0-9._/-]*", part), "A filter number is letters and numbers (and - . / _), e.g. MG4062HP.")
    need(known_part(part), f"{part} isn't in the Filter catalog, the cost sheet or the asset database. Check the number, "
                           "or add the filter in Quality › Filter catalog first.")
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
        pick_by_name(m)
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
    engine.check_recipe(p, sh.machine, m, ctx)
    old = sh.mo
    if old:   # the run by filter number becomes this MO: its count, scrap and QC checks move to it
        MO.objects.filter(pk=old.pk).update(produced=Greatest(F("produced") - q, 0), status="CLOSE", line=None, seq=0)
        MO.objects.filter(pk=m.pk).update(scrap=F("scrap") + old.scrap)
        MO.objects.filter(pk=old.pk).update(scrap=0)
        QCCheck.objects.filter(shift=sh, mo=old.number).update(mo=m.number)
    stagework.add_made(sh.machine, m.pk, q)
    sh.mo, sh.mo_count = m, q
    if not old:   # it starts where the filters counted to it began (when its recipe was loaded, as offered)
        last = MoRun.objects.filter(shift=sh).order_by("-end_time").values_list("end_time", flat=True).first()
        sh.mo_start = made_since(sh, last or sh.start, q, ctx.now)
    sh.save(update_fields=["mo", "mo_count", "mo_start"])
    if stagework.is_stage(sh.machine):
        claim(m, sh.machine, ctx.by, ctx.now)
    else:
        from scheduler.engine import place_on_line
        place_on_line(m, sh.machine, ctx.now)
    audit(ctx, f"{sh.line} now running MO {m.number} ({m.part})" + (f" in place of {old.number}" if old else "") + f", {q:,} already made")
    refresh_schedule("an MO picked at the kiosk")
    return {"msg": f"Running MO {m.number} · {m.part}" + (f" · {q:,} already made counted to it" if q else "")}


@cmd("moChange")
def mo_change(p, ctx):
    """The wrong MO was picked: the line runs another one, with no changeover. What the run counted goes to the MO it's
    really for: all of it, what was made since the machine changed to the recipe it's on (`recipe`), or only the last `qty` made (the line switched part way; the rest stays on the old MO as a
    finished run). QC checks (with their scrap), stops, roll tags and quality issues from then on follow. The old MO
    stays open on the schedule. Only this shift's log changes. Pallet tags are printed, so they're left and counted."""
    from packkiosk.models import PalletTag
    from supervisor.models import HistoryEdit
    sh = shift_of(p, ctx)
    need(sh.mo_id, f"{sh.line} isn't running an MO. Use Pick MO.")
    need(sh.mo.source != "floor", f"{sh.line} is running by filter number. A supervisor assigns its MO in Supervisor › MO runs.")
    need(not sh.co or sh.co.get("step") == 1, "A changeover is under way. Use Back in the changeover to pick another MO.")
    m = pick_order(sh.machine, str(p.get("mo") or "").strip())
    need(m, "That MO is not open. Check the number. If it isn't in the suite yet, a supervisor can add it in End order: changeover.")
    need(m.pk != sh.mo_id, f"{sh.line} is already running MO {m.number}.")
    need(not running_elsewhere(m, sh.machine), f"MO {m.number} is already running on another machine.")
    need(not queued_elsewhere(m, sh.machine) or (ctx.user and perms.can(ctx.user, "runs.nomo")),
         f"MO {m.number} is scheduled on {m.line.name if m.line else ''}. A supervisor can move it here (Supervisor button).")
    why = re.sub(r"\s+", " ", str(p.get("why") or "")).strip()[:200]
    need(why, "Say why (e.g. the wrong MO was scanned at the start of the shift).")
    engine.check_recipe(p, sh.machine, m, ctx)
    old, since, held = sh.mo, sh.mo_start or sh.start, recipe_cut(sh)[1]
    total = sh.mo_count + held   # held: made since the machine changed recipe, on no MO yet
    if p.get("all"):
        q = total
    elif p.get("recipe"):
        rs = engine.recipe_since(sh)
        need(rs, f"{sh.line} doesn't report its recipe. Say how many instead.")
        q = min(total, rs["made"])
    else:
        n = to_number(p.get("qty")) if str(p.get("qty") or "").strip() else None
        need(n is not None and n == int(n) and 0 <= n <= total, f"How many of the {total:,} made are MO {m.number}? (a whole number, up to {total:,})")
        q = int(n)
    stays = total - q
    at = since if not stays else max(since, rs["at"]) if p.get("recipe") else made_since(sh, since, q, ctx.now)
    logged = run_scrap(sh, old)
    stagework.add_made(sh.machine, old.pk, stays - sh.mo_count)
    stagework.add_made(sh.machine, m.pk, q)
    left = max(0, logged - records_to(sh, old, m, at))
    if stays:
        MoRun.objects.create(shift=sh, line=sh.line, mo=old.number, item=old.part, qty=stays, scrap=left, machine_qty=stays, start_time=since, end_time=at)
    else:
        ChangeoverPiece.objects.filter(shift=sh, new_mo=old.number, end__gte=since).update(new_mo=m.number)
    if stagework.is_stage(sh.machine):
        stagework.end_job(sh.machine, old, False, ctx.now)
    sh.mo, sh.mo_count, sh.mo_start = m, q, at
    sh.co, sh.rx, sh.override, sh.qc_after_co, sh.qc_due_at = None, None, None, True, None
    sh.save()
    if stagework.is_stage(sh.machine):
        claim(m, sh.machine, ctx.by, ctx.now)
    else:
        from scheduler.engine import place_on_line
        place_on_line(m, sh.machine, ctx.now)
        claim(m, sh.machine, ctx.by, ctx.now)
    HistoryEdit.objects.create(t=ctx.now, by=ctx.by, kind="log", obj_id=sh.pk, line=sh.line, field="MO running",
                               old=f"MO {old.number} ({old.part}), {total:,} made", why=why,
                               new=f"MO {m.number} ({m.part}), {q:,} made" + (f"; {stays:,} stay on MO {old.number}" if stays else ""))
    said = f"{sh.line}: MO {old.number} ({old.part}) changed to MO {m.number} ({m.part}) by {ctx.by}, {q:,} made moved to it" \
           + (f", {stays:,} stay on MO {old.number}" if stays else "") + f". {why}"
    audit(ctx, said)
    notify(said, "planner")
    refresh_schedule("an MO corrected at the kiosk")
    tags = PalletTag.objects.filter(line=sh.line, mo=old.number, t__gte=at, voided=False).count()
    return {"msg": f"Running MO {m.number} · {m.part}. {q:,} made moved to it."
                   + (f" {tags} pallet tag{'' if tags == 1 else 's'} printed with MO {old.number}: void and print again." if tags else "")}


def records_to(sh, old, new, at):
    """This log's records of the old MO from `at` on become the new MO's: QC checks (their scrap moves with them), the
    vision system's checks, quality issues, roll tags and stops. Returns the scrap moved."""
    from hmi.models import AutoQC, QualityIssue
    mine = dict(shift=sh, mo=old.number)
    checks = QCCheck.objects.filter(**mine, t__gte=at)
    x = checks.aggregate(s=Sum("scrap"), d=Sum("scrapped"))
    scrap = int(x["s"] or 0) + int(x["d"] or 0)
    MO.objects.filter(pk=old.pk).update(scrap=Greatest(F("scrap") - scrap, 0))
    MO.objects.filter(pk=new.pk).update(scrap=F("scrap") + scrap)
    checks.update(mo=new.number, item=new.part)
    AutoQC.objects.filter(**mine, t__gte=at).update(mo=new.number, item=new.part)
    QualityIssue.objects.filter(**mine, t__gte=at).update(mo=new.number, part=new.part)
    RollTag.objects.filter(**mine, t__gte=at).update(mo=new.number)
    Downtime.objects.filter(**mine, start_time__gte=at).update(mo=new.number)
    return scrap


def tie_offer(sh):
    """The next MO is picked, but the machine was already on its present recipe before End order, and that recipe is
    certainly another filter's than the old MO's (recipes.names_another): what was made since was the new MO's. {"at", "n", "recipe", "whole", "old", "new", "run"} to ask about,
    or None (asked already, an inkjet or same-recipe changeover, or nothing to move)."""
    from hmi.recipes import names_another
    co = sh.co or {}
    if co.get("step") != 3 or co.get("tie") or co.get("recipeAt") or co.get("inkjet") or co.get("rxSame") or not co.get("endAt"):
        return None
    old, new, rs = MO.objects.filter(pk=co.get("oldMo") or 0).first(), MO.objects.filter(pk=co.get("newMo") or 0).first(), engine.recipe_since(sh)
    end = from_ms(co["endAt"])
    if not (old and new and rs) or old.pk == new.pk or rs["at"] >= end or not names_another(old.part, sh.line, rs["recipe"], learned=False):
        return None
    run = MoRun.objects.filter(shift=sh, mo=old.number).order_by("-end_time", "-id").first()
    if not run:
        return None
    at = max(rs["at"], run.start_time)
    made = PpmReading.objects.filter(shift=sh, t__gt=at, t__lte=end).aggregate(n=Sum("units"))["n"] or 0
    n = run.qty if at <= run.start_time else min(run.qty, int(made) + int(co.get("oldMade") or 0))
    return {"at": at, "n": n, "recipe": rs["recipe"], "whole": rs["whole"], "old": old, "new": new, "run": run} if n > 0 else None


@cmd("coTie")
def co_tie(p, ctx):
    """The answer to tie_offer. Yes: the new MO starts when the recipe was loaded. What the old MO was given since moves to
    it with its records, and what the machine makes on this recipe from now on is the new MO's too."""
    from supervisor.models import HistoryEdit
    sh = shift_of(p, ctx)
    tie = tie_offer(sh)
    need(tie, "That was already answered.")
    co, old, new, run, at, n = sh.co, tie["old"], tie["new"], tie["run"], tie["at"], tie["n"]
    if str(p.get("yes")) != "1":
        sh.co = {**co, "tie": "no"}
        sh.save(update_fields=["co"])
        return {}
    was = f"{run.qty:,} on MO {old.number}, ended {engine.fmt_t(run.end_time)}"
    scrap = records_to(sh, old, new, at)
    stagework.add_made(sh.machine, old.pk, -n)
    run.qty, run.scrap, run.end_time = run.qty - n, max(0, run.scrap - scrap), max(at, run.start_time)
    if run.machine_qty is not None:
        run.machine_qty = max(0, run.machine_qty - n)
    HistoryEdit.objects.create(t=ctx.now, by=ctx.by, kind="morun", obj_id=run.pk, line=sh.line, field="Moved to the next MO", old=was,
                               new=f"{n:,} moved to MO {new.number}, from {engine.fmt_t(at)}", why=f"The machine was on recipe {tie['recipe']} since then")
    if run.qty or run.scrap or run.rolls:
        run.save()
    else:
        run.delete()   # the old MO never ran here
    sh.co = {**co, "tie": "yes", "pending": int(co.get("pending") or 0) + int(co.get("sameRx") or 0) + n, "sameRx": 0, "oldMade": 0,
             "oldRecipe": "", "recipeAt": ms(at), "ended": {**(co.get("ended") or {}), "qty": run.qty}}
    sh.save(update_fields=["co"])
    audit(ctx, f"{sh.line}: MO {new.number} ({new.part}) starts at {engine.fmt_t(at)}, when the machine was on recipe {tie['recipe']}: "
               f"{n:,} made since moved to it from MO {old.number} ({old.part})")
    return {"msg": f"MO {new.number} starts at {engine.fmt_t(at)}, with {n:,} already made."}


def made_since(sh, since, q, t):
    """When the last q filters of this run began, from the machine's minute readings; t when q is 0, and `since` when
    the readings don't add up to q."""
    if not q:
        return t
    n = 0
    for r_t, units in PpmReading.objects.filter(shift=sh, t__gt=since).order_by("-t").values_list("t", "units"):
        n += units or 0
        if n >= q:
            return max(since, r_t - timedelta(minutes=1))
    return since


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
        steps = co_steps(co, sh.line)
        st = steps[i] if 0 <= i < len(steps) else {}
        from instructions.models import Instruction
        from instructions.skills import check
        check(Instruction.objects.filter(pk=st.get("wi") or (co.get("wi") or {}).get("id") or 0).first(), ctx.user, ctx.now)   # skills it needs
        if st.get("cap"):   # a step that asks for a value: recorded in this changeover first (instructions/capture.py)
            from instructions.capture import last
            need(last(st.get("wi"), st.get("sid"), sh.line, since=from_ms(co.get("start")) if co.get("start") else None),
                 f"Record the {st['cap']['label'].lower()} first, then tick the step.")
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


def settle_count(sh, co, new, t):
    """At Finish, what was kept aside is given out: on an inkjet changeover the machine's count beyond the operator's
    count and what the old recipe made go to the new MO (the line never stopped making it); on a full changeover
    the old recipe's filters were the old filter's: the old MO's. Returns the count check kept with the changeover:
    where the count switched, by the tap and by the machine's recipe, and how many went to each MO."""
    from hmi.engine import co_to_old, fmt_t
    same, surplus = int(co.pop("sameRx", 0) or 0), int(co.get("surplus") or 0)
    if co.get("inkjet") or co.get("rxSame"):
        moved = same + surplus
        if moved:
            co["pending"] = int(co.get("pending") or 0) + moved
        if co.get("inkAt") and co.get("endAt") and co["inkAt"] > co["endAt"] and co.get("oldMo"):
            # the inkjet changed to the new part number after the tap: what was made until then is the old MO's
            made = PpmReading.objects.filter(line=sh.line, t__gt=from_ms(co["endAt"]), t__lte=from_ms(co["inkAt"])).aggregate(n=Sum("units"))["n"] or 0
            back = min(int(made) + surplus, int(co.get("pending") or 0) + int(co.get("made") or 0))
            held = min(back, int(co.get("pending") or 0))
            co["pending"] = int(co.get("pending") or 0) - held
            if back > held:
                stagework.add_made(sh.machine, new.pk, held - back)
                co["made"] = int(co.get("made") or 0) - (back - held)
            co_to_old(sh, co, back, from_ms(co["inkAt"]))
    elif same:
        co_to_old(sh, co, same, t)
    old = MO.objects.filter(pk=co.get("oldMo")).first() if co.get("oldMo") else None
    ended = co.get("ended") or {}
    rx_to = current_recipe(sh)
    check = {"tap": fmt_t(from_ms(co["endAt"])) if co.get("endAt") else "", "recipeAt": fmt_t(from_ms(co["recipeAt"])) if co.get("recipeAt") else "",
             "recipeFrom": co.get("oldRecipe") or "", "recipeTo": rx_to, "inkjet": bool(co.get("inkjet")), "rxSame": co.get("rxSame") or "",
             "inkAt": fmt_t(from_ms(co["inkAt"])) if co.get("inkAt") else "",
             "oldMo": old.number if old else "", "oldCount": int(ended.get("qty") or 0) + int(co.get("oldMade") or 0),
             "newMo": new.number, "newBefore": int(co.get("made") or 0) + int(co.get("pending") or 0)}
    from hmi.recipes import recipe_for
    check["expected"], check["newPart"] = recipe_for(new.part, sh.line)[0], new.part
    check["note"] = count_note(check)
    if check["expected"] and rx_to and rx_to != check["expected"]:
        notify(f"{sh.line} started MO {new.number} ({new.part}) on recipe {rx_to}, but {new.part} runs on {check['expected']}. "
               "Check the machine's recipe.", "co", lines=[sh.line])
    return check


def count_view(sh, co, new):
    """The changeover screen's count check, as it stands: where the count switched (the tap, the machine's recipe),
    how many each MO has, and whether the machine is on the new filter's recipe."""
    from hmi.engine import fmt_t
    from hmi.recipes import recipe_for
    old = MO.objects.filter(pk=co.get("oldMo")).first() if co.get("oldMo") else None
    ended = co.get("ended") or {}
    same, surplus = int(co.get("sameRx") or 0), int(co.get("surplus") or 0)
    now_rx, from_rx = current_recipe(sh), co.get("oldRecipe") or ""
    exp, how = recipe_for(new.part, sh.line) if new else ("", "")
    v = {"oldMo": old.number if old else "", "oldCount": int(ended.get("qty") or 0) + int(co.get("oldMade") or 0),
         "newMo": new.number if new else "", "newCount": int(co.get("made") or 0) + int(co.get("pending") or 0),
         "aside": same + surplus, "rxFrom": from_rx, "rxNow": now_rx, "expected": exp,
         "expectedHow": "3D filter builder" if how == "set" else "its last run" if how == "learned" else "",
         "wrong": bool(exp and now_rx and now_rx != exp)}
    if (co.get("inkjet") or co.get("rxSame")) and co.get("inkAt"):
        v["how"] = (f"The inkjet changed to the new part number at {fmt_t(from_ms(co['inkAt']))}: filters until then go to "
                    + (f"MO {v['oldMo']}" if v["oldMo"] else "the old MO") + f", filters from then on to MO {v['newMo']}. The counts are divided at Finish.")
    elif co.get("inkjet") or co.get("rxSame"):
        v["how"] = (("Inkjet changeover" if co.get("inkjet") else f"Same recipe ({co['rxSame']})") + ": the count switched when you tapped changeover"
                    + (f" at {fmt_t(from_ms(co['endAt']))}" if co.get("endAt") else "") + ". "
                    + (f"MO {v['oldMo']} keeps your count; " if v["oldMo"] else "")
                    + f"everything since, and {surplus:,} the machine counted beyond your count, goes to MO {v['newMo']}.")
    elif co.get("recipeAt"):
        v["how"] = f"The machine changed recipe {from_rx or '?'} → {now_rx or '?'} at {fmt_t(from_ms(co['recipeAt']))}: filters from then on go to the new MO."
    elif from_rx:
        v["how"] = f"Waiting for the machine to change recipe from {from_rx}: filters on {from_rx} still go to " + (f"MO {v['oldMo']}." if v["oldMo"] else "the old MO.")
    else:
        v["how"] = "The machine doesn't report its recipe: the count switched at End order."
    return v


def current_recipe(sh):
    """The recipe the machine reported last on this log ("" when it doesn't report one)."""
    from hmi.models import PpmReading
    return (PpmReading.objects.filter(shift=sh).exclude(recipe="").order_by("-t").values_list("recipe", flat=True).first() or "")


def count_note(c):
    """The count check in words, for the changeover's record and the kiosk."""
    how = (f"when the inkjet changed to the new part number at {c['inkAt']}" if c.get("inkAt") and (c["inkjet"] or c.get("rxSame")) else
           "by the tap on changeover (inkjet changeover: the recipe stays)" if c["inkjet"] else
           f"by the tap on changeover (same recipe {c['rxSame']}: the recipe stays)" if c.get("rxSame") else
           f"by the machine's recipe change {c['recipeFrom'] or '?'} → {c['recipeTo'] or '?'} at {c['recipeAt']}" if c["recipeAt"] else
           f"by the tap on End order at {c['tap']} (the machine didn't report a recipe change)")
    old = f"MO {c['oldMo']} {c['oldCount']:,}" if c["oldMo"] else "no previous MO"
    out = f"Count switched {how}. {old}; MO {c['newMo']} {c['newBefore']:,} before Finish."
    if not c["inkjet"] and not c.get("rxSame") and c["recipeFrom"] and c["recipeTo"] == c["recipeFrom"]:
        out += f" Check: the machine is still on {c['recipeTo']}, the old filter's recipe."
    if c.get("expected") and c["recipeTo"] and c["recipeTo"] != c["expected"]:
        out += f" Check: {c['newPart']} runs on {c['expected']}, the machine is on {c['recipeTo']}."
    return out


@cmd("coFinish")
def co_finish(p, ctx):
    sh = shift_of(p, ctx)
    co = sh.co
    need(co and co.get("step") == 3, "Pick the next MO first.")
    n, d = co_counts(co, sh.line)
    need(d >= n, f"Finish all {n} steps first ({d} done).")
    chk = engine.counter_check(sh)
    need(not chk or chk["cleared"], f"Clear the parts counter on {sh.line} first: it still reads {chk['reads'] if chk else 0:,}. "
                                    "Once it reads 0, tap Finish again (the screen sees it within a minute).")
    m = MO.objects.select_for_update().filter(pk=co["newMo"]).first()
    m = m if m and (stagework.can_run(sh.machine, m) if stagework.is_stage(sh.machine) else m.status == "OPEN") else None
    need(m, "That MO was closed or removed while you were setting up. Pick the next MO again.")
    need(not running_elsewhere(m, sh.machine), f"MO {m.number} started running on another machine. Pick a different MO.")
    engine.check_recipe(p, sh.machine, m, ctx)
    claim(m, sh.machine, ctx.by, ctx.now)
    split = settle_count(sh, co, m, ctx.now)
    co_piece(sh, ctx.now, "finished", note=split["note"])   # the count check, kept with the changeover
    from instructions.cmds import ack_from_changeover
    ack_from_changeover(co, ctx.user, sh.line, ctx.now)   # finishing it from a work instruction counts as reading it
    pending = int(co.get("pending") or 0)   # made before this MO was picked: this MO's
    if pending:
        stagework.add_made(sh.machine, m.pk, pending)
    made = int(co.get("made") or 0) + pending   # filters already given to this MO during the changeover
    # the new MO's time starts at the tap on changeover for an inkjet changeover (the line never stopped), else when
    # the machine changed to its recipe, if it reported that before Finish
    began = (from_ms(co["inkAt"]) if (co.get("inkjet") or co.get("rxSame")) and co.get("inkAt") else
             from_ms(co["endAt"]) if (co.get("inkjet") or co.get("rxSame")) and co.get("endAt") else
             from_ms(co["recipeAt"]) if co.get("recipeAt") else ctx.now)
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
    left = 0
    if run:   # the counts kept aside are settled as Finish settles them, so the new MO gets what it made
        claim(new, sh.machine, ctx.by, ctx.now)
        settle_count(sh, co, new, ctx.now)
        made = int(co.get("made") or 0)
        pending = int(co.get("pending") or 0)
        if pending:
            stagework.add_made(sh.machine, new.pk, pending)
        sh.mo, sh.mo_start, sh.mo_count = new, ctx.now, made + pending
        sh.qc_after_co, sh.qc_due_at = True, None
    else:   # no MO to give them to: the old recipe's filters still go to the old MO, the rest is noted
        from hmi.engine import co_to_old
        same = int(co.pop("sameRx", 0) or 0)
        if same:
            co_to_old(sh, co, same, ctx.now)
        left = int(co.get("pending") or 0)
        sh.mo, sh.mo_start, sh.mo_count = None, ctx.now, 0
    sh.state = "stopped" if sh.stop_start else "running"
    sh.co = None
    sh.save()
    what = f"running MO {new.number} ({new.part})" if run else "with no MO (Pick MO at the kiosk)"
    audit(ctx, f"{sh.line}: changeover force-ended by {ctx.by}, {what}" + (f", {skipped} step{'s' if skipped != 1 else ''} not checked" if skipped else "")
               + (f", {left:,} filters made before an MO was picked not given to any MO" if left else "") + f". {why}")
    notify(f"{ctx.by} force-ended the changeover on {sh.line}: {why}. The line is {what}.", "schedule", lines=[sh.line])
    if run:
        event("mo_start", {"line": sh.line, "mo": new.number, "item": new.part, "steps_from": "force-ended"})
        from scheduler.engine import place_on_line
        if place_on_line(new, sh.machine, ctx.now):
            refresh_schedule("an MO started on another line than planned")
    return {"msg": f"Changeover on {sh.line} ended. The line is {what}."}
