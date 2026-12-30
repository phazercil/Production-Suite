import json
import math
import re
from datetime import date, timedelta

from django.conf import settings
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST

from plant.models import MO, SPEED_MODES, STAGE_ORDER, STAGES, CostItem, Machine, PlantSettings, Shift
from plant.util import Catalog, from_ms, ms, now

from hmi.views import current_person, touch
from plant.api import BadRequest, json_api, to_int

from . import imports
from . import changes
from .engine import ms_from_date as ms_day
from .engine import compute, config_sig, fmt_dt, fmt_n, load_world, rate_for, refresh_floor_queue, settle_starts, snap_to, start_for_end, unfollow_after
from .models import Job, job_key, keep_made, off_hold

TIME_RE = re.compile(r"^([01]?\d|2[0-3]):[0-5]\d$")


ROUTES = ("lines", "orders", "parts", "changes")


@ensure_csrf_cookie
def board(request):
    return render(request, "scheduler/board.html", {"mode": "scheduler"})


def viewer(request):
    """The board to look at only, for a TV or a kiosk: no menus, no orders list, nothing to click, and it keeps to now by itself.
    ?scale=day opens on today instead of the week."""
    return render(request, "scheduler/viewer.html", {"mode": "scheduler", "kiosk_lock": True})


def board_route(request, route):
    """/scheduler/lines/, /scheduler/orders/, /scheduler/parts/, /scheduler/changes/: the Scheduler opened on that page."""
    if route == "shifts":   # the old Machine schedule page: shifts are on the Plant Calendar
        from django.http import HttpResponseRedirect
        return HttpResponseRedirect("/schedule/")
    if route not in ROUTES:
        from django.http import HttpResponseRedirect
        return HttpResponseRedirect("/scheduler/")
    return board(request)


def body(request):
    """The JSON object a screen sent; anything else (bad JSON, a list, a number) counts as empty."""
    try:
        data = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def ok(**kw):
    return JsonResponse({"ok": True, **kw})


def fail(msg, status=400):
    return JsonResponse({"ok": False, "error": msg}, status=status)


# Crew wages per run and crew cost per hour on the board. Off for now (owner's call, 1.9.69): set True to show them again to
# people with the "costs.view" permission.
SHOW_CREW_COSTS = False


def _costs(me):
    from plant import perms
    return SHOW_CREW_COSTS and perms.can(me, "costs.view")


def result_json(r, lead=False, issues=None):
    """One run as the board gets it. `issues`: its issues from conflicts.by_run (the whole board's, so tooling
    conflicts with other lines are in); without them, only what the engine raised while placing it."""
    out = {k: r[k] for k in ("id", "moId", "op", "machineId", "rate", "basis", "eff", "gross", "qty", "scrap", "dt", "coMin", "runMin", "start",
                             "runStart", "end", "warn", "waiting", "paced", "overlap", "pushed", "late", "reqStart", "follow")}
    out["pace"] = r.get("pace")
    out["inkjet"] = r.get("inkjet", False)
    from . import conflicts
    out["issues"] = [{**x, "levelName": conflicts.LEVEL_NAME[x["level"]]}   # each with its level, worst first
                     for x in (list(r.get("issues") or []) if issues is None else issues)]
    out["level"] = conflicts.worst(out["issues"])
    out["runSegs"] = r["runSegs"]
    out["unplanned"] = r.get("unplanned", False)
    out["running"] = r.get("running", False)
    out["passed"] = r.get("passed", False)
    for k in ("part", "parts", "rest", "split"):
        out[k] = r.get(k)
    if lead and r.get("laborCost") is not None:  # wages are for shift leads only
        out["laborCost"] = r["laborCost"]
    return out


def labor_json(world, lead, a=None, b=None):
    """The Labor Budget plan as the board uses it. Crew cost per hour only for shift leads."""
    plan = world.get("labor")
    lines = {}
    for mid, info in (world.get("laborLines") or {}).items():
        lines[mid] = {"line": info["line"], "shifts": {str(sid): {k: v for k, v in sh.items() if lead or k != "costPerHour"}
                                                        for sid, sh in info["shifts"].items()}}
    from labor.sync import budget_diff
    return {"on": bool(plan), "diff": {str(k): v for k, v in budget_diff().items()}, "enabled": world["cfg"].get("useLabor", True), "version": plan.version if plan else 0,
            "lines": lines, "days": _cal_days(a, b) if a and b else {}}


def _cal_days(a, b):
    """The plant calendar's special days (Schedule › Calendar) between two times."""
    from plant.schedule import special_days
    from plant.util import from_ms, local
    return special_days(local(from_ms(a)).date(), local(from_ms(b)).date())


def mo_json(mo, cat, library=None):
    item = cat.item_for(mo)
    ms_ = cat.matches(mo["part"])
    return {**mo, "item": item, "matches": ms_ if len(ms_) > 1 else [], **part_names(mo["part"], library)}


def part_names(part, library=None):
    """How the board names a filter: {"no": the number the plant goes by (MG4128, or AQ1290 for one ordered by it), "aq": the small one after
    it: its AQ base number, or which filter of the AQ number it is ("Particulate")}. "" when the Filter catalog doesn't say. `library`: specs.all(),
    read once by a caller with many."""
    from plant import specs
    from plant.util import part_key
    no = part_key(part or "")
    s = (specs.all() if library is None else library).get(no)
    if no.startswith("AQ"):
        no, _, which = no.partition("-")
        return {"no": no, "aq": which.capitalize() if which != "HEPA" else which}
    base = specs.base(s.x) if s else ""
    return {"no": no, "aq": base if base != no else ""}


def _conflicts(world, sch, per):
    """The board's conflict list and how many of each level (scheduler/conflicts.py)."""
    from . import conflicts
    items = conflicts.conflicts(world, sch, per)
    return {"items": items, "counts": conflicts.counts(items)}


def _shift_on():
    """The lines whose stage is locked: someone is logged in on the shift there, or an MO is running. The log that
    always runs while a machine sends data (nobody logged in, no MO) doesn't lock it: nothing is counted to a stage."""
    from django.db.models import Q

    from hmi.models import ShiftRun
    return sorted(set(ShiftRun.objects.filter(active=True, machine__isnull=False)
                      .filter(Q(person__isnull=False) | ~Q(user_name="") | Q(mo__isnull=False)).values_list("machine_id", flat=True)))


def _tooling(world):
    """For Lines & Shifts and the bars: the sets the 3D library names, and the sets each order's filter needs."""
    from . import tooling
    return {"sets": tooling.sets_named(), "needs": {mo["id"]: tooling.needs(mo["part"]) for mo in world["mos"].values()},
            "kinds": [{"key": k, "name": n} for k, n in tooling.KINDS]}


def _pending_matches():
    from hmi import engine
    return engine.pending.matches_json()


