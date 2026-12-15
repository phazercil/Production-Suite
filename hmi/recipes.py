"""Which recipe a filter runs on, to check the machine has the right one loaded after a changeover.

Set: the filter's Recipe in the 3D filter builder's info sheet (Quality › 3D viewer; a customer part number uses its
base filter's). Learned: otherwise, the recipe the machine ran most on the filter's last run on that line."""
from django.db.models import Count, Exists, OuterRef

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


def same_recipe(a, b, line):
    """The recipe two parts share on a line ("" when either isn't known or they differ): the next MO needs only a
    short changeover."""
    ra, rb = recipe_for(a, line)[0] if a else "", recipe_for(b, line)[0] if b else ""
    return ra if ra and rb and ra.strip().upper() == rb.strip().upper() else ""


def part_for_recipe(recipe, line):
    """The filter a recipe loaded in the machine is for, when no MO says: (part, how) or ("", "").
    "named": the recipe is the filter's own part number (an AQ number, or one the 3D library or the specs know);
    "set": a filter whose Recipe in the 3D filter builder's info sheet is this one;
    "learned": the filter of the last MO run on this line that had this recipe loaded."""
    from plant.models import MO, FilterModel3D, PartSpec
    from quality.viewer import find
    rx = str(recipe or "").strip()
    if not rx:
        return "", ""
    up = rx.upper()
    x = find(up)
    if x:
        return (x.part or up).upper(), "named"
    if PartSpec.objects.filter(key=part_key(up)).exists() or MO.objects.filter(part=up).exists():
        return up, "named"
    for y in FilterModel3D.objects.all().only("part", "data"):
        if str((((y.data or {}).get("info") or {}).get("recipe")) or "").strip().upper() == up and y.part:
            return y.part.upper(), "set"
    ran = PpmReading.objects.filter(line=line, recipe=rx, t__gt=OuterRef("start_time"), t__lte=OuterRef("end_time"))
    run = MoRun.objects.filter(line=line).exclude(item="").filter(Exists(ran)).order_by("-end_time").first()
    if run:
        return run.item.upper(), "learned"
    return "", ""
