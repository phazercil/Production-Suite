"""The MO a machine runs, found from the schedule when nobody has picked one (called once a minute by engine.tick).

An MO is only taken when the recipe the machine reports is that MO's filter's (recipes.runs_on). A machine that reports
no recipe, or one that belongs to nothing scheduled on it, is left as it is. Four cases, never during a changeover:

1. No MO on the machine: the first scheduled MO on that recipe is linked. What this shift made on the recipe with no MO
   goes to it, back to when the recipe was loaded.
2. Nobody logged in and the machine changed to another recipe, running or stopped: the first scheduled MO on the new
   recipe takes over at the change, with what was held since.
3. Nobody logged in and the next MO runs on the same recipe (an AQ and an MG number of one filter), so the recipe can't
   tell them apart. In this order: what the inkjet prints, when it is read for the line and names one of them (ink_watch);
   otherwise the quantity: once the MO running has all it was ordered for, the next one gets what is made after that.

4. Nobody logged in and the machine is on another filter's recipe, with nothing scheduled on it: the MO is let go
   (_free). It keeps what it made before the recipe changed; the rest is given to no MO until one is linked or picked.

With someone logged in, going from one MO to the next stays the operator's changeover. "First" is the order on the
Scheduler board; an MO that already has its full quantity is passed over. Every link is written to the audit log and
told to the line, with what it was decided from. A log linked by itself is marked ("auto" in rx), so it gets an MO run
when it closes, even with nobody logged in: that is what Supervisor corrects."""
from datetime import timedelta

from django.core.cache import cache
from django.db.models import Sum

from plant.models import MO

from . import engine, inkjet, recipes, stagework
from .models import MoRun, PpmReading


def scheduled(machine, recipe, exclude=None):
    """The MOs on the board for this machine that run on this recipe and still need filters, in the board's order. One whose only claim to
    it is its own last run, when the recipe is another filter's by name, is given only when there's no other."""
    known, out, doubt = {}, [], []
    for mo in stagework.queue(machine, exclude):
        if mo.part not in known:
            known[mo.part] = recipes.runs_on(mo.part, machine.name, recipe)
        if known[mo.part] and not _full(machine, mo) and not engine.running_elsewhere(mo, machine):
            # known only from its own last run, on what is another filter's recipe: that run may have been a mistake
            (doubt if recipes.names_another(mo.part, machine.name, recipe, learned=False) else out).append(mo)
    return out or doubt


def _full(machine, mo):
    total = stagework.total(machine, mo)
    return total > 0 and stagework.made(machine, mo) >= total


def _reading(line):
    """What the line's inkjet prints now, its job name and printed message as one text ("" when it isn't read)."""
    cfg = engine.config()
    if not inkjet.configured(cfg, line):
        return ""
    r = inkjet.read(line, cfg)
    v = (r.get("v") or {}) if r.get("ok") else {}
    return " | ".join(str(v.get(k) or "").strip().upper() for k in ("job", "message") if v.get(k))


def printed_for(mo, text):
    """How surely the inkjet's text names this MO: 2 its own part number is in it as it's
    printed (inkjet.prints: 3047 for MG3047, the letters at the end exact), 1 the job name set for its filter in
    the 3D viewer (an AQ and an MG number of one filter share that one), 0 it doesn't."""
    if not text:
        return 0
    if inkjet.prints(text, mo.asked):   # what's printed is the number ordered
        return 2
    job = ((inkjet.expected(mo) or {}).get("job") or "").upper()
    return 1 if job and job == text.split(" | ")[0] else 0


def _first(mos, text):
    """The one the inkjet names best, else the first on the board: (mo, how it was told)."""
    by = max(mos, key=lambda m: printed_for(m, text)) if text else None
    return (by, "what the inkjet prints") if by and printed_for(by, text) else (mos[0], "the recipe loaded and the schedule")