@json_api
@require_GET
def state(request):
    world = load_world()
    sch = compute(world)
    st = PlantSettings.load()
    a, b = request.GET.get("from"), request.GET.get("to")
    work, hist = {}, []
    if a and b and a.isdigit() and b.isdigit() and 0 < int(a) < int(b) and int(b) - int(a) <= 400 * 86_400_000:
        a, b = int(a), int(b)
        for m in world["cfg"]["machines"]:
            work[m["id"]] = sch["cal"].between(m, a, b)
        from .engine import history
        hist = history(world, sch["cal"], a, b)
    cat = world["catalog"]
    from plant import perms, specs
    library = specs.all()
    hist = [{**h, **part_names(h["part"], library)} for h in hist]
    me, _ = current_person(request)
    lead = _costs(me)   # labor cost per run
    edit = perms.can(me, "schedule.edit")
    from . import conflicts as cf
    per = cf.by_run(world, sch)
    from .stagetags import tags as stage_tags
    hold = on_hold(world, sch)
    closed = [{"id": m.pk, "mo": m.floor_number, "part": m.part, "qty": m.qty, "produced": m.produced, "scrapped": m.scrap,
               "updated": ms(m.updated)} for m in MO.objects.filter(status="CLOSE", parent__isnull=True).order_by("-updated")[:25]]
    return ok(me={"name": me.name, "lead": edit, "close": perms.can(me, "orders.close")} if me else None, closed=closed, editLocked=settings.SUITE["SCHEDULER_REQUIRE_LEAD"] and not edit,
              cfg=world["cfg"], cfgSig=config_sig(world["cfg"]), modes=SPEED_MODES, mos=[mo_json(m, cat, library) for m in world["mos"].values()],
              jobs=world["jobs"], res={k: result_json(r, lead, per.get(k, [])) for k, r in sch["res"].items()}, byM=sch["byM"], work=work, hist=hist,
              conflicts=_conflicts(world, sch, per), bv=changes.version(), tooling=_tooling(world),
              shiftOn=_shift_on(),   # lines whose stage is locked: someone logged in or an MO running there (save_config)
              labor=labor_json(world, lead, *( (a, b) if work else (None, None))),
              catalog={"count": len(cat.items), **(st.catalog_source or {})}, v=st.version, now=ms(now()),
              pending=_pending_matches() if edit else [], onHold=hold,
              stageTags=stage_tags(world, sch, {(h["moId"], h["op"]) for h in hold}))


def mutate(fn):
    """Every change runs in one transaction, then the Stage 1 queues on the floor are rebuilt."""
    def wrap(request, *a, **kw):
        if settings.SUITE["SCHEDULER_REQUIRE_LEAD"]:
            me, note = current_person(request)
            from plant import perms
            if not perms.can(me, "schedule.edit"):
                return JsonResponse({"ok": False, "login": True, "error": note or "Log in as someone allowed to change the schedule."}, status=403)
            touch(request)
        p = body(request) if (request.content_type or "").startswith("application/json") else {}
        me = current_person(request)[0]
        with transaction.atomic():
            # A board loaded before someone else's change sends an older version: refused, so nobody's move is undone
            # unseen. (A caller that sends no version isn't checked: imports, and anything that isn't the board.)
            if p.get("bv") and p["bv"] != changes.version():
                return JsonResponse({"ok": False, "stale": True, "error": "The board changed; reloaded. Check it and make your change again."}, status=409)
            settle_starts()
            before = changes.snapshot()
            with changes.recording(by=me.name if me else "", via=request.path.rstrip("/").split("/api/scheduler/")[-1], why=p.get("why") or ""):
                r = fn(request, *a, **kw)
            if getattr(r, "status_code", 200) >= 400:
                transaction.set_rollback(True)
            else:
                unfollow_after(before, changes.snapshot())
        if getattr(r, "status_code", 200) < 400:
            refresh_floor_queue(by="the Scheduler")
        return r
    return require_POST(wrap)


@json_api
@mutate
def put_job(request):
    p = body(request)
    mo = MO.objects.filter(pk=to_int(p.get("moId"), "order")).first()
    m = Machine.objects.filter(pk=to_int(p.get("machineId"), "line")).first()
    op = p.get("op")
    req = from_ms(to_int(p.get("reqStart"), "start time"))
    if not mo or not m or op not in STAGE_ORDER:
        return fail("That order or line no longer exists.")
    if m.stage != op:
        return fail(f"That work can only go on a {dict([('s1','Stage 1'),('eb','End Band'),('ac','Arts & Crafts'),('gb','Glue Bead'),('pk','Packaging')])[op]} line.")
    from hmi.models import ShiftRun
    if op == "s1" and to_int(p.get("part") or 1, "part") == 1 and ShiftRun.objects.filter(active=True, mo=mo).exclude(machine=m).exists():
        return fail(f"MO {mo.number} is running on another machine right now. Move it after that run is changed over.")
    part = to_int(p.get("part") or 1, "part")
    if part != 1 and not Job.objects.filter(mo=mo, op=op, part=part).exists():
        return fail("That part of the split was merged back. Reload the board.")
    if op == "s1" and mo.status != "OPEN" and part == 1:
        return fail(f"MO {mo.number} is closed, so its Stage 1 run is finished.")
    split = p.get("splitQty") not in (None, "")
    if split and (part != 1 or Job.objects.filter(mo=mo, op=op).exists()):
        return fail("This stage is already on the board: split it from its bar.")
    if p.get("reqEnd") and not split:   # a requested end: the start is worked back from it, as Preview showed it
        world, key = load_world(), job_key(mo.pk, op, part)
        at, why = start_for_end(world, {**world["jobs"], key: {**world["jobs"].get(key, {}), "id": key, "moId": mo.pk, "op": op, "part": part,
                                                              "machineId": m.pk, "reqStart": ms(req), "follow": False}}, key, to_int(p["reqEnd"], "end time"))
        if at is None:
            return fail(why)
        req = from_ms(at)
    snapped = ""
    if p.get("near"):   # dropped against another run on the board: right after it, or ending where it starts
        world, key = load_world(), job_key(mo.pk, op, part)
        mine = {**world["jobs"].get(key, {}), "id": key, "moId": mo.pk, "op": op, "part": part, "machineId": m.pk, "reqStart": ms(req), "follow": False}
        if split:   # (not on the board yet: sized as the part being made now)
            mine["split"] = {"mode": "qty", "qty": to_int(p.get("splitQty"), "quantity"), "at": None, "base": _made(mo, op)}
        at, hold, snapped = snap_to(world, {**world["jobs"], key: mine}, key, str(p["near"]), p.get("side") == "before")
        if at is None:
            return fail(snapped)
        req = from_ms(at)
        for k, t in hold.items():
            o = world["jobs"][k]
            Job.objects.filter(mo_id=o["moId"], op=o["op"], part=o["part"]).update(req_start=from_ms(t))
    if part == 1:   # its rest was on hold: scheduling it puts that back (its count stays on the job)
        off_hold(mo.pk, op)
    j, _ = Job.objects.update_or_create(mo=mo, op=op, part=part, defaults={
        "machine": m, "req_start": req, "follow": None if p.get("hold") is None else not p["hold"]})   # (None: engine.decide_follow says)
    if split:
        return _presplit(j, mo, op, p)
    return ok(note=_behind_running(j, req) or snapped)


def _behind_running(j, req):
    """Put in front of the MO its line is running now, what the board did with it: left there, before that MO began (a run the
    line went past, engine.passed_by), or put after it. "" when it's neither."""
    if req >= now():
        return ""
    world = load_world()
    sch = compute(world)
    r = sch["res"].get(j.key)
    on = next((sch["res"][k] for k in sch["byM"].get(j.machine_id, []) if sch["res"][k]["running"]), None)
    if not r:
        return ""
    if r["running"]:
        return _running_now(j, req)
    moved = r["start"] - ms(req) > 5 * 60_000   # (put on top of something that ran: engine.free_place)
    if r.get("behind") and moved:
        return (f"Another MO really ran on {j.machine.name} then. MO {j.mo.s2k_number} is in the next free time after it, {fmt_dt(r['start'])}, "
                f"with {fmt_n(r['qty'])} still to make.")
    if r.get("passed"):
        return (f"MO {j.mo.s2k_number} stays at {fmt_dt(r['start'])}, with {fmt_n(r['qty'])} still to make. "
                "Click it to move it forward, or to give it what ran without an MO.")
    if not on:
        return f"Another MO really ran on {j.machine.name} then, so MO {j.mo.s2k_number} is planned from {fmt_dt(r['start'])}." if moved else ""
    return (f"{j.machine.name} is running MO {world['mos'][on['moId']]['mo']} now, so MO {j.mo.s2k_number} can only go after it: {fmt_dt(r['start'])}. "
            f"It still has {fmt_n(r['qty'])} to make. If some of those were already made, give them to it in Ran without an MO.")


