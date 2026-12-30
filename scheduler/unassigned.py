"""What the machines made with no MO on them, and giving it to one (Scheduler › Ran without an MO).

The machine's minute readings say what was made and on which recipe; the MO runs and shift logs say which MO it was.
A stretch here is consecutive making on one recipe that no MO has:
- not inside an MO run (hmi MoRun, whoever recorded it: the kiosk, the History builder or this page);
- not on a log that has an MO (its count is that MO's already), up to where the machine changed recipe;
- not held for the kiosk: after a recipe change the filters wait for the next MO picked there (engine.recipe_cut), and
  during a changeover they go to the MO it ends on. Those are left out until that is settled.
Counts are the machine's gross filters. Stretches under SMALL filters (the minute either side of a changeover) are
counted together, not listed.

Giving a stretch to an MO adds an MO run for each shift log in it, so the board's history, Reports and Supervisor show
it, and adds the filters to what the MO has made. One exception: a run from before the day S2K's MO came in is kept as
history only, because the quantity S2K sent was what was still open after it. Each is kept in HistoryEdit."""
from datetime import timedelta

from django.db.models import F, Sum
from django.db.models.functions import Greatest

from hmi import engine, stagework
from hmi.commands.changeover import mo_attach
from hmi.engine import audit, cmd, need, refresh_schedule
from hmi.models import AutoQC, Downtime, MoRun, PpmReading, QCCheck, QualityIssue, RollTag, ShiftRun
from plant.models import MO, Machine, part_key
from plant.util import from_ms, local, ms

SMALL = 10
BACK = timedelta(days=2)


def _taken(line, a, b):
    """[(from, to)] on this line that some MO has, or that waits for the kiosk to say (see above)."""
    out = list(MoRun.objects.filter(line=line, end_time__gt=a, start_time__lt=b).values_list("start_time", "end_time"))
    for sh in ShiftRun.objects.filter(line=line, start__lt=b, mo__isnull=False).exclude(end__lte=a).select_related("mo"):
        out.append((sh.mo_start or sh.start, engine.recipe_cut(sh)[0] or sh.end or b))
    sh = ShiftRun.objects.filter(line=line, active=True).select_related("mo").first()
    if sh:
        cut = engine.recipe_cut(sh)[0]
        if cut:
            out.append((cut, b))
        elif sh.co:
            last = MoRun.objects.filter(shift=sh).order_by("-end_time").values_list("end_time", flat=True).first()
            out.append((last or sh.start, b))
    return sorted(out)


def stretches(line, a, b):
    """(stretches, small ones left out, their filters) on one line between a and b. A stretch: {"line", "recipe",
    "start", "end", "made", "logs": [{"shift", "start", "end", "made"}], "live": it is what the machine makes now}."""
    taken = _taken(line, a, b)
    out, cur, prev, i, before = [], None, None, 0, ""
    reach = a   # the end of the last taken time passed so far
    for t, units, recipe, sid in (PpmReading.objects.filter(line=line, t__gt=a, t__lte=b, units__gt=0).order_by("t")
                                  .values_list("t", "units", "recipe", "shift_id")):
        recipe = (recipe or "").strip() or before   # a minute that didn't report one carries on the one before
        before = recipe
        while i < len(taken) and taken[i][0] < t:
            reach = max(reach, taken[i][1])
            i += 1
        if reach >= t:   # an MO has this minute
            cur = None
            continue
        if not cur or cur["recipe"] != recipe or reach > prev:
            cur = {"line": line, "recipe": recipe, "made": 0, "logs": [], "live": False}
            out.append(cur)
        if not cur["logs"] or cur["logs"][-1]["shift"] != sid:
            cur["logs"].append({"shift": sid, "start": max(t - timedelta(minutes=1), reach), "end": t, "made": 0})
        cur["logs"][-1]["end"] = t
        cur["logs"][-1]["made"] += units
        cur["made"] += units
        prev = t
    live = ShiftRun.objects.filter(line=line, active=True, mo__isnull=True, co__isnull=True).values_list("pk", flat=True).first()
    if live and out and cur is out[-1] and cur["logs"][-1]["shift"] == live:
        cur["live"] = True
    small = [s for s in out if s["made"] < SMALL and not s["live"]]
    out = [s for s in out if s["made"] >= SMALL or s["live"]]
    for s in out:
        s["start"], s["end"] = s["logs"][0]["start"], s["logs"][-1]["end"]
    return out, len(small), sum(s["made"] for s in small)


