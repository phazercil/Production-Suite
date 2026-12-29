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
    a = t - timedelta(days=days)
    rows, small, small_made = [], 0, 0
    orders = list(MO.objects.filter(status="OPEN", parent__isnull=True).exclude(source="floor").order_by("due", "number"))
    seen = {}
    for m in Machine.objects.filter(name__in=PpmReading.objects.filter(t__gt=a).order_by().values_list("line", flat=True).distinct()):
        got, n, made = stretches(m.name, a - BACK, t)   # a run under way when the time asked for begins is shown whole
        got = [s for s in got if s["end"] > a]
        small, small_made = small + n, small_made + made
        for s in got:
            k = (s["recipe"], m.name)
            if k not in seen:
                seen[k] = fits(s["recipe"], m.name, orders)
            part, mos = seen[k]
            rows.append({"line": m.name, "recipe": s["recipe"], "part": part, "start": ms(s["start"]), "end": ms(s["end"]), "made": s["made"],
                         "live": s["live"], "mos": [{"number": x.s2k_number, "part": x.part, "due": x.due.isoformat() if x.due else None}
                                                    for x in mos[:12]]})
    rows.sort(key=lambda r: -r["start"])
    return {"rows": rows, "small": small, "smallMade": small_made}


@cmd("ranAssign", "schedule.edit")
def ran_assign(p, ctx):
    """Give a stretch the machine ran without an MO to an MO (see the top of this file). p: line, start (ms, as listed),
    mo, why. What the machine is making right now goes through the kiosk's own Pick MO, so the line runs that MO from
    here on."""
    from supervisor.models import HistoryEdit
    machine = Machine.objects.filter(name=str(p.get("line") or "")).first()
    start = from_ms(p.get("start") or 0)
    need(machine and p.get("start"), "Pick a run from the list.")
    ShiftRun.objects.select_for_update().filter(machine=machine, active=True).first()   # the minute loop waits for this
    got = next((s for s in stretches(machine.name, start - timedelta(minutes=1), ctx.now)[0] if abs(s["start"] - start) <= timedelta(minutes=1)), None)
    need(got, "That run has changed or already has an MO. Reload the list.")
    typed = str(p.get("mo") or "").strip()
    need(typed, "Type the MO number.")
    m = engine.open_mo(typed) or stagework.order_of(MO.objects.filter(number=typed).first())
    need(m, f"MO {typed} isn't on file. Check the number (import it or pull it from S2K first).")
    need(m.source != "floor", f"{m.number} is a run by filter number, not an MO from S2K. Type the real MO.")
    from hmi.recipes import names_another, runs_on
    rx = got["recipe"]
    part, mine = fits(rx, machine.name, [m])
    if rx and str(p.get("rxOk") or "") != "1" and (names_another(m.part, machine.name, rx) or part and not mine and not runs_on(m.part, machine.name, rx)):
        raise engine.Confirm(f"{machine.name} ran recipe {got['recipe']} then, but MO {m.s2k_number} is {m.part}. Is this the right MO?",
                             "rxOk", "Yes, it's the right MO")
    m = MO.objects.select_for_update().get(pk=m.pk)
    why = str(p.get("why") or "").strip()[:200]
    logs, now_made = list(got["logs"]), 0
    if got["live"]:
        now_made = logs.pop()["made"]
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
                                   new=f"MO {m.number} {m.part} {g['made']} pcs, recipe {got['recipe'] or 'not reported'}")
    if got["live"]:
        mo_attach({"line": machine.name, "mo": m.number, "qty": now_made, "rxOk": "1"}, ctx)
        made += now_made
    said = f"{made + old:,} on {machine.name} from {engine.fmt_t(got['start'])} given to MO {m.s2k_number}"
    audit(ctx, f"{said} ({m.part}), recipe {got['recipe'] or 'not reported'}: it ran without an MO" + (f". {why}" if why else ""))
    refresh_schedule("a run without an MO assigned")
    return {"msg": said + "." + (f" {old:,} of them ran before S2K sent this MO, so they're in its history but don't change what's left to make." if old else "")
                   + (f" {machine.name} runs it from here." if got["live"] else "")}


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
