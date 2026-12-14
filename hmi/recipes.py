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


def part_for_recipe(rx, line):
    """(part, "part" | "set" | "learned") for the recipe a machine has loaded: the recipe is the filter's own number,
    a filter whose Recipe is set to it, or the filter the line was running the last time it had that recipe."""
    from django.db.models import Q

    from plant.models import FilterModel3D
    from quality.viewer import find
    rx = str(rx or "").strip()
    if not rx:
        return "", ""
    x = find(rx)
    if x:
        return x.part or rx, "part"
    for y in FilterModel3D.objects.only("part", "data"):
        if str(((y.data or {}).get("info") or {}).get("recipe") or "").strip().upper() == rx.upper():
            return y.part, "set"
    seen = PpmReading.objects.filter(line=line, recipe__iexact=rx).order_by("-t").values_list("t", flat=True).first()
    if seen:
        run = (MoRun.objects.filter(line=line, start_time__lte=seen).filter(Q(end_time__gte=seen))
               .order_by("-start_time").first())
        if run and run.item:
            return run.item, "learned"
    return "", ""