def ink_watch(sh, recipe, t, units):
    """The inkjet changed to the next MO's part number: that is when the MO running ended, whoever is logged in. Two
    minutes in a row (a glance doesn't count); what was made from the first of them on is held for the next MO, as
    after a recipe change (engine.recipe_watch). During a changeover the time is kept with it ("inkAt") and Finish
    divides the count there. Returns True when this minute's units are held."""
    co = sh.co if sh.co and sh.co.get("step", 0) >= 2 else None
    rx = dict(sh.rx or {})
    held = bool(not co and rx.get("ink") and rx.get("off") and rx.get("mo") == sh.mo_id)
    if co and (co.get("inkAt") or not co.get("oldMo")) or not co and (not sh.mo_id or rx.get("off") and not held):
        return False
    text = _reading(sh.line)
    old = MO.objects.filter(pk=co["oldMo"]).first() if co else sh.mo
    key = f"inkjetmo:{sh.machine_id}"
    new, theirs, mine = None, 0, printed_for(old, text) if old else 2
    if text and mine < 2:
        picked = MO.objects.filter(pk=co["newMo"]) if co and co.get("newMo") else ()   # (its changeover's next MO, on the board or not)
        for mo in [*picked, *stagework.queue(sh.machine, old.pk)]:
            n = printed_for(mo, text)
            if n > max(theirs, mine) and not engine.running_elsewhere(mo, sh.machine) and (not recipe or recipes.runs_on(mo.part, sh.line, recipe)):
                new, theirs = mo, n
    if held:
        if mine > theirs:   # back on this MO's: what was held is its own after all
            n = int(rx.get("held") or 0)
            stagework.add_made(sh.machine, sh.mo_id, n)
            sh.mo_count += n
            sh.rx = {"mo": sh.mo_id, "recipe": rx.get("recipe") or ""}
            return False
        sh.rx = {**rx, "held": int(rx.get("held") or 0) + units}
        return True
    if not new:
        cache.delete(key)
        return False
    seen = cache.get(key)
    if not seen or seen["mo"] != new.pk or seen["old"] != old.pk:
        cache.set(key, {"mo": new.pk, "old": old.pk, "at": t - timedelta(minutes=1)}, 600)
        return False
    cache.delete(key)
    at = seen["at"]
    if co:
        sh.co = {**co, "inkAt": engine.ms(at)}
        return False
    back = PpmReading.objects.filter(shift=sh, t__gt=at, t__lt=t).aggregate(n=Sum("units"))["n"] or 0
    back = max(0, min(int(back), sh.mo_count))
    if back:
        stagework.add_made(sh.machine, sh.mo_id, -back)
        sh.mo_count -= back
    sh.rx = {"mo": sh.mo_id, "recipe": rx.get("recipe") or recipe or "", "to": new.part, "ink": True, "inkMo": new.pk, "off": True,
             "changed": engine.ms(at), "held": back + units}
    if sh.person_id:
        engine.notify(f"{sh.line}'s inkjet changed to {new.part} (MO {new.number}) at {engine.fmt_t(at)}: MO {old.number} ends there. "
                      "End order and pick the next MO on the kiosk; what's made from then on goes to it.", "co", lines=[sh.line])
    return True


def link(sh, recipe, t, units):
    """One minute of a log: link or move on to the scheduled MO when the machine's recipe says so. True when it did."""
    if sh.co or not sh.machine_id:
        return False
    if not sh.mo_id:
        return bool(recipe) and _new(sh, recipe, t)
    if sh.person_id:
        return False
    cut, held = engine.recipe_cut(sh)
    if cut and sh.rx.get("ink"):
        mo = MO.objects.filter(pk=sh.rx.get("inkMo"), status="OPEN").first()
        return bool(mo) and not engine.running_elsewhere(mo, sh.machine) and _move(sh, mo, cut, held, "when the inkjet changed to its part number")
    if not recipe:
        return False
    if cut:
        mos = scheduled(sh.machine, recipe, sh.mo_id)
        if not mos:
            return _free(sh, recipe)
        mo, how = _first(mos, _reading(sh.line))
        return _move(sh, mo, cut, held, f"when the machine changed to recipe {recipe}, from {how}")
    # It began on this recipe, so nothing changed since: it was never this MO. A recipe only learned from the MO's last run doesn't
    # speak for it when another MO scheduled here is known to run on it: that run may have been this same mistake.
    if recipes.names_another(sh.mo.part, sh.line, recipe) or \
            recipes.names_another(sh.mo.part, sh.line, recipe, learned=False) and scheduled(sh.machine, recipe, sh.mo_id):
        return _free(sh, recipe, sure=True)
    if units <= 0:
        return False
    return _same_recipe(sh, recipe, t, units)


def _confirmed(sh, recipe):
    """The recipe has been on for RECIPE_CONFIRM minutes in a row."""
    last = list(PpmReading.objects.filter(shift=sh).order_by("-t").values_list("recipe", flat=True)[:engine.RECIPE_CONFIRM])
    return len(last) >= engine.RECIPE_CONFIRM and all(x == recipe for x in last)


def _free(sh, recipe, sure=False):
    """Take the MO off the machine: nobody is running it and it's on another recipe, which nothing scheduled here uses.
    The MO keeps what it made before the recipe changed (as an MO run) and stays on the schedule."""
    if not _confirmed(sh, recipe) or not sure and recipes.recipe_ok(sh.mo.part, sh.line, recipe):
        return False
    old, at, kept = _let_go(sh)
    _tell(sh, f"{sh.line}: MO {old.number} ({old.part}) taken off the machine. Nobody is logged in and it's on recipe {recipe} since "
              f"{engine.fmt_t(at)}, which isn't that filter's. MO {old.number} keeps the {kept:,} made before then and stays on the schedule.")
    return True