def _running_now(j, req):
    """The MO its line is running now, put back to an earlier time: what's left can only be made from now, and what it made is the blocks
    behind it. What the machine made on its recipe before the MO was on it is given to it first (unassigned.fit_to_recipe, which otherwise
    runs every 5 minutes), and anything still without an MO since then is named."""
    from hmi.models import MoRun, ShiftRun
    from hmi.recipes import runs_on

    from .unassigned import fit_to_recipe, stretches
    fit_to_recipe(now())
    line, no = j.machine.name, j.mo.s2k_number
    sh = ShiftRun.objects.filter(active=True, machine=j.machine, mo__isnull=False).first()
    began = [x for x in (*MoRun.objects.filter(line=line, mo=j.mo.number, end_time__gt=req).values_list("start_time", flat=True),
                         sh and (sh.mo_start or sh.start)) if x]
    out = f"MO {no} is running now, so what's left to make starts from now."
    if began:
        out += f" What it already made is the blocks behind it, from {fmt_dt(ms(min(began)))}."
    loose = sum(s["made"] for s in stretches(line, req, now())[0] if not s["live"] and s["recipe"] and runs_on(j.mo.part, line, s["recipe"]))
    if loose:
        out += f" {fmt_n(loose)} more were made on its recipe with no MO: give them to it in Ran without an MO."
    elif began and min(began) - req > timedelta(minutes=5):
        out += " Nothing was counted on its recipe without an MO before that."
    return out


def _made(mo, op):
    """What a stage has made so far, as the engine counts it (Stage 1: good filters less scrap; later stages count
    their whole order, so nothing)."""
    return float(max(0, (mo.produced or 0) - (mo.scrap or 0))) if op == "s1" else 0.0


def _presplit(j, mo, op, p):
    """Split before it goes on the board: part 1 makes `splitQty`; the rest is parked (Orders › On hold) or, with
    rest="after", goes right after part 1 on the same line. Same rules as the Split dialog's By quantity."""
    total = float(mo.qty or 0) - (float(mo.produced or 0) if op == "s1" else 0)
    try:
        q = float(p.get("splitQty"))
    except (TypeError, ValueError):
        return fail("Type how many to make now.")
    if not 0 < q < total:
        return fail(f"Make between 1 and {int(total) - 1:,} now (the stage has {int(total):,} to make).")
    j.split_mode, j.split_qty, j.split_base = "qty", q, _made(mo, op)
    j.save(update_fields=["split_mode", "split_qty", "split_base"])
    if p.get("rest") == "after":
        r1 = compute(load_world())["res"].get(j.key)
        Job.objects.create(mo=mo, op=op, part=2, machine=j.machine, req_start=from_ms(r1["end"]) if r1 else j.req_start)
    return ok()


def _key(p):
    bits = str(p.get("key", "")).split("__")
    if len(bits) not in (2, 3) or not bits[0].isdigit() or bits[1] not in STAGE_ORDER or (len(bits) == 3 and not bits[2].isdigit()):
        raise BadRequest("Unknown job.")
    return int(bits[0]), bits[1], int(bits[2]) if len(bits) == 3 else 1


@json_api
@mutate
def split_job(request):
    """Split a stage in two: part 1 stops at a time of day, after a quantity, or when the operator ends the MO at the
    kiosk (Stage 1); part 2 makes the rest. Part 2 starts out right after part 1 on the same line, to drag anywhere, or
    with `park` goes straight to Orders › On hold (as park_rest)."""
    p = body(request)
    mo_id, op, _ = _key(p)
    j = Job.objects.select_for_update().filter(mo_id=mo_id, op=op, part=1).select_related("mo").first()
    if not j:
        return fail("Put this stage on the board first.")
    mode = p.get("mode")
    if mode not in ("time", "operator", "qty"):
        return fail("Pick how to split: at a time, when the operator ends it, or by quantity.")
    if mode == "operator" and op != "s1":
        return fail("Only Stage 1 is ended by an operator at the kiosk. Split this stage at a time or by quantity.")
    if mode == "operator" and p.get("park"):
        return fail("A split that ends when the operator ends the MO can't be parked yet: pick a quantity or a time.")
    world = load_world()
    sch = compute(world)
    r1 = sch["res"].get(j.key)
    total = float(j.mo.qty or 0) - (float(j.mo.produced or 0) if op == "s1" else 0)
    j.split_mode, j.split_at, j.split_qty, j.split_base = mode, None, None, None
    if mode == "time":
        t = to_int(p.get("at"), "time")
        if r1 and not (r1["runStart"] < t < max(r1["end"], r1["runStart"] + 1)) and Job.objects.filter(mo_id=mo_id, op=op, part=2).count() == 0:
            return fail(f"Pick a time while part 1 runs: between {fmt_dt(r1['runStart'])} and {fmt_dt(r1['end'])}.")
        j.split_at = from_ms(t)
    elif mode == "qty":
        try:
            q = float(p.get("qty"))
        except (TypeError, ValueError):
            return fail("Type the quantity part 1 makes.")
        if not 0 < q < total:
            return fail(f"Part 1 has to make between 1 and {int(total) - 1:,} (the stage has {int(total):,} to make).")
        j.split_qty, j.split_base = q, _made(j.mo, op)
    if p.get("also") and mode == "operator":
        return fail("How many part 1 makes isn't known until the operator ends it, so the later stages can't be split with it. Pick a quantity or a time.")
    j.save()
    if p.get("park"):
        Job.objects.filter(mo_id=mo_id, op=op, part__gt=1).delete()
        return ok(also=_split_later(j, True) if p.get("also") else [])
    if not Job.objects.filter(mo_id=mo_id, op=op, part=2).exists():
        start = from_ms(r1["end"]) if r1 else j.req_start
        if mode == "time":
            start = j.split_at
        Job.objects.create(mo_id=mo_id, op=op, part=2, machine_id=j.machine_id, req_start=start)
    return ok(key=job_key(mo_id, op, 2), also=_split_later(j, False) if p.get("also") else [])


def _split_later(j, park):
    """The order's later stages on the board split where stage `j` was: their part 1 makes what j's part 1 leaves ready
    for them (for Stage 1, good filters already made count too), at each stage's own quantity on the order (2 end
    bands per filter makes twice as many). A split by time uses what is planned until then, as a quantity. The rest is
    parked, or goes after part 1 on the same line. A stage already split, not on the board, or that part 1 covers in
    full stays as it is. Returns what was split: ["End Bands 9,400 of 24,624"]."""
    world = load_world()
    sch = compute(world)
    r1, mo = sch["res"].get(j.key), world["mos"].get(j.mo_id)
    if not r1 or not mo:
        return []
    each = mo.get("stageQty") or {}
    whole = float(each.get(j.op) or mo["qty"] or 0)
    ready = float(r1["qty"] or 0) + _made(j.mo, j.op)
    out = []
    for op in STAGE_ORDER[STAGE_ORDER.index(j.op) + 1:]:
        k = Job.objects.select_for_update().filter(mo_id=j.mo_id, op=op, part=1, split_mode="").first()
        total = float(each.get(op) or mo["qty"] or 0)
        q = math.floor(ready * total / whole) if whole else 0
        if not k or not 0 < q < total:
            continue
        was = sch["res"].get(k.key)
        k.split_mode, k.split_qty, k.split_at, k.split_base = "qty", q, None, _made(j.mo, op)
        k.save(update_fields=["split_mode", "split_qty", "split_at", "split_base"])
        if not park:
            Job.objects.create(mo_id=j.mo_id, op=op, part=2, machine_id=k.machine_id, req_start=from_ms(was["end"]) if was else k.req_start)
        out.append(f"{dict(STAGES)[op]} {q:,} of {int(total):,}")
    return out