def on_log(sh, t):
    """What the machine made on this log with no MO: ([{"recipe", "start", "end", "made", "all", "from"}] as listed, "all" being the whole stretch when it
    goes on into another log and "from" when that began (ms, for ranAssign); and how many filters are in ones too small to list)."""
    end = sh.end or t
    out = []
    got = stretches(sh.line, sh.start - BACK, min(t, end + BACK))[0]
    for s in got:
        for x in s["logs"]:
            if x["shift"] == sh.pk:
                out.append({"recipe": s["recipe"], "start": x["start"], "end": x["end"], "made": x["made"], "all": s["made"], "from": ms(s["start"]), "live": s["live"]})
    small = stretches(sh.line, sh.start, end)[2]
    return out, small


def waiting(line, t):
    """What the machine made that the kiosk hasn't said the MO of yet (engine.recipe_cut, or a changeover under way): {"line", "recipe", "start",
    "end", "made"} or None. It's given at the kiosk, never here, so it can't be counted twice."""
    sh = ShiftRun.objects.filter(line=line, active=True).select_related("mo").first()
    if not sh:
        return None
    cut, held = engine.recipe_cut(sh)
    if not cut or not held:
        return None
    rx = PpmReading.objects.filter(line=line, t__gt=cut).exclude(recipe="").order_by("-t").values_list("recipe", flat=True).first()
    return {"line": line, "recipe": rx or "", "start": cut, "end": t, "made": held}


def mismatched(line, a, b):
    """What was counted to an MO while the machine was on another filter's recipe: [{"line", "recipe", "start", "end", "made", "from": "run:<id>" or
    "log:<id>", "mo", "part", "live"}]. Another filter's by recipes.names_another, never by a recipe nobody knows; a recipe learned from the MO's
    own last run doesn't count for it (that run may be the mistake). A log with an MO and no run on file (nobody logged in) counts too."""
    from hmi.recipes import names_another
    spans = [(r.start_time, r.end_time, r.mo, r.item, f"run:{r.pk}") for r in MoRun.objects.filter(line=line, end_time__gt=a, start_time__lt=b).exclude(mo="")]
    ran = [x[:2] for x in spans]
    for sh in ShiftRun.objects.filter(line=line, start__lt=b, mo__isnull=False).exclude(end__lte=a).select_related("mo"):
        s, e = sh.mo_start or sh.start, engine.recipe_cut(sh)[0] or sh.end or b
        if sh.active or not any(x < e and y > s for x, y in ran):
            spans.append((s, e, sh.mo.number, sh.mo.part, ("live:" if sh.active else "log:") + str(sh.pk)))
    out, known = [], {}
    for s, e, no, part, src in spans:
        cur, rx = None, ""
        for t, units, r in (PpmReading.objects.filter(line=line, t__gt=s, t__lte=e, units__gt=0).order_by("t").values_list("t", "units", "recipe")):
            rx = (r or "").strip() or rx
            if (part, rx) not in known:
                known[(part, rx)] = bool(rx) and names_another(part, line, rx, learned=False)
            if not known[(part, rx)]:
                cur = None
                continue
            if not cur or cur["recipe"] != rx:
                cur = {"line": line, "recipe": rx, "start": max(s, t - timedelta(minutes=1)), "made": 0, "from": src, "mo": no, "part": part,
                       "live": src.startswith("live:")}
                out.append(cur)
            cur["made"] += units
            cur["end"] = t
    return [x for x in out if x["made"] >= SMALL and x["end"] > a]


