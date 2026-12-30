"""Which recipe a filter runs on, to check the machine has the right one loaded after a changeover.

Set: the filter's Recipe in the 3D filter builder's info sheet (Quality › 3D viewer; a customer part number uses its
base filter's). Learned: otherwise, the recipe the machine ran most on the filter's last run on that line."""
from django.db.models import Count

from plant.models import part_key

from .models import MoRun, PpmReading


def recipe_for(part, line):
    """(recipe, "set" | "learned") for a part on a line, or ("", "") when it isn't known."""
    from quality.viewer import find
    x = find(part) if part else None
    r = str((((x.data or {}).get("info") or {}).get("recipe") if x else "") or "").strip()
    if r:
        return r, "set"
    run = (MoRun.objects.filter(line=line, item__in={part, part_key(part)}).exclude(start_time=None).exclude(end_time=None)
           .order_by("-end_time").first())
    if run:
        top = (PpmReading.objects.filter(line=line, t__gt=run.start_time, t__lte=run.end_time).exclude(recipe="")
               .values("recipe").annotate(n=Count("id")).order_by("-n").first())
        if top:
            return top["recipe"], "learned"
    return "", ""


def recipe_ok(part, line, loaded):
    """Is the recipe the machine has loaded the right one for this filter? True, False, or None when it can't be told
    (no recipe reported, or none on file for the filter and the loaded one is a bare number). Right: the filter's own
    part number (or its base), or its recipe from recipe_for (set in the 3D library, or learned from its last run)."""
    from plant.models import part_key
    rx = str(loaded or "").strip().upper()
    if not rx or not part:
        return None
    if rx in {part.upper(), part_key(part).upper()}:
        return True
    want, how = recipe_for(part, line)
    if want and rx == want.strip().upper():
        return True
    if how != "set":   # its base number, or another of its own numbers (MG4127 on AQ1293)
        from plant import specs as on_file
        x = on_file.find(part)
        if x and part_key(rx) in {on_file.base(x), *on_file.numbers(x)}:
            return True
    if want:
        return False
    return None if rx.isdigit() else False


def recipe_wrong(part, line, loaded):
    """True when the machine has a recipe loaded that is known not to be this filter's: the filter's Recipe is set
    on its information sheet (3D filter library), and the loaded one is neither that nor the filter's own part
    number. A recipe only learned from the filter's last run is a hint (the kiosk says "Check the recipe"), not
    proof, and a filter with no recipe on file has nothing to compare: neither holds an MO back."""
    if recipe_ok(part, line, loaded) is not False:
        return False
    want, how = recipe_for(part, line)
    return bool(want) and how == "set"


def names_another(part, line, loaded, learned=True):
    """True when the machine is on another filter's recipe: it's not the Recipe set for this part, or it is the part
    number of a different filter in the catalog. Never for a name nobody knows. A recipe learned from the part's last
    run counts as its own, unless learned=False (when that run is the one being questioned)."""
    from plant import specs as on_file
    if not part or not loaded or (learned and recipe_ok(part, line, loaded) is not False):
        return False
    if recipe_for(part, line)[1] == "set":
        return recipe_wrong(part, line, loaded)
    mine, shared = on_file.find(part), on_file.shared(str(loaded).strip())
    if shared:   # a base number (AQ1251) several filters share, none of them this one
        return bool(mine and mine.pk not in {x.pk for x in shared})
    other = on_file.find(str(loaded).strip())
    return bool(mine and other and mine.pk != other.pk)


def runs_on(part, line, recipe):
    """Is this known to be the recipe the filter runs on? In this order: a Recipe set for the filter decides (yes only
    when it's this one); the recipe is the filter's own number, or the base number it is made from (MG4127 on AQ1293);
    the recipe learned from its last run on the line. Anything else, no: an MO is never linked on a guess."""
    from plant import specs as on_file
    rx = part_key(recipe)
    if not rx or not part:
        return False
    want, how = recipe_for(part, line)
    if how == "set":
        return recipe_ok(part, line, recipe) is True
    x = on_file.find(part)
    if rx == part_key(part) or (x and rx in {on_file.base(x), *on_file.numbers(x)}):
        return True
    return bool(want) and part_key(want) == rx


def same_recipe(a, b, line):
    """The recipe two parts share on a line ("" when either isn't known or they differ): the next MO needs only a
    short changeover."""
    ra, rb = recipe_for(a, line)[0] if a else "", recipe_for(b, line)[0] if b else ""
    return ra if ra and rb and ra.strip().upper() == rb.strip().upper() else ""