@json_api
@mutate
def merge_job(request):
    """Undo a split: part 1 makes everything again."""
    p = body(request)
    mo_id, op, _ = _key(p)
    Job.objects.filter(mo_id=mo_id, op=op, part__gt=1).delete()
    Job.objects.filter(mo_id=mo_id, op=op, part=1).update(split_mode="", split_at=None, split_qty=None, split_base=None)
    return ok()


@json_api
@mutate
def already_made(request):
    """A stage that ran before and was never put on the schedule: its count goes on the order, with no run on the board. All of it finishes
    the stage; fewer leave the rest (Stage 1: still to schedule; a later stage: on hold). No run is recorded: it isn't in any machine's
    history or a shift's count. `undo` takes one back. {moId, op, qty, machineId (later stages: the line it ran on), undo}"""
    from hmi import engine as hmi_engine

    p = body(request)
    mo = MO.objects.select_for_update().filter(pk=to_int(p.get("moId"), "order")).first()
    op, name = p.get("op"), dict(STAGES).get(p.get("op"))
    if not mo or not name:
        return fail("That order no longer exists. Reload the board.")
    me, _ = current_person(request)
    qty, undo = to_int(p.get("qty"), "quantity"), bool(p.get("undo"))
    if not 0 < qty <= 10_000_000:
        return fail("Enter how many were made, 1 or more.")
    jobs = Job.objects.select_for_update().filter(mo=mo, op=op)
    if op == "s1" and mo.status != "OPEN":
        return fail(f"MO {mo.s2k_number} is closed, so its Stage 1 is finished.")
    if undo:
        if op == "s1":
            if qty > mo.produced:
                return fail(f"Only {fmt_n(mo.produced)} are counted on this order now, so {fmt_n(qty)} can't be taken back.")
            MO.objects.filter(pk=mo.pk).update(produced=mo.produced - qty)
        else:
            j = jobs.first()
            if not j or jobs.count() > 1 or j.wip_started or j.wip_qty != qty:
                return fail("This stage has changed since it was marked, so it can't be taken back here.")
            jobs.delete()
        said = f"MO {mo.s2k_number} {name}: the {fmt_n(qty)} marked as already made were taken back"
    else:
        if not (mo.ops or {"s1": True}).get(op):
            return fail(f"This order has no {name}.")
        if jobs.exists():
            return fail(f"{name} is already on the board or on hold for this order. Reload the board.")
        if op == "s1":
            MO.objects.filter(pk=mo.pk).update(produced=mo.produced + qty)
            left = max(0, mo.qty - max(0, mo.produced + qty - mo.scrap))
            rest = f"{fmt_n(left)} are left to schedule" if left else "the stage is finished"
        else:
            m = Machine.objects.filter(pk=to_int(p.get("machineId"), "line"), stage=op).first()
            if not m:
                return fail(f"Pick the {name} line it ran on.")
            Job.objects.create(mo=mo, op=op, machine=m, req_start=now(), wip_qty=qty, wip_by=me.name if me else "")
            left = keep_made(mo, op)
            rest = f"{fmt_n(left)} are left, on hold (Orders › On hold)" if left else "the stage is finished"
        said = f"MO {mo.s2k_number} {name}: {fmt_n(qty)} marked as already made, {rest}"
    hmi_engine.audit(hmi_engine.Ctx(user=me), said)
    return ok(msg=said + ".")


@json_api
@mutate
def park_rest(request):
    """Park the rest of a split: part 2 comes off the board into Scheduler › On hold. Part 1 still stops where it was
    split; nothing of the rest is planned or queued until it is put back."""
    p = body(request)
    mo_id, op, _ = _key(p)
    if not Job.objects.filter(mo_id=mo_id, op=op, part=1).exclude(split_mode="").exists():
        return fail("Split this stage first: Park the rest is for part 2 of a split.")
    if Job.objects.filter(mo_id=mo_id, op=op, part=1, split_mode="operator").exists():
        return fail("A split that ends when the operator ends the MO can't be parked yet: pick a quantity or a time.")
    Job.objects.filter(mo_id=mo_id, op=op, part__gt=1).delete()
    return ok()


@json_api
@mutate
def unpark_rest(request):
    """Put a parked rest back on the board: part 2 starts right after part 1 on the same line, to drag anywhere."""
    p = body(request)
    mo_id, op, _ = _key(p)
    j = Job.objects.select_for_update().filter(mo_id=mo_id, op=op, part=1).exclude(split_mode="").first()
    if not j or Job.objects.filter(mo_id=mo_id, op=op, part=2).exists():
        return fail("That rest isn't on hold any more. Reload the board.")
    if off_hold(mo_id, op):
        Job.objects.filter(pk=j.pk).update(req_start=now(), follow=True)
        return ok(key=j.key)
    r1 = compute(load_world())["res"].get(j.key)
    Job.objects.create(mo_id=mo_id, op=op, part=2, machine_id=j.machine_id, req_start=from_ms(r1["end"]) if r1 else j.req_start)
    return ok(key=job_key(mo_id, op, 2))


def on_hold(world, sch):
    """Scheduler › On hold: split stages whose rest is parked, with how many the rest makes (the same split as the
    board's part 2 would make)."""
    from .engine import _stage_total
    out = []
    for j in Job.objects.filter(part=1).exclude(split_mode="").exclude(split_mode="operator").select_related("mo", "machine"):
        if Job.objects.filter(mo_id=j.mo_id, op=j.op, part=2).exists():
            continue
        mo = world["mos"].get(j.mo_id)
        r1 = sch["res"].get(j.key)
        if not mo:
            continue
        left = _stage_total(mo, j.op) - (r1["qty"] if r1 else 0) - (float(j.wip_qty or 0) if j.op != "s1" else 0)
        out.append({"key": j.key, "moId": j.mo_id, "op": j.op, "mo": mo["mo"], "part": mo["part"], "machine": j.machine.name,
                    "left": max(0, round(left)), "after": r1["end"] if r1 else None})
    return sorted(out, key=lambda x: x["mo"])


