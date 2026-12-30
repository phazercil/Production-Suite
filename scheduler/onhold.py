"""S2K lowered what an order still has open: it comes off the rest that's on hold (the owner's rule, Dec 29 2026).

S2K's quantity for a stage's MO is what it still has open. When that is less than what the suite has left to make for the stage
(its quantity less what's made), the difference comes off the order's quantity. Part 1 of a split keeps its quantity, so the rest on
hold shrinks by it. A cut as big as what's on hold, or bigger, ends the split: part 1 makes what's left. A higher quantity from S2K changes
nothing: it lags what the machines have made. Only stages with a rest on hold; everything else keeps its quantity.
Every cut is in the audit log and told to the planner."""
from plant.models import MO

from . import changes
from .models import Job


def follow_s2k(ctx):
    """Run after each S2K pull. Returns how many stages were cut."""
    from hmi import engine
    from plant.models import STAGES

    from .engine import _stage_total, compute, load_world
    from .views import on_hold
    if not Job.objects.filter(part=1).exclude(split_mode__in=("", "operator")).exists():
        return 0
    world = load_world()
    n = 0
    for h in on_hold(world, compute(world)):
        mo, st = world["mos"][h["moId"]], h["op"]
        s2k = (mo.get("stageMos") or {}).get(st) or {}
        if s2k.get("left") is None or s2k.get("closed"):
            continue
        j = Job.objects.select_for_update().get(mo_id=h["moId"], op=st, part=1)
        left = _stage_total(mo, st) - (float(j.wip_qty or 0) if st != "s1" else 0)
        cut = int(left - s2k["left"])
        if cut <= 0:
            continue
        order = MO.objects.select_for_update().get(pk=h["moId"])
        own = order if order.stage == st else order.stage_mos.filter(stage=st).first()
        if order.stage_qty and st in order.stage_qty:
            order.stage_qty = {**order.stage_qty, st: max(0, int(order.stage_qty[st]) - cut)}
        if st == "s1" or not order.stage_qty:
            order.qty = max(0, order.qty - cut)
        order.save(update_fields=["qty", "stage_qty"])
        if own and own.pk != order.pk:   # the stage's own MO too, so grouping the order again keeps it (mofamily.refresh_order)
            own.qty = max(0, own.qty - cut)
            own.save(update_fields=["qty"])
        gone = cut >= h["left"]
        if gone:
            with changes.recording(by=ctx.by, via="s2k", why="S2K's quantity is down to what part 1 makes"):
                j.split_mode, j.split_at, j.split_qty, j.split_base = "", None, None, None
                j.save(update_fields=["split_mode", "split_at", "split_qty", "split_base"])
        said = (f"S2K has {int(s2k['left']):,} open for MO {order.s2k_number} ({order.asked}, {dict(STAGES)[st]}), {cut:,} fewer than planned. "
                + (f"The {h['left']:,} on hold are gone and the split with them." if gone else f"They came off what's on hold: {h['left'] - cut:,} left there."))
        engine.audit(ctx, said)
        engine.notify(said, "planner")
        n += 1
    return n