def unscheduled(sh, t, by):
    """The planner took the MO off the board while nobody is logged in: the machine lets go of it too, or its next minute would put it
    back. What it made on its own recipe stays the MO's."""
    recipe = (engine.recipe_since(sh) or {}).get("recipe") or ""
    own = not (recipe and recipes.names_another(sh.mo.part, sh.line, recipe, learned=False))
    old, at, kept = _let_go(sh, None if not own or engine.recipe_cut(sh)[0] else t)
    _tell(sh, f"{sh.line}: MO {old.number} ({old.part}) taken off the machine at {engine.fmt_t(at)}: {by} took it off the schedule and nobody is "
              f"logged in. MO {old.number} keeps the {kept:,} made.")


def _let_go(sh, at=None):
    """The machine runs no MO from `at` on; without it, from when the recipe changed (or was loaded). Returns (the MO, when, what it keeps)."""
    old, start = sh.mo, sh.mo_start or sh.start
    given = at is not None
    if not given:
        at, _ = engine.recipe_cut(sh)
    if not given and not at:   # it has been on this recipe since the MO began: what it was given on it isn't its own
        since = engine.recipe_since(sh)
        at = max(since["at"], start)
        n = min(sh.mo_count, int(PpmReading.objects.filter(shift=sh, t__gt=at).aggregate(n=Sum("units"))["n"] or 0))
        stagework.add_made(sh.machine, old.pk, -n)
        sh.mo_count -= n
    if sh.mo_count:
        MoRun.objects.create(shift=sh, line=sh.line, mo=old.number, item=old.part, qty=sh.mo_count, start_time=start, end_time=at)
    if stagework.is_stage(sh.machine):
        stagework.end_job(sh.machine, old, False)
    kept = sh.mo_count
    sh.mo, sh.mo_start, sh.mo_count, sh.rx = None, None, 0, None
    sh.save(update_fields=["mo", "mo_start", "mo_count", "rx"])
    return old, at, kept


def _new(sh, recipe, t):
    """No MO on the machine: link the first scheduled one on its recipe."""
    if not _confirmed(sh, recipe):
        return False
    mos = scheduled(sh.machine, recipe)
    if not mos:
        return False
    mo, how = _first(mos, _reading(sh.line))
    ended = MoRun.objects.filter(shift=sh).order_by("-end_time").values_list("end_time", flat=True).first()
    since = engine.recipe_since(sh, after=ended)   # filters made before then belong to the MO that ended
    if not since:
        return False
    made, start = since["made"], since["at"]
    engine.claim(mo, sh.machine, "the schedule", t)
    if made:
        stagework.add_made(sh.machine, mo.pk, made)
    sh.mo, sh.mo_start, sh.mo_count, sh.rx = mo, start, made, {"mo": mo.pk, "recipe": recipe, "auto": True}
    sh.save(update_fields=["mo", "mo_start", "mo_count", "rx"])
    _tell(sh, f"{sh.line}: MO {mo.number} ({mo.part}) linked by itself, from {how}. Recipe {recipe} since {engine.fmt_t(start)}, "
              f"{made:,} made since then count to it.")
    engine.event("mo_start", {"line": sh.line, "mo": mo.number, "item": mo.part, "steps_from": "schedule"})
    return True


def _same_recipe(sh, recipe, t, units):
    """The MO running and the next one share the recipe, and the inkjet hasn't told them apart (ink_watch): once the MO
    has its ordered quantity the rest is the next one's, unless the inkjet still prints this MO's."""
    sh.mo.refresh_from_db(fields=["produced"])   # this minute's filters were just added in the database
    total = stagework.total(sh.machine, sh.mo)
    over = stagework.made(sh.machine, sh.mo) - total
    if total <= 0 or over <= 0:
        return False
    mos = scheduled(sh.machine, recipe, sh.mo_id)
    text = _reading(sh.line)
    if not mos or printed_for(sh.mo, text) > printed_for(mos[0], text):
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
    recipe = (sh.rx or {}).get("to") if not (sh.rx or {}).get("ink") else sh.rx.get("recipe")
    recipe = recipe or (sh.rx or {}).get("recipe") or ""
    engine.next_mo(sh, mo, at, made)
    if not before:   # loaded, but nothing was made on it (a recipe tried and changed back): no run to keep
        MoRun.objects.filter(shift=sh, mo=old.number, qty=0, scrap=0, end_time=at).delete()
    sh.rx = {"mo": mo.pk, "recipe": recipe, "auto": True} if recipe else None
    sh.save(update_fields=["mo", "mo_start", "mo_count", "rx"])
    _tell(sh, f"{sh.line}: MO {old.number} → {mo.number} ({mo.part}) at {engine.fmt_t(at)} with nobody logged in, {why} "
              f"({before:,} before, {made:,} after).")
    engine.event("mo_start", {"line": sh.line, "mo": mo.number, "item": mo.part, "steps_from": "schedule"})
    return True


def _tell(sh, text):
    engine.audit(engine.Ctx(), text)
    engine.notify(text, "co", lines=[sh.line])