@json_api
@mutate
def del_job(request):
    """Take a stage off the board (all its parts). Taking part 2 of a split off merges it back into part 1."""
    p = body(request)
    mo_id, op, part = _key(p)
    if part > 1:
        Job.objects.filter(mo_id=mo_id, op=op, part__gt=1).delete()
        Job.objects.filter(mo_id=mo_id, op=op, part=1).update(split_mode="", split_at=None, split_qty=None, split_base=None)
        return ok()
    qs = Job.objects.filter(mo_id=mo_id, op=op)
    if op == "s1" and p.get("cascade"):
        qs = Job.objects.filter(mo_id=mo_id)
    # a machine still running it with nobody logged in lets go of it: left on, its next minute put the run back on the board
    from hmi import autolink
    from hmi.models import ShiftRun
    stages = set(qs.values_list("op", flat=True))
    for sh in ShiftRun.objects.select_for_update().filter(active=True, machine__stage__in=stages, mo__isnull=False).select_related("machine", "mo"):
        if mo_id not in (sh.mo_id, sh.mo.parent_id) or sh.co:
            continue
        if sh.person_id:
            if sh.machine.stage != "s1":
                return fail(f"{sh.user_name} is running MO {sh.mo.s2k_number} on {sh.line} now. It comes off once the order is ended at the kiosk.")
            continue
        me, _ = current_person(request)
        autolink.unscheduled(sh, now(), me.name if me else "The planner")
    notes = []
    for mo in MO.objects.filter(pk=mo_id):
        for st in sorted(stages - {"s1"}):   # a later stage's count is on its job: deleting it would plan the whole order again
            made = sum(Job.objects.filter(mo=mo, op=st).values_list("wip_qty", flat=True))
            left = keep_made(mo, st)
            if left is None:
                continue
            qs = qs.exclude(op=st)
            name = dict(STAGES)[st]
            notes.append(f"{name}: {fmt_n(made)} are made already, so the {fmt_n(left)} left are on hold (Orders › On hold)." if left
                         else f"{name}: all {fmt_n(made)} were made, so the stage is completed.")
    qs.delete()
    return ok(note=" ".join(notes))


@json_api
@require_POST
def preview(request):
    p = body(request)
    world = load_world()
    part = to_int(p.get("part") or 1, "part")
    key = f"{p.get('moId')}__{p.get('op')}" + (f"__{part}" if part > 1 else "")   # part 2 of a split is its own job
    jobs = dict(world["jobs"])
    if p.get("op") not in STAGE_ORDER:
        raise BadRequest("Unknown stage.")
    jobs[key] = {**jobs.get(key, {}), "id": key, "moId": to_int(p.get("moId"), "order"), "op": p.get("op"), "machineId": to_int(p.get("machineId"), "line"),
                 "reqStart": to_int(p.get("reqStart"), "start time"), "follow": p.get("hold") is False}
    end_note = ""
    if p.get("reqEnd"):
        at, end_note = start_for_end(world, jobs, key, to_int(p["reqEnd"], "end time"))
        if at is not None:
            jobs[key] = {**jobs[key], "reqStart": at}
    sch = compute(world, jobs)
    r = sch["res"].get(key)
    s1 = sch["res"].get(f"{p.get('moId')}__s1")
    me, _ = current_person(request)
    from plant import perms
    pull = None
    mo = world["mos"].get(to_int(p.get("moId"), "order"))
    if mo and p.get("op") == "s1":   # what to pull for it: materials from the Filter catalog, tooling from the asset database
        from hmi.pull import materials
        from hmi.runinfo import tooling
        line = next((m["name"] for m in world["cfg"]["machines"] if m["id"] == to_int(p.get("machineId"), "line")), "")
        t = tooling(mo["part"], line)
        pull = {"materials": materials(mo["part"]), "tooling": t.get("groups") or [], "toolSrc": t.get("src", "")}
    from . import conflicts as cf   # the whole board with this run where it would go: a tooling clash it would cause shows too
    return ok(res=result_json(r, _costs(me), cf.by_run(world, sch).get(key, [])) if r else None, s1End=s1["end"] if s1 else None, pull=pull,
              reqStart=jobs[key]["reqStart"], endNote=end_note)


@json_api
@require_GET
def recipe_lines(request):
    """When each machine changed recipe between two times, for the board's lines: {machine id: [[ms, recipe]]}. Asked for
    after the board is drawn, so it never waits for it."""
    from django.core.cache import cache

    from hmi.recipes import recipe_changes
    a, b = to_int(request.GET.get("from"), "start"), min(to_int(request.GET.get("to"), "end"), ms(now()))
    if not 0 < a < b or b - a > 400 * 86_400_000:
        return ok(marks={})
    key = f"recipelines:{a}:{b // 60_000}"
    marks = cache.get(key)
    if marks is None:
        marks = {m.pk: [[ms(t), rx] for t, rx in recipe_changes(m.name, from_ms(a), from_ms(b))] for m in Machine.objects.filter(active=True)}
        cache.set(key, marks, 60)
    return ok(marks=marks)


@json_api
@require_GET
def counted(request):
    """What the machines counted, for the totals at the top of the board: {machine id: {start of the day or hour, ms: filters}}. Every
    filter counted, with an MO or without. `by`: "hour" (day view) or "day". A machine that sends no counts isn't in it."""
    from datetime import datetime

    from django.core.cache import cache
    from django.db.models import Q, Sum
    from django.utils import timezone

    from hmi.models import PpmReading
    from plant.util import local
    a, b = to_int(request.GET.get("from"), "start"), min(to_int(request.GET.get("to"), "end"), ms(now()))
    by = "hour" if request.GET.get("by") == "hour" else "day"
    if not 0 < a < b or b - a > 400 * 86_400_000:
        return ok(made={})
    ids, out = dict(Machine.objects.values_list("name", "pk")), {}
    d, today = local(from_ms(a)).date(), local(now()).date()
    while d <= local(from_ms(b)).date():
        key = f"counted:{d}:{by}"
        got = cache.get(key)
        if got is None:
            t0, t1 = (timezone.make_aware(datetime.combine(x, datetime.min.time())) for x in (d, d + timedelta(days=1)))
            edges = list(range(ms(t0), ms(t1), 3_600_000)) if by == "hour" else [ms(t0)]
            ends = edges[1:] + [ms(t1)]   # (a reading is the minute before its time)
            sums = {f"n{i}": Sum("units", filter=Q(t__gt=from_ms(x), t__lte=from_ms(y))) for i, (x, y) in enumerate(zip(edges, ends))}
            got = [[r["line"], x, int(r[f"n{i}"])] for r in PpmReading.objects.filter(t__gt=t0, t__lte=t1).order_by().values("line").annotate(**sums)
                   for i, x in enumerate(edges) if r[f"n{i}"]]
            cache.set(key, got, 60 if d >= today else 3600)
        for line, x, n in got:
            if line in ids:
                out.setdefault(ids[line], {})[x] = n
        d += timedelta(days=1)
    return ok(made=out)


@json_api
@require_GET
def crop_info(request):
    """What a run could be cropped to: the times between two recipe changes on its line that it covers (unassigned.runCrop)."""
    from hmi.engine import Need

    from .unassigned import crop_job, recipe_windows
    try:
        j = crop_job(request.GET.get("key"))
    except Need as e:
        return fail(str(e))
    r = compute(load_world())["res"].get(j.key)
    if not r or r["start"] >= ms(now()):
        return fail("Only a run planned in the past can be cropped to what the machine really ran.")
    rows = recipe_windows(j.machine.name, from_ms(r["start"]), from_ms(r["end"]), now())
    from hmi.recipes import recipe_changes
    on = recipe_changes(j.machine.name, from_ms(r["start"]) - timedelta(days=3), now())
    return ok(on=on[-1][1] if on else "", mo=j.mo.s2k_number, part=j.mo.part, line=j.machine.name, left=round(r["qty"]), start=r["start"],
              rows=[{**w, "start": ms(w["start"]), "end": ms(w["end"])} for w in rows])


