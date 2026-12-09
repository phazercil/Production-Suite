"""Maintenance › Inventory: one part opened (MaintainX style), with its Details and its Usage history."""
from datetime import timedelta

from django.db.models import Sum

from .models import InventoryItem, InventoryMove, PMPart


def detail(item_id, now):
    """{i, stats, goesOn, reserved, pms, moves} for a part, or None."""
    i = InventoryItem.objects.prefetch_related("fit_assets", "reservations__ticket").filter(pk=item_id).first()
    if not i:
        return None
    used = InventoryMove.objects.filter(item=i, kind="used")
    undone = InventoryMove.objects.filter(item=i, kind="undone")

    def used_in(days):
        since = now - timedelta(days=days)
        return (used.filter(t__gte=since).aggregate(n=Sum("qty"))["n"] or 0) - (undone.filter(t__gte=since).aggregate(n=Sum("qty"))["n"] or 0)
    u30, u90, u365 = used_in(30), used_in(90), used_in(365)
    per_day = u90 / 90 if u90 > 0 else None
    last_used = used.order_by("-t").first()
    last_in = InventoryMove.objects.filter(item=i, kind="added").order_by("-t").first()
    stats = {"u30": u30, "u90": u90, "u365": u365, "perMonth": round(u365 / 12, 1) if u365 else 0,
             "daysLeft": int(max(0, i.qty - i.reserved) / per_day) if per_day else None,
             "value": round(i.qty * i.unit_cost, 2) if i.unit_cost is not None and i.qty > 0 else None,
             "lastUsed": last_used.t if last_used else None, "lastIn": last_in.t if last_in else None,
             "free": max(0.0, i.qty - i.reserved)}
    pms = [{"task": b.task, "qty": b.qty} for b in PMPart.objects.filter(item=i, task__active=True).select_related("task", "task__asset")]
    return {"i": i, "stats": stats, "goesOn": i.fits(), "reserved": [r for r in i.reservations.all() if r.status == "reserved"],
            "pms": pms, "moves": list(InventoryMove.objects.filter(item=i).select_related("ticket", "asset").order_by("-t")[:300]),
            "kinds": dict(InventoryMove.KINDS)}