def fits(recipe, line, orders):
    """(the filter a recipe is for, the open orders for it). By the filter catalog: the recipe's own filter, or for a base
    number several filters share, any of them."""
    from hmi.recipes import part_for_recipe
    from plant import specs as on_file
    if not recipe:
        return "", []
    part, how = part_for_recipe(recipe, line)
    xs = on_file.shared(recipe) if how == "shared" else [x for x in (on_file.find(part),) if x]
    keys = {part_key(part), part_key(recipe)} | {k for x in xs for k in (*on_file.numbers(x), on_file.base(x))}
    keys.discard("")
    return part, [m for m in orders if part_key(m.part) in keys or part_key(m.asked) in keys]


def listing(days, t):
    """The page: every stretch with no MO in the last `days` days, newest first, with the orders that fit its recipe."""
    from plant.oldrecords import since
    a = since(t - timedelta(days=days))
    rows, small, small_made, wrong, held = [], 0, 0, [], []
    orders = list(MO.objects.filter(status="OPEN", parent__isnull=True).exclude(source="floor").order_by("due", "number"))
    seen = {}
    for m in Machine.objects.filter(name__in=PpmReading.objects.filter(t__gt=a).order_by().values_list("line", flat=True).distinct()):
        got, n, made = stretches(m.name, a - BACK, t)   # a run under way when the time asked for begins is shown whole
        got = [s for s in got if s["end"] > a]
        small, small_made = small + n, small_made + made
        bad, wait = mismatched(m.name, a, t), waiting(m.name, t)
        for s in [*got, *bad, *([wait] if wait else [])]:
            k = (s["recipe"], m.name)
            if k not in seen:
                seen[k] = fits(s["recipe"], m.name, orders)
        for s in bad:
            part, mos = seen[(s["recipe"], m.name)]
            old = MO.objects.filter(number=s["mo"]).first()
            wrong.append({**{k: s[k] for k in ("line", "recipe", "made", "from", "live")}, "part": part, "start": ms(s["start"]), "end": ms(s["end"]),
                          "mo": old.s2k_number if old else s["mo"], "moPart": s["part"], "mos": _short(mos)})
        if wait:
            held.append({**wait, "part": seen[(wait["recipe"], m.name)][0], "start": ms(wait["start"]), "end": ms(wait["end"])})
        for s in got:
            part, mos = seen[(s["recipe"], m.name)]
            rows.append({"line": m.name, "recipe": s["recipe"], "part": part, "start": ms(s["start"]), "end": ms(s["end"]), "made": s["made"],
                         "live": s["live"], "mos": _short(mos)})
    rows.sort(key=lambda r: -r["start"])
    wrong.sort(key=lambda r: -r["start"])
    return {"rows": rows, "small": small, "smallMade": small_made, "wrong": wrong, "held": held}


def _short(mos):
    return [{"number": x.s2k_number, "part": x.part, "due": x.due.isoformat() if x.due else None} for x in mos[:12]]


def _mo_typed(p):
    typed = str(p.get("mo") or "").strip()
    need(typed, "Type the MO number.")
    m = engine.open_mo(typed) or stagework.order_of(MO.objects.filter(number=typed).first())
    need(m, f"MO {typed} isn't on file. Check the number (import it or pull it from S2K first).")
    need(m.source != "floor", f"{m.number} is a run by filter number, not an MO from S2K. Type the real MO.")
    return m