@json_api
@require_GET
def ran_info(request):
    """What one strip of the board's history is: the run (or the one going on now), its shift, stops and QC checks, and the
    whole order with every run of it. `key`: as in the state's hist (scheduler/engine.py history)."""
    from django.db.models import Sum

    from hmi import scrapby
    from hmi.models import Downtime, MoRun, PpmReading, QCCheck, ShiftRun
    from plant import perms
    kind, _, pk = str(request.GET.get("key") or "").partition(":")
    x = {"run": MoRun, "log": ShiftRun}[kind].objects.filter(pk=int(pk)).first() if kind in ("run", "log") and pk.isdigit() else None
    if not x or (kind == "log" and (not x.active or not x.mo_id)):
        return fail("That run has changed. The board shows it as it is now.")
    live = kind == "log"
    sh = x if live else x.shift
    number, a, b = (x.mo.number, x.mo_start or x.start, now()) if live else (x.mo, x.start_time, x.end_time)
    mo = MO.objects.filter(number=number).first()
    made = int((x.mo_count if live else x.qty) or 0)
    scrap = int(QCCheck.objects.filter(shift=x, mo=number, t__gte=a).aggregate(s=Sum("scrap"))["s"] or 0) if live else int(x.scrap or 0)
    checks = list(QCCheck.objects.filter(line=x.line, mo=number, t__gte=a, t__lte=b).values_list("passed", flat=True))
    downs = [(max(d.start_time, a), min(d.end_time, b), d.reason) for d in Downtime.objects.filter(line=x.line, start_time__lt=b, end_time__gt=a)]
    by = {}
    for s, e, why in downs:
        by[why or "Not entered"] = by.get(why or "Not entered", 0) + (e - s).total_seconds() / 60
    recipes = list(PpmReading.objects.filter(line=x.line, t__gt=a, t__lte=b).exclude(recipe="").order_by("recipe").values_list("recipe", flat=True).distinct())
    runs = [{"key": f"run:{r.pk}", "line": r.line, "start": ms(r.start_time), "end": ms(r.end_time), "made": r.qty, "scrap": r.scrap}
            for r in MoRun.objects.filter(mo=number).order_by("-start_time")[:30]]
    me, _ = current_person(request)
    edit = perms.can(me, "history.edit")
    return ok(key=request.GET["key"], line=x.line, live=live, mo=mo.s2k_number if mo else number, **part_names(mo.part if live else x.item), part=(mo.part if live else x.item) or "", start=ms(a), end=ms(b), made=made,
              scrap=scrap, good=max(0, made - scrap), scrapBy=[] if live else sorted(scrapby.of_run(x).items(), key=lambda v: -v[1]),
              rolls=None if live else x.rolls, operator=(sh.user_name if sh else "") or "", shift=(sh.shift_name if sh else "") or "",
              recipes=recipes, qc={"n": len(checks), "failed": sum(1 for p in checks if not p)},
              downs=[{"why": k, "min": round(v)} for k, v in sorted(by.items(), key=lambda v: -v[1])], runs=runs,
              order={"id": mo.pk, "qty": mo.qty, "made": mo.produced, "scrap": mo.scrap, "due": ms_day(mo.due), "open": mo.status == "OPEN",
                     "left": max(0, mo.qty - max(0, mo.produced - mo.scrap)) if mo.status == "OPEN" else 0} if mo else None,
              log=f"/supervisor/log/{sh.pk}/" if sh else "", edit=f"/supervisor/edit/morun/{x.pk}/" if edit and not live else "")


@json_api
@require_GET
def ran_without(request):
    """Scheduler › Ran without an MO: what the machines made with no MO on them, and runs entered by filter number or under
    an MO number S2K doesn't have, still waiting for the real one."""
    from supervisor.views import floor_runs

    from .unassigned import listing
    days = max(1, min(60, to_int(request.GET.get("days") or 7, "days")))
    floor = [{"id": r["m"].pk, "number": r["m"].number, "part": r["m"].part, "line": r["line"], "live": r["live"], "made": r["made"],
              "start": ms(r["start"]) if r["start"] else None, "end": ms(r["end"]) if r["end"] else None} for r in floor_runs()]
    return ok(days=days, floor=floor, **listing(days, now()))


@require_POST
@json_api
def ran_assign(request):
    """Give one of those to its MO: a stretch with no MO (ranAssign), or a run entered under another number (floorAssign). With
    a run's `key`: crop it to the time between two recipe changes (runCrop)."""
    from . import unassigned  # noqa: F401 - registers ranAssign
    me, note, engine = _close_ctx(request)
    if not me:
        return JsonResponse({"ok": False, "login": True, "error": note or "Log in as someone who can change the schedule."}, status=403)
    p = body(request)
    if p.get("id") and p.get("clear"):
        r = engine.execute("floorClear", {"id": p["id"]}, engine.Ctx(user=me))
        touch(request)
        return JsonResponse(r, status=200 if r.get("ok") else 400)
    if p.get("id") and p.get("rxOk"):   # (floorAssign asks why when the filter isn't the MO's: said yes to on the board)
        p["why"] = p.get("why") or "Confirmed in the Scheduler"
    r = engine.execute("runCrop" if p.get("key") else "ranFix" if p.get("from") else "floorAssign" if p.get("id") else "ranAssign",
                       {k: p.get(k) for k in ("id", "line", "start", "mo", "why", "rxOk", "key", "rest", "from")}, engine.Ctx(user=me))
    touch(request)
    return JsonResponse(r, status=200 if r.get("ok") or r.get("confirm") else 400)


@json_api
@require_GET
def change_log(request):
    """Scheduler › Changes: who moved what, from where to where, newest first."""
    try:
        limit = int(request.GET.get("limit") or 200)
    except ValueError:
        limit = 200
    return ok(changes=changes.recent(limit, str(request.GET.get("mo") or "").strip()[:40]))


@json_api
@require_GET
def sizes(request):
    """How long one run takes on each line of its stage, {line id: {"co", "run"}} in working minutes, for the block
    drawn while it is dragged: one answer for every line, asked for as the pointer reaches the card. `splitQty`: only
    that many (Split first)."""
    p = request.GET
    mo_id, op, part = to_int(p.get("moId"), "order"), p.get("op"), to_int(p.get("part") or 1, "part")
    if op not in STAGE_ORDER:
        raise BadRequest("Unknown stage.")
    world, key, out = load_world(), job_key(mo_id, op, part), {}
    mine = {**world["jobs"].get(key, {}), "id": key, "moId": mo_id, "op": op, "part": part}
    if p.get("splitQty"):
        mine["split"] = {"mode": "qty", "qty": to_int(p.get("splitQty"), "quantity"), "at": None, "base": None}
    for m in world["cfg"]["machines"]:
        if m["stage"] == op:
            r = compute(world, {**world["jobs"], key: {**mine, "machineId": m["id"], "reqStart": world["now"]}})["res"].get(key)
            if r and not r.get("unplanned"):
                out[m["id"]] = {"co": r["coMin"], "run": r["runMin"]}
    return ok(sizes=out)


@json_api
@require_POST
def suggest(request):
    """Scheduler › Suggest order for one Stage 1 line: nothing is changed (scheduler/sequence.py)."""
    from .sequence import suggest as run
    p = body(request)
    return ok(s=run(load_world(), to_int(p.get("machineId"), "line")))


@json_api
@mutate
def suggest_apply(request):
    """Put the suggested order on the board: worked out again now, so it is only applied as it was shown."""
    from .sequence import suggest as run
    p = body(request)
    mid = to_int(p.get("machineId"), "line")
    s = run(load_world(), mid)
    if not s.get("ok"):
        return fail(s.get("why") or "There is nothing to apply.")
    if list(p.get("keys") or []) != s["keys"]:
        return fail("The board changed since the suggestion was made. Press Suggest order again.")
    for i, key in enumerate(s["keys"]):
        mo_id, op, part = _key({"key": key})
        Job.objects.filter(mo_id=mo_id, op=op, part=part, machine_id=mid).update(req_start=from_ms(s["base"] + i), follow=None)
    return ok(msg=f"Run order changed: {s['saved']} min less changeover.")


