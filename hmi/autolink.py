"""The MO a machine runs, found from the schedule when nobody has picked one (called once a minute by engine.tick).

An MO is only taken when the recipe the machine reports is that MO's filter's (recipes.runs_on). A machine that reports
no recipe, or one that belongs to nothing scheduled on it, is left as it is. Three cases, never during a changeover:

1. No MO on the machine: the first scheduled MO on that recipe is linked. What this shift made on the recipe with no MO
   goes to it, back to when the recipe was loaded.
2. Nobody logged in and the machine changed to another recipe: the first scheduled MO on the new recipe takes over at
   the change, with what was held since.
3. Nobody logged in and the next MO runs on the same recipe (an AQ and an MG number of one filter), so the recipe can't
   tell them apart. In this order: the inkjet's job name, when it is read for the line and differs between the two;
   otherwise the quantity: once the MO running has all it was ordered for, the next one gets what is made after that.

With someone logged in, going from one MO to the next stays the operator's changeover. "First" is the order on the
Scheduler board; an MO that already has its full quantity is passed over. Every link is written to the audit log and
told to the line, with what it was decided from."""
from datetime import timedelta

from django.core.cache import cache
from django.db.models import Sum

from . import engine, inkjet, recipes, stagework
from .models import MoRun, PpmReading


def scheduled(machine, recipe, exclude=None):
    """The MOs on the board for this machine that run on this recipe and still need filters, in the board's order."""
    known, out = {}, []
    for mo in stagework.queue(machine, exclude):
        if mo.part not in known:
            known[mo.part] = recipes.runs_on(mo.part, machine.name, recipe)
        if known[mo.part] and not _full(machine, mo) and not engine.running_elsewhere(mo, machine):
            out.append(mo)
    return out


def _full(machine, mo):
    total = stagework.total(machine, mo)
    return total > 0 and stagework.made(machine, mo) >= total


def _job(mo):
    return ((inkjet.expected(mo) or {}).get("job") or "").lower()


def _printing(line):
    """The job name the inkjet reports now ("" when the line's inkjet isn't read or gives none)."""
    r = inkjet.read(line, engine.config())
    return str((r.get("v") or {}).get("job") or "").strip().lower() if r.get("ok") else ""


def _first(mos, job):
    """The one whose job the inkjet is printing, else the first on the board: (mo, how it was told)."""
    by = next((m for m in mos if job and _job(m) == job), None)
    return (by, "the inkjet's job name") if by else (mos[0], "the recipe loaded and the schedule")


def link(sh, recipe, t, units):
    """One minute of a log: link or move on to the scheduled MO when the machine's recipe says so. True when it did."""
    if sh.co or not recipe or not sh.machine_id:
        return False
    if not sh.mo_id:
        return _new(sh, recipe, t)
    if sh.person_id:
        return False
    cut, held = engine.recipe_cut(sh)
    if cut:
        mos = scheduled(sh.machine, recipe, sh.mo_id)
        if not mos:
            return False
        mo, how = _first(mos, _printing(sh.line))
        return _move(sh, mo, cut, held, f"when the machine changed to recipe {recipe}, from {how}")
    if units <= 0:
        return False
    return _same_recipe(sh, recipe, t, units)