@cmd("ranFix", "schedule.edit")
def ran_fix(p, ctx):
    """Move what was counted to an MO while the machine was on another filter's recipe (mismatched) to the MO it was for. The old MO's run keeps
    the rest of its time and count; its QC checks, scrap, stops and roll tags from that time go along. p: line, start (ms), from, mo."""
    from supervisor.edit import snap
    from supervisor.models import HistoryEdit
    machine = Machine.objects.filter(name=str(p.get("line") or "")).first()
    need(machine and p.get("start"), "Pick a run from the list.")
    start = from_ms(p["start"])
    ShiftRun.objects.select_for_update().filter(machine=machine, active=True).first()
    got = next((x for x in mismatched(machine.name, start - timedelta(minutes=1), ctx.now) if x["from"] == p.get("from") and abs(x["start"] - start) <= timedelta(minutes=1)), None)
    need(got, "That run has changed. Reload the list.")
    need(not got["live"], f"{machine.name} is running MO {got['mo']} now. Change it at the kiosk (Wrong MO? Change it): it asks since when.")
    m = _mo_typed(p)
    need(m.number != got["mo"], "That's the MO it's on now.")
    _right_filter(p, m, machine, got["recipe"])
    m = MO.objects.select_for_update().get(pk=m.pk)
    old = MO.objects.select_for_update().filter(number=got["mo"]).first()
    kind, pk = got["from"].split(":")
    s, e, n, why = got["start"], got["end"], got["made"], f"The machine was on recipe {got['recipe']}"
    run, counted = None, True
    if kind == "run":
        run = MoRun.objects.select_for_update().get(pk=pk)
        counted = not snap("morun", run)["paper"]
        n = min(n, run.qty)
        # all of it, when what's left on either side is only the odd minute
        whole = run.qty - n < SMALL
        n = run.qty if whole else n
        shift = run.shift_id
    else:
        shift = int(pk)
    at = dict(line=machine.name, mo=got["mo"])
    checks = QCCheck.objects.filter(**at, t__gte=s, t__lte=e)
    x = checks.aggregate(s=Sum("scrap"), d=Sum("scrapped"))
    scrap = int(x["s"] or 0) + int(x["d"] or 0)
    if run:
        scrap = run.scrap if whole else min(scrap, run.scrap)
    checks.update(mo=m.number, item=m.part)
    for model in (AutoQC, QualityIssue, RollTag):
        model.objects.filter(**at, t__gte=s, t__lte=e).update(mo=m.number)
    Downtime.objects.filter(**at, start_time__gte=s, start_time__lt=e).update(mo=m.number)
    if old and counted:
        stagework.add_made(machine, old.pk, -n)
        MO.objects.filter(pk=old.pk).update(scrap=Greatest(F("scrap") - scrap, 0))

    def log_(x, field, was, new):
        HistoryEdit.objects.create(t=ctx.now, by=ctx.by, kind="morun", obj_id=x.pk, line=machine.name, field=field, old=was, new=new, why=why)
    if run and whole:
        log_(run, "Moved to the MO its recipe is for", f"MO {run.mo} {run.item}", f"MO {m.number} {m.part}")
        run.mo, run.item = m.number, m.part
        run.save(update_fields=["mo", "item"])
        new = run
    else:
        if run:   # the old MO's run is cut round it: what's before stays, what's after is its own run
            end, after = run.end_time, int(PpmReading.objects.filter(line=machine.name, t__gt=e, t__lte=run.end_time).aggregate(u=Sum("units"))["u"] or 0)
            left = run.qty - n
            before = int(PpmReading.objects.filter(line=machine.name, t__gt=run.start_time, t__lte=s).aggregate(u=Sum("units"))["u"] or 0)
            after = min(left, after if before else left) if after else 0
            log_(run, "Qty", str(run.qty), f"{left} (the rest ran on another filter's recipe)")
            if left - after > 0 or not after:
                run.qty, run.end_time = left - after, s
                if after:
                    MoRun.objects.create(shift_id=shift, line=machine.name, mo=run.mo, item=run.item, qty=after, start_time=e, end_time=end)
            else:
                run.qty, run.start_time = after, e
            run.scrap = max(0, run.scrap - scrap)
            run.save(update_fields=["qty", "scrap", "start_time", "end_time"])
        new = MoRun.objects.create(shift_id=shift, line=machine.name, mo=m.number, item=m.part, qty=n, scrap=scrap, machine_qty=n, start_time=s, end_time=e)
        log_(new, "Moved to the MO its recipe is for", f"MO {got['mo']}", f"MO {m.number} {m.part} {n} pcs")
    counts = counted and not (m.source in ("s2k", "import") and local(e).date() < m.added)
    if counts:
        stagework.add_made(machine, m.pk, n)
        MO.objects.filter(pk=m.pk).update(scrap=F("scrap") + scrap)
    else:
        log_(new, "Added from the Scheduler, before the MO came in", "", f"MO {m.number} {n} pcs")
    said = f"{n:,} on {machine.name} from {engine.fmt_t(s)} moved from MO {old.s2k_number if old else got['mo']} to MO {m.s2k_number}"
    audit(ctx, f"{said}: the machine was on recipe {got['recipe']}")
    refresh_schedule("a run moved to the MO its recipe is for")
    return {"msg": said + "." + _before_s2k(0 if counts else n)}