def _mo_fields(mo, p):
    try:
        if "qty" in p:
            q = float(p["qty"] or 0)
            if not math.isfinite(q) or q < 1:
                raise BadRequest("Quantity must be 1 or more.")
            mo.qty = int(q)
        if "due" in p:
            mo.due = date.fromisoformat(str(p["due"])[:10]) if p.get("due") else None
        if "rollsPlan" in p:   # media rolls planned for the order; operators log the rolls they use against it
            rp = float(p["rollsPlan"]) if p.get("rollsPlan") not in (None, "") else None
            if rp is not None and (not math.isfinite(rp) or rp < 0 or rp > 100000 or not rp.is_integer()):
                raise BadRequest("Rolls planned must be a whole number (or blank).")
            mo.rolls_plan = int(rp) if rp is not None else None
        if "pleats" in p:
            pl = float(p["pleats"]) if p.get("pleats") not in (None, "") else None
            if pl is not None and (not math.isfinite(pl) or pl <= 0):
                raise BadRequest("Pleats must be above 0.")
            mo.pleats = pl
    except ValueError:
        raise BadRequest("Check the quantity, due date, pleats and rolls planned.")
    if "ops" in p and isinstance(p["ops"], dict):
        mo.ops = {k: bool(p["ops"].get(k)) for k in STAGE_ORDER}
        # an S2K order has the stages it has MOs for (plant/mofamily.py); any other order always starts at Stage 1
        mo.ops["s1"] = "s1" in (mo.stage_qty or {}) if mo.stage_qty else True
    if "itemUid" in p:
        mo.item_uid = p["itemUid"] or None


@json_api
@mutate
def put_mo(request):
    p = body(request)
    if p.get("id"):
        mo = MO.objects.filter(pk=to_int(p["id"], "order")).first()
        if not mo:
            return fail("That order no longer exists.")
        if "filterPid" in p:   # which of the filters sharing the number this order is for (plant.mofamily.pick_filter)
            from hmi import engine as hmi_engine
            from plant.mofamily import pick_filter
            try:
                x = pick_filter(mo, str(p["filterPid"] or ""))
            except ValueError as e:
                return fail(str(e))
            me, _ = current_person(request)
            hmi_engine.audit(hmi_engine.Ctx(user=me), f"MO {mo.number}: {mo.asked} is " + (f"{x.part} (picked in the Scheduler)" if x else "as ordered again (no filter picked)"))
            return ok(id=mo.id, part=mo.part)
        before = dict(mo.ops or {})
        if "itemUid" in p:
            item = Catalog().by_uid.get(p["itemUid"])
            d = imports.default_ops(item)
            mo.ops = {**(mo.ops or {}), "eb": d["eb"], "ac": d["ac"]}
        _mo_fields(mo, p)
        mo.save()
        for o in STAGE_ORDER:
            if before.get(o) and not mo.ops.get(o):
                Job.objects.filter(mo=mo, op=o).delete()
        return ok(id=mo.id)
    number, part = str(p.get("mo") or "").strip(), str(p.get("part") or "").strip()
    if not number or not part or not p.get("qty"):
        return fail("Enter an MO number, part and quantity.")
    if len(number) > 40 or len(part) > 40:
        return fail("MO numbers and part numbers can be up to 40 characters.")
    if MO.objects.filter(number=number).exists():
        return fail(f"MO {number} is already on the list.")
    item = (Catalog().matches(part) or [None])[0]
    mo = MO(number=number, part=part, ops=imports.default_ops(item), source="manual")
    _mo_fields(mo, {k: v for k, v in p.items() if k != "ops"})
    mo.save()
    from plant.mofamily import pick_by_name
    pick_by_name(mo)
    return ok(id=mo.id, matched=bool(item))


def _close_ctx(request):
    from hmi import engine
    me, note = current_person(request)
    return me, note, engine


@json_api
def close_info(request):
    """What closing an order will do: the machine it's running on now and that run's count, or a changeover headed to it."""
    from hmi.engine import run_scrap
    from hmi.models import ShiftRun
    mo = MO.objects.filter(pk=to_int(request.GET.get("id"), "order")).first()
    if not mo:
        return fail("That order no longer exists.")
    top = mo.parent or mo
    ids = {top.pk, *MO.objects.filter(parent=top).values_list("pk", flat=True)}
    run, heading = None, []
    for sh in ShiftRun.objects.filter(active=True).select_related("mo"):
        if sh.mo_id in ids:
            run = {"line": sh.line, "count": sh.mo_count, "scrap": run_scrap(sh, sh.mo), "attended": bool(sh.user_name)}
        elif (sh.co or {}).get("newMo") in ids:
            heading.append(sh.line)
    me, _ = current_person(request)
    from plant import perms
    return ok(mo=top.floor_number, part=top.part, status=top.status, run=run, heading=heading,
              jobs=Job.objects.filter(mo_id__in=ids).count(), can=perms.can(me, "orders.close"),
              me=me.name if me else None)


@require_POST
@json_api
def pending_mo(request):
    """Pending MOs: create one ("add"), merge one into its S2K MO ("merge") or say an S2K MO isn't it ("skip")."""
    me, note, engine = _close_ctx(request)
    if not me:
        return JsonResponse({"ok": False, "login": True, "error": note or "Log in as someone who can change the schedule."}, status=403)
    p = body(request)
    name = {"add": "moPendingAdd", "merge": "moPendingMerge", "skip": "moPendingSkip"}.get(p.get("do"))
    if not name:
        return fail("Unknown action.")
    r = engine.execute(name, {k: p.get(k) for k in ("id", "mo", "part", "qty", "due", "rollsPlan")}, engine.Ctx(user=me))
    touch(request)
    return JsonResponse(r, status=200 if r.get("ok") else 400)


@require_POST
@json_api
def close_mo(request):
    """Close (cancel) an order: Close and reopen orders permission, whatever the Scheduler's own lock setting."""
    me, note, engine = _close_ctx(request)
    if not me:
        return JsonResponse({"ok": False, "login": True, "error": note or "Log in as someone allowed to close orders."}, status=403)
    p = body(request)
    r = engine.execute("moClose" if not p.get("reopen") else "moReopen",
                       {k: p.get(k) for k in ("id", "why", "qty", "scrap", "rolls", "line")}, engine.Ctx(user=me))
    touch(request)
    return JsonResponse(r, status=200 if r.get("ok") else 400)


@json_api
@mutate
def del_mo(request):
    from hmi.models import ShiftRun
    mo = MO.objects.filter(pk=to_int(body(request).get("id"), "order")).first()
    if not mo:
        return ok()
    if ShiftRun.objects.filter(active=True, mo=mo).exists():
        return fail(f"MO {mo.number} is running on a machine. It can't be deleted until that run is changed over.")
    if mo.produced or mo.scrap:
        return fail(f"MO {mo.number} already has parts made against it. Close it from the Operator Kiosk instead, so its records stay.")
    mo.delete()
    return ok()


