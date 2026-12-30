"""Records from before a date, kept but left out (Supervisor › Rules › Old records): a plant that went live partway through has records from
trying things out that would spoil its totals and averages. Nothing is deleted or changed: clearing the date brings them back.
Lists, totals and averages start at since(a). Looking one record up (a log by its address, an MO, roll or pallet in Quality › Trace) still
finds it, and an order's own made count isn't touched."""
from datetime import date, datetime

from django.utils import timezone


def day():
    """The first day that's shown, or None (everything is)."""
    from .models import PlantSettings
    try:
        return date.fromisoformat(str(PlantSettings.load().config.get("hideBefore") or ""))
    except ValueError:
        return None


def since(a):
    """The later of `a` and the start of the first day that's shown (plant time)."""
    d = day()
    return max(a, timezone.make_aware(datetime(d.year, d.month, d.day))) if d else a


def clip(per):
    """A report's period without the days that are hidden (one that's all hidden is empty)."""
    a = min(since(per["start"]), per["end"])
    if a == per["start"]:
        return per
    return {**per, "start": a, "children": [(k, label, max(s, a), e) for k, label, s, e in per["children"] if e > a], "hidden": day()}