@cmd("ranAssign", "schedule.edit")
def ran_assign(p, ctx):
    """Give a stretch the machine ran without an MO to an MO (see the top of this file). p: line, start (ms, as listed),
    mo, why. What the machine is making right now goes through the kiosk's own Pick MO, so the line runs that MO from
    here on."""
    machine = Machine.objects.filter(name=str(p.get("line") or "")).first()
    start = from_ms(p.get("start") or 0)
    need(machine and p.get("start"), "Pick a run from the list.")
    ShiftRun.objects.select_for_update().filter(machine=machine, active=True).first()   # the minute loop waits for this
    got = next((s for s in stretches(machine.name, start - timedelta(minutes=1), ctx.now)[0] if abs(s["start"] - start) <= timedelta(minutes=1)), None)
    need(got, "That run has changed or already has an MO. Reload the list.")
    m = _mo_typed(p)
    _right_filter(p, m, machine, got["recipe"])
    m = MO.objects.select_for_update().get(pk=m.pk)
    why = str(p.get("why") or "").strip()[:200]
    made, old = _give(machine, m, got["logs"][:-1] if got["live"] else got["logs"], got["recipe"], ctx, why)
    if got["live"]:
        now_made = got["logs"][-1]["made"]
        mo_attach({"line": machine.name, "mo": m.number, "qty": now_made, "rxOk": "1"}, ctx)
        made += now_made
    said = f"{made + old:,} on {machine.name} from {engine.fmt_t(got['start'])} given to MO {m.s2k_number}"
    audit(ctx, f"{said} ({m.part}), recipe {got['recipe'] or 'not reported'}: it ran without an MO" + (f". {why}" if why else ""))
    refresh_schedule("a run without an MO assigned")
    return {"msg": said + "." + _before_s2k(old) + (f" {machine.name} runs it from here." if got["live"] else "")}


def _before_s2k(old):
    return f" {old:,} of them ran before S2K sent this MO, so they're in its history but don't change what's left to make." if old else ""


def _right_filter(p, m, machine, rx):
    """Ask when the recipe is another filter's than the MO's (p["rxOk"] = "1": asked already)."""
    from hmi.recipes import names_another, runs_on
    part, mine = fits(rx, machine.name, [m])
    if rx and str(p.get("rxOk") or "") != "1" and (names_another(m.part, machine.name, rx) or part and not mine and not runs_on(m.part, machine.name, rx)):
        raise engine.Confirm(f"{machine.name} ran recipe {rx} then, but MO {m.s2k_number} is {m.part}. Is this the right MO?", "rxOk", "Yes, it's the right MO")


def _give(machine, m, logs, recipe, ctx, why):
    """MO runs for these parts of shift logs, counted to the MO. Returns (filters counted to it, filters kept as history only)."""
    from supervisor.models import HistoryEdit
    old = made = 0
    for g in logs:
        counts = not (m.source in ("s2k", "import") and local(g["end"]).date() < m.added)
        run = MoRun.objects.create(shift_id=g["shift"], line=machine.name, mo=m.number, item=m.part, qty=g["made"], machine_qty=g["made"],
                                   start_time=g["start"], end_time=g["end"])
        run.scrap = _records(run, m, counts)
        run.save(update_fields=["scrap"])
        if counts:
            stagework.add_made(machine, m.pk, g["made"])
            made += g["made"]
        else:
            old += g["made"]
        # "Added from …" marks a run that never added to its MO's count, so correcting it later doesn't either (supervisor.edit.snap)
        HistoryEdit.objects.create(t=ctx.now, by=ctx.by, kind="morun", obj_id=run.pk, line=machine.name, old="", why=why,
                                   field="Assigned in the Scheduler" if counts else "Added from the Scheduler, before the MO came in",
                                   new=f"MO {m.number} {m.part} {g['made']} pcs, recipe {recipe or 'not reported'}")
    return made, old


FIT_DAYS = 3
FITTED = "Fitted to the recipe change"