@json_api
@mutate
def save_config(request):
    """Lines & Shifts saves the Scheduler's planning settings for each line: its stage, speed basis, rate per hour
    (later stages), planning scrap % and downtime %, which shifts it runs and through which lunches, and the
    changeover options. Each line's name, rated speed and changeover minutes are edited in Maintenance › Machines, where
    lines are also added and removed, and the shifts on the Plant Calendar (/schedule/): this save leaves them as they are.
    Everything is checked before anything is written; any problem rejects the whole save and nothing changes."""
    from hmi.models import ShiftRun
    p = body(request)
    machines_in = p.get("machines")
    if not isinstance(machines_in, list):
        raise BadRequest("The lines didn't come through. Reload the page and try again.")
    if not machines_in:
        raise BadRequest("Keep at least one line.")
    if p.get("cfgSig") != config_sig(load_world(jobs_override={})["cfg"]):
        return JsonResponse({"ok": False, "stale": True, "error": "Lines or shifts were changed on another screen. The page has reloaded "
                             "with the latest version; make your change again."}, status=409)

    def num(v, what, lo=0, hi=1e7):
        try:
            f = float(v or 0)
        except (TypeError, ValueError):
            raise BadRequest(f"{what} must be a number.")
        if not math.isfinite(f) or f < lo or f > hi:
            raise BadRequest(f"{what} must be between {lo:g} and {hi:g}.")
        return f

    st = PlantSettings.load()
    bases = p.get("inkjetBases") if isinstance(p.get("inkjetBases"), list) else st.planner.get("inkjetBases", ["AQ"])
    bases = [b for b in dict.fromkeys(re.sub(r"[^A-Z]", "", str(x).upper())[:6] for x in bases[:20]) if b]
    from . import tooling
    try:   # how many of each screw / helix set there are (blank: not limited); a save from a screen without them keeps them
        tool_sets = tooling.clean_counts(p["toolSets"]) if "toolSets" in p else (st.planner.get("toolSets") or {})
    except ValueError as e:
        raise BadRequest(str(e))
    planner = {"toolSets": tool_sets, "coSamePart": bool(p.get("coSamePart")), "coFirst": p.get("coFirst") is not False,
               "useLabor": p.get("useLabor") is not False, "inkjetBases": bases, "coHistory": bool(p.get("coHistory", st.planner.get("coHistory"))),
               "runHistory": p.get("runHistory", st.planner.get("runHistory", True)) is not False,
               "inkjetMin": num(p.get("inkjetMin", st.planner.get("inkjetMin", 0)), "Inkjet changeover minutes", 0, 240)}
    shift_ids = set(Shift.objects.values_list("id", flat=True))
    rows = []
    for m in machines_in:   # check every line first: nothing is written if one is wrong
        if not isinstance(m, dict):
            raise BadRequest("A line didn't come through. Reload the page and try again.")
        obj = Machine.objects.filter(pk=m.get("id")).first() if isinstance(m.get("id"), int) else None
        if not obj:
            raise BadRequest("Lines are added and removed in Maintenance › Machines. Reload the page.")
        stage = m.get("stage") if m.get("stage") in STAGE_ORDER else obj.stage
        if obj.stage != stage and obj.pk in _shift_on():
            raise BadRequest(f"Someone is logged in on {obj.name} or an MO is running there, so its stage can't change. "
                             "End the shift (and the MO) on the Operator Kiosk first.")
        modes = [x for x, _ in SPEED_MODES[stage]]
        runs = [x for x in m.get("shifts") or [] if x in shift_ids]
        # a pleater moved to a later stage keeps its Operator Kiosk (its screen, shifts and machine data): it becomes a
        # machine with operators there, not a station. Maintenance › Machines can still make it a station afterwards.
        kiosk = {"operated": True} if obj.stage == "s1" and stage != "s1" else {}
        rows.append((obj, {**kiosk, "stage": stage, "speed_mode": m.get("mode") if m.get("mode") in modes else modes[0],
                           "rate": num(m.get("rate"), f"{obj.name} speed (/hr)", 0, 100000),
                           "scrap_pct": num(m.get("scrap"), f"{obj.name} scrap %", 0, 90),
                           "downtime_pct": num(m.get("downtime"), f"{obj.name} downtime %", 0, 90),
                           "lunch_shifts": sorted({x for x in m.get("lunchShifts") or [] if x in shift_ids} & set(runs))}, runs))
    st.planner = planner
    st.save(update_fields=["planner"])
    for i, (obj, fields, runs) in enumerate(rows):
        for k, v in fields.items():
            setattr(obj, k, v)
        obj.sort = i
        obj.save(update_fields=[*fields, "sort"])
        obj.shifts.set(runs)
    return ok(cfgSig=config_sig(load_world()["cfg"]))   # an edit typed while this one was saving goes on from here


# ------------------------------------------------------------------ imports
@json_api
@require_POST
def import_parse(request):
    try:
        rows = imports.read_rows(request.FILES.get("file"), request.POST.get("text"))
    except Exception as e:
        return fail(str(e))
    if not rows:
        return fail("No rows found.")
    imp = imports.detect(rows)
    return ok(**imp, labels=[[k, l] for k, l, _ in imports.FIELDS])


@json_api
@require_POST
def import_preview(request):
    p = body(request)
    lst = imports.orders(p)
    return ok(orders=lst[:6], count=len(lst), unmatched=sum(1 for o in lst if not o["matched"]))


@json_api
@mutate
def import_commit(request):
    """The same as an S2K pull (plant/mofamily.py): new MOs merged into their orders by stage, a newer revision of an
    MO on file updates what's still to make and the due date, keeping its schedule."""
    from plant import mofamily
    lst = imports.orders(body(request))
    rows = [{"mo": o["mo"], "item": o["part"], "qty": o["qty"], "due": o["due"], "pleats": o["pleats"], "ops": o["ops"]} for o in lst]
    added, updated, skipped = mofamily.upsert(rows, "import")
    return ok(added=added, updated=updated, skipped=skipped)


@json_api
@require_GET
def catalog(request):
    cat = Catalog()
    q = request.GET.get("q", "").strip().upper()
    lst = [i for i in cat.items if not q or q in i["aq"].upper() or q in i["cust"].upper() or q in i["cat"].upper()]
    s1 = [m for m in load_world()["cfg"]["machines"] if m["stage"] == "s1"]
    rows = [{**i, "rates": [round(rate_for(m, i, {"part": i["cust"] or i["aq"]})[0]) for m in s1]} for i in lst[:250]]   # its own speed goal too
    src = {"source": "the 3D filter catalog (Quality › Filter catalog)", "library": True} if cat.library else PlantSettings.load().catalog_source
    return ok(items=rows, total=len(lst), lines=[m["name"] for m in s1], source=src, count=len(cat.items))


@json_api
@mutate
def catalog_import(request):
    f = request.FILES.get("file")
    if not f:
        return fail("Choose the cost sheet workbook.")
    items = imports.parse_cost_workbook(f)
    if not items:
        return fail("No cost sheet tabs found. Each tab needs 'Pleats' and 'Pleats per Minute' headers in row 2.")
    CostItem.objects.all().delete()
    CostItem.objects.bulk_create(items)
    st = PlantSettings.load()
    st.catalog_source = {"source": f.name, "importedAt": ms(now()), "builtin": False}
    st.save(update_fields=["catalog_source"])
    return ok(count=len(items))


@json_api
@mutate
def catalog_reset(request):
    items, src = imports.builtin_catalog()
    CostItem.objects.all().delete()
    CostItem.objects.bulk_create(items)
    st = PlantSettings.load()
    st.catalog_source = {"source": src, "builtin": True}
    st.save(update_fields=["catalog_source"])
    return ok(count=len(items))
