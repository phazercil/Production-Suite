"""Parts readiness: for a PM (or a PM's work order), is every part it needs in stock? Each part: Available, Short (some,
not enough) or Out of stock, counting what's on hand less what other work orders have reserved. "2 of 3 ready", so a
planner sees the missing part before scheduling the downtime."""
from django.db.models import Sum

from .models import PMPart, Reservation

STATES = {"ok": ("ok", "Available"), "short": ("warn", "Short"), "out": ("bad", "Out of stock")}


def _reserved(exclude_ticket=None):
    qs = Reservation.objects.filter(status="reserved")
    if exclude_ticket:
        qs = qs.exclude(ticket_id=exclude_ticket)   # its own reservation is for it: still available to it
    return {r["item_id"]: r["n"] or 0 for r in qs.values("item_id").annotate(n=Sum("qty"))}


def check(parts, reserved):
    """parts: [(item, qty needed)] → {rows, ready, total, pct, all} (None with no parts)."""
    rows = []
    for item, need in parts:
        have = max(0.0, (item.qty or 0) - reserved.get(item.pk, 0))
        state = "ok" if have >= need else "short" if have > 0 else "out"
        rows.append({"item": item, "need": need, "have": have, "state": state, "pill": STATES[state][0], "label": STATES[state][1]})
    if not rows:
        return None
    ready = sum(1 for r in rows if r["state"] == "ok")
    return {"rows": rows, "ready": ready, "total": len(rows), "pct": round(100 * ready / len(rows)), "all": ready == len(rows)}


def for_tasks(tasks):
    """{task id: readiness} for PM tasks, in a few queries."""
    reserved, by_task = _reserved(), {}
    for b in PMPart.objects.filter(task__in=tasks).select_related("item"):
        by_task.setdefault(b.task_id, []).append((b.item, b.qty))
    return {tid: check(parts, reserved) for tid, parts in by_task.items()}


def for_ticket(t):
    """A PM work order's parts readiness (None when it isn't a PM, has no parts, or they're already used or closed)."""
    if not t.pm_id or t.pm_parts_used or t.status in ("Closed", "Cancelled"):
        return None
    return check([(b.item, b.qty) for b in PMPart.objects.filter(task_id=t.pm_id).select_related("item")], _reserved(t.pk))