def fit_to_recipe(t):
    """Give each stretch with no MO to the MO that ran next on that line, when it's plain that it was the MO's already: the machine was
    on the same recipe all the way from the stretch to the MO's run, the recipe is known to be that MO's filter's
    (recipes.runs_on, the test an MO is linked by), nothing else ran between, and the stretch is all on earlier shift logs than
    the MO's. (On the MO's own log the operator was asked how many were the MO's, and that answer stands.) Looks back FIT_DAYS. Done once per
    stretch: a run a person deleted afterwards isn't put back. Returns how many were given."""
    from hmi.recipes import recipe_changes, runs_on
    from supervisor.models import HistoryEdit
    if not engine.rules().get("fitRecipe", 1):
        return 0
    ctx, n = engine.Ctx(t=t), 0
    a = t - timedelta(days=FIT_DAYS)
    for sh in ShiftRun.objects.select_for_update().filter(active=True, machine__isnull=False).select_related("machine", "mo"):
        line = sh.line
        runs = [(r.start_time, r.mo, r.shift_id) for r in MoRun.objects.filter(line=line, end_time__gt=a).order_by("start_time")]
        if sh.mo_id:
            runs.append((sh.mo_start or sh.start, sh.mo.number, sh.pk))
        for s in stretches(line, a - BACK, t)[0]:
            nxt = min((r for r in runs if r[0] >= s["end"] - timedelta(minutes=1)), key=lambda r: r[0], default=None)
            if s["live"] or s["end"] <= a or not s["recipe"] or not nxt or nxt[2] in {g["shift"] for g in s["logs"]}:
                continue
            m = MO.objects.filter(number=nxt[1]).exclude(source="floor").first()
            if not m or not runs_on(m.part, line, s["recipe"]) or {rx for _, rx in recipe_changes(line, s["start"] + timedelta(seconds=1), nxt[0])} != {s["recipe"]}:
                continue
            between = PpmReading.objects.filter(line=line, t__gt=s["end"], t__lte=nxt[0] - timedelta(minutes=1)).aggregate(u=Sum("units"))["u"] or 0
            if between >= SMALL:   # (another log's own MO, with no run on file)
                continue
            key = str(ms(s["start"]))
            if HistoryEdit.objects.filter(line=line, field=FITTED, old=key).exists():
                continue
            m = MO.objects.select_for_update().get(pk=m.pk)
            made, old = _give(sh.machine, m, s["logs"], s["recipe"], ctx, "It ran on this MO's recipe just before the MO")
            HistoryEdit.objects.create(t=t, by=ctx.by, kind="log", obj_id=s["logs"][0]["shift"] or sh.pk, line=line, field=FITTED, old=key,
                                       new=f"MO {m.number}: {made + old:,} from {engine.fmt_t(s['start'])}, recipe {s['recipe']}")
            said = (f"{line}: {made + old:,} made on recipe {s['recipe']} from {engine.fmt_t(s['start'])} with no MO given to MO {m.s2k_number}, "
                    "which ran next on it")
            audit(ctx, said + "." + _before_s2k(old))
            engine.notify(said + ".", "planner")
            n += 1
    if n:
        refresh_schedule("what ran before an MO on its recipe")
    return n


def recipe_windows(line, start, end, t):
    """The stretches between two recipe changes on a line that touch start…end and are over: [{"recipe", "start", "end", "free":
    filters no MO has, "all": every filter counted}]. What the machine is on now isn't one yet."""
    from hmi.recipes import recipe_changes
    marks = recipe_changes(line, start - timedelta(days=3), t)
    out, minute = [], timedelta(minutes=1)
    for (s, rx), (e, _) in zip(marks, marks[1:]):
        s, e = s - minute, e - minute   # (a reading is the minute before it)
        if e <= start or s >= end:
            continue
        out.append({"recipe": rx, "start": s, "end": e, "free": sum(x["made"] for x in stretches(line, s, e)[0] if not x["live"]),
                    "all": int(PpmReading.objects.filter(line=line, t__gt=s, t__lte=e).aggregate(n=Sum("units"))["n"] or 0)})
    return out