def _new(sh, recipe, t):
    """No MO on the machine: the recipe has to be on for RECIPE_CONFIRM minutes in a row."""
    log = PpmReading.objects.filter(shift=sh)
    last = list(log.order_by("-t").values_list("recipe", flat=True)[:engine.RECIPE_CONFIRM])
    if len(last) < engine.RECIPE_CONFIRM or any(x != recipe for x in last):
        return False
    mos = scheduled(sh.machine, recipe)
    if not mos:
        return False
    mo, how = _first(mos, _printing(sh.line))
    ended = MoRun.objects.filter(shift=sh).order_by("-end_time").values_list("end_time", flat=True).first()
    if ended:   # filters made before then belong to the MO that ended
        log = log.filter(t__gt=ended)
    other = log.exclude(recipe__in=("", recipe)).order_by("-t").values_list("t", flat=True).first()
    if other:
        log = log.filter(t__gt=other)
    first = log.filter(recipe=recipe).order_by("t").values_list("t", flat=True).first()
    if not first:
        return False
    made = int(log.filter(t__gte=first).aggregate(n=Sum("units"))["n"] or 0)
    start = max(first - timedelta(minutes=1), sh.start)
    engine.claim(mo, sh.machine, "the schedule", t)
    if made:
        stagework.add_made(sh.machine, mo.pk, made)
    sh.mo, sh.mo_start, sh.mo_count, sh.rx = mo, start, made, None
    sh.save(update_fields=["mo", "mo_start", "mo_count", "rx"])
    _tell(sh, f"{sh.line}: MO {mo.number} ({mo.part}) linked by itself, from {how}. Recipe {recipe} since {engine.fmt_t(start)}, "
              f"{made:,} made since then count to it.")
    engine.event("mo_start", {"line": sh.line, "mo": mo.number, "item": mo.part, "steps_from": "schedule"})
    return True


def _same_recipe(sh, recipe, t, units):
    """The MO running and the next one share the recipe: the inkjet's job, else the ordered quantity, tells them apart."""
    job, mine = _printing(sh.line), _job(sh.mo)
    key = f"inkjetmo:{sh.pk}"
    if job and mine and job != mine:
        mo = next((m for m in scheduled(sh.machine, recipe, sh.mo_id) if _job(m) == job), None)
        seen = cache.get(key)
        if mo and not (seen and seen["mo"] == mo.pk):   # first minute on the other job: a glance at it doesn't count
            cache.set(key, {"mo": mo.pk, "t": t}, 3600)
            return False
        if mo:
            made = PpmReading.objects.filter(shift=sh, t__gte=seen["t"]).aggregate(n=Sum("units"))["n"] or 0
            return _give(sh, mo, seen["t"] - timedelta(minutes=1), int(made), "when the inkjet changed to its job name")
        return False
    cache.delete(key)
    sh.mo.refresh_from_db(fields=["produced"])   # this minute's filters were just added in the database
    total = stagework.total(sh.machine, sh.mo)
    over = stagework.made(sh.machine, sh.mo) - total
    if total <= 0 or over <= 0:
        return False
    mos = scheduled(sh.machine, recipe, sh.mo_id)
    if not mos or (job and job == mine and _job(mos[0]) not in ("", job)):   # the inkjet still prints this MO's job
        return False
    return _give(sh, mos[0], t, min(over, units), f"assumed: MO {sh.mo.number} has its {total:,} and both run on recipe {recipe}. "
                                                  "Correct it in Supervisor if it changed over at another count")


def _give(sh, mo, at, n, why):
    """Move the last n counted from the MO running to the next one, which starts at `at`."""
    n = max(0, min(n, sh.mo_count))
    if n:
        stagework.add_made(sh.machine, sh.mo_id, -n)
        sh.mo_count -= n
    return _move(sh, mo, at, n, why)


def _move(sh, mo, at, made, why):
    old = sh.mo
    before = sh.mo_count
    engine.claim(mo, sh.machine, "the schedule", at)
    engine.next_mo(sh, mo, at, made)
    sh.save(update_fields=["mo", "mo_start", "mo_count", "rx"])
    _tell(sh, f"{sh.line}: MO {old.number} → {mo.number} ({mo.part}) at {engine.fmt_t(at)} with nobody logged in, {why} "
              f"({before:,} before, {made:,} after).")
    engine.event("mo_start", {"line": sh.line, "mo": mo.number, "item": mo.part, "steps_from": "schedule"})
    return True


def _tell(sh, text):
    engine.audit(engine.Ctx(), text)
    engine.notify(text, "co", lines=[sh.line])