def part_for_recipe(recipe, line):
    """The filter a recipe loaded in the machine is for, when no MO says: (part, how), ("", "") when it isn't
    known, or ("", "shared") when the recipe is a base number several filters share (plant.specs.shared lists them).
    "named": the recipe is the filter's own part number (an AQ number, or one the 3D library or the specs know);
    "set": a filter whose Recipe in the 3D filter builder's info sheet is this one;
    "learned": the filter of the last MO run on this line that had this recipe loaded."""
    from plant import specs as on_file
    from plant.models import MO, FilterModel3D
    from quality.viewer import find
    rx = str(recipe or "").strip()
    if not rx:
        return "", ""
    up = rx.upper()
    x = find(up)
    if x:   # named by the number MOs run it under (its customer number), not its part name in the library
        return on_file.label(x), "named"
    if on_file.shared(up):
        return "", "shared"   # a base number several filters share: the MO's part number says which
    if on_file.exists(up) or MO.objects.filter(part=up).exists():
        return up, "named"
    for y in FilterModel3D.designs.all().only("part", "data"):
        if str((((y.data or {}).get("info") or {}).get("recipe")) or "").strip().upper() == up and y.part:
            return on_file.label(y), "set"
    # the last run on this line that had it loaded: back from the recipe's last minute, one run at a time (asking it of every run ever made
    # is what made a log slow to open)
    t = PpmReading.objects.filter(line=line, recipe=rx).order_by("-t").values_list("t", flat=True).first()
    while t:
        run = MoRun.objects.filter(line=line, start_time__lt=t).exclude(item="").order_by("-end_time").first()
        if not run or run.end_time >= t:
            return (run.item.upper(), "learned") if run else ("", "")
        t = PpmReading.objects.filter(line=line, recipe=rx, t__lte=run.end_time).order_by("-t").values_list("t", flat=True).first()
    return "", ""


def parts_for_recipe(recipe):
    """Every filter in the Filter catalog that runs on a recipe, by the numbers MOs have them under: [(number, which filter)]. The filter named
    by it, every filter sharing it as a base number, and the ones whose Recipe on the information sheet is this one."""
    from plant import specs as on_file
    rx = part_key(recipe)
    if not rx:
        return []
    found = {}
    x = on_file.find(rx)
    every = [x] if x else []
    every += on_file.shared(rx)
    every += [s.x for s in {id(s.x): s for s in on_file.all().values() if not s.no_design}.values()
              if part_key(str((((s.x.data or {}).get("info") or {}).get("recipe")) or "")) == rx]
    for y in every:
        for n in on_file.customers(y) or [on_file.label(y)]:
            found.setdefault(part_key(n), y.part)
    return sorted(found.items())


def recipe_changes(line, start, end):
    """[(time, recipe)] between start and end: the first minute the machine reported a recipe, and each minute it reported
    another one than the time before. A minute that reports none changes nothing. The database compares the minutes,
    so a month of them isn't read."""
    from django.db.models import F, Q, Window
    from django.db.models.functions import Lag
    rows = (PpmReading.objects.filter(line=line, t__gte=start, t__lte=end).exclude(recipe="")
            .annotate(was=Window(Lag("recipe"), order_by=[F("t").asc(), F("id").asc()])))
    return list(rows.filter(Q(was__isnull=True) | ~Q(was=F("recipe"))).order_by("t").values_list("t", "recipe"))


def recipe_marks(line, start, end, starts=()):
    """The chart's recipe lines between start and end: [(time, recipe)] each time the machine's recipe changed, and
    at each shift start in `starts` the recipe it was running then (a shift carrying on with the same recipe)."""
    from datetime import timedelta
    rows = recipe_changes(line, start - timedelta(hours=12), end)
    out = [(t, rx) for t, rx in rows[1:] if t >= start]
    for s in starts:   # the recipe running at a shift's start (the last one seen before it, or the first after)
        if not (start <= s <= end):
            continue
        before = [rx for t, rx in rows if t <= s]
        rx = before[-1] if before else next((rx for t, rx in rows if t > s), None)
        if rx and not any(abs((t - s).total_seconds()) < 120 for t, _ in out):
            out.append((s, rx))
    if rows and not starts and rows[0][0] >= start:
        out.append(rows[0])   # the first recipe seen, when no shift start marks it
    return sorted(out)