def crop_job(key):
    from .models import Job
    bits = str(key or "").split("__")
    j = Job.objects.select_related("mo", "machine").filter(mo_id=bits[0], op=bits[1], part=1).first() if len(bits) == 2 and bits[0].isdigit() else None
    need(j, "That run isn't on the board any more, or it's split. Reload the board.")
    need(not j.split_mode, "This run is split. Undo the split first, then crop it.")
    return j


@cmd("runCrop", "schedule.edit")
def run_crop(p, ctx):
    """Crop a run on the board to the time between two recipe changes: what the machine made then, that no MO has, is the MO's (as
    ranAssign), and the rest of the order goes next on the line (rest "next") or off the board (rest "hold").
    p: key, rest, and start (ms, the first change). Without start, what it ran is on it already and only the rest is decided."""
    from .engine import fmt_dt
    from .models import Job, keep_made
    j = crop_job(p.get("key"))
    machine, m = j.machine, MO.objects.select_for_update().get(pk=j.mo_id)
    need(p.get("rest") in ("next", "hold"), "Say what to do with the rest.")
    ShiftRun.objects.select_for_update().filter(machine=machine, active=True).first()
    old = 0
    if p.get("start"):
        start = from_ms(p["start"])
        w = next((x for x in recipe_windows(machine.name, start, start + timedelta(minutes=2), ctx.now) if abs(x["start"] - start) <= timedelta(minutes=1)), None)
        need(w, "Those recipe changes aren't there any more. Reload the board.")
        need(w["free"], f"{machine.name} made nothing without an MO between those two changes"
                        + (f": all {w['all']:,} are on other MOs already (click what ran on the board to see which)." if w["all"] else "."))
        _right_filter(p, m, machine, w["recipe"])
        logs = [g for s in stretches(machine.name, w["start"], w["end"])[0] if not s["live"] for g in s["logs"]]
        made, old = _give(machine, m, logs, w["recipe"], ctx, "Cropped to the recipe changes on the board")
        j.refresh_from_db()
        m.refresh_from_db()
        said = f"MO {m.s2k_number} cropped to recipe {w['recipe']} on {machine.name}: {made + old:,} made from {fmt_dt(ms(w['start']))} to {fmt_dt(ms(w['end']))}"
    else:   # what it ran is on it already: only the rest is decided
        said = f"MO {m.s2k_number} ends at the recipe change on {machine.name}"
    left = max(0, stagework.total(machine, m) - (int(j.wip_qty or 0) if stagework.is_stage(machine) else max(0, m.produced - m.scrap)))
    rest = ""
    if left and p["rest"] == "next":
        j.req_start, j.follow = ctx.now, True
        j.save(update_fields=["req_start", "follow"])
        rest = f" The other {left:,} are next on the line."
    elif left and keep_made(m, j.op) is not None:   # (a later stage with some made: its count lives on the job)
        rest = f" The other {left:,} are on hold (Orders › On hold)."
    elif left:
        Job.objects.filter(pk=j.pk).delete()
        rest = f" The other {left:,} are off the board (Not on board)."
    audit(ctx, said + "." + rest)
    refresh_schedule("a run cropped to its recipe")
    return {"msg": said + "." + _before_s2k(old) + rest}


def _records(run, mo, counts):
    """The QC checks, stops, roll tags and quality issues kept with no MO in the run's time are the MO's now. Returns the checks' scrap (added
    to the MO's too, when the run counts to it)."""
    at = dict(line=run.line, mo="")
    checks = QCCheck.objects.filter(**at, t__gte=run.start_time, t__lte=run.end_time)
    x = checks.aggregate(s=Sum("scrap"), d=Sum("scrapped"))
    scrap = int(x["s"] or 0) + int(x["d"] or 0)
    checks.update(mo=mo.number)
    for model in (AutoQC, QualityIssue, RollTag):
        model.objects.filter(**at, t__gte=run.start_time, t__lte=run.end_time).update(mo=mo.number)
    Downtime.objects.filter(**at, start_time__gte=run.start_time, start_time__lt=run.end_time).update(mo=mo.number)
    if counts and scrap:
        MO.objects.filter(pk=mo.pk).update(scrap=Greatest(F("scrap") + scrap, 0))
    return scrap
