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
