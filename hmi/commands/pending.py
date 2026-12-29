"""Pending MOs: a placeholder the planner puts on the Scheduler while S2K hasn't sent the real MO yet (S2K only
updates overnight). When the nightly import brings an MO for the same part, the Scheduler asks whether to merge:
the counts, runs, shift logs and the board slot move to the real MO, and the placeholder is removed."""
from hmi.commands.changeover import move_records
from hmi.engine import audit, cmd, need, notify, refresh_schedule, settings_obj, to_number, valid_date
from hmi.models import ShiftRun
from plant.models import MO, part_key
from plant.mofamily import pick_by_name
from plant.util import Catalog, default_ops

PREFIX = "PEND-"


def next_number():
    used = {m for m in MO.objects.filter(number__startswith=PREFIX).values_list("number", flat=True)}
    n = 1
    while f"{PREFIX}{n}" in used:
        n += 1
    return f"{PREFIX}{n}"


def _skipped():
    return settings_obj().config.get("pendingSkip") or {}


def matches():
    """[{pending: MO, mos: [MO, ...]}]: each open Pending MO with the open S2K orders for the same part that came in
    after it was made, less the ones the planner said aren't it."""
    pend = list(MO.objects.filter(source="pending", status="OPEN"))
    if not pend:
        return []
    skip = _skipped()
    orders = [m for m in MO.objects.filter(status="OPEN", parent__isnull=True).exclude(source__in=("pending", "floor", "demo", "manual"))]
    out = []
    for p in pend:
        mos = [m for m in orders if part_key(m.asked) == part_key(p.asked) and m.added >= p.added and m.pk not in skip.get(str(p.pk), [])]
        if mos:
            out.append({"pending": p, "mos": sorted(mos, key=lambda m: m.number)})
    return out


def matches_json():
    return [{"id": x["pending"].pk, "number": x["pending"].number, "part": x["pending"].part, "qty": x["pending"].qty,
             "made": x["pending"].produced, "mos": [{"id": m.pk, "number": m.floor_number, "part": m.part, "qty": m.qty,
                                                     "due": m.due.isoformat() if m.due else None} for m in x["mos"]]}
            for x in matches()]


def tell_planner():
    """After an S2K import: one message per Pending MO that has a match now."""
    for x in matches():
        p, mos = x["pending"], x["mos"]
        notify(f"S2K sent MO {', '.join(m.floor_number for m in mos)} for {p.part}: review it and merge Pending MO {p.number} into it"
               " (Scheduler › Orders).", "planner")


@cmd("moPendingAdd", "schedule.edit")
def pending_add(p, ctx):
    part = str(p.get("part") or "").strip()
    qty = to_number(p.get("qty"))
    need(part and len(part) <= 40, "Enter the part number (up to 40 characters).")
    need(qty and qty >= 1, "Enter how many to make.")
    item = (Catalog().matches(part) or [None])[0]
    m = MO.objects.create(number=next_number(), part=part, qty=int(qty), ops=default_ops(item), source="pending",
                          due=valid_date(str(p.get("due") or "")[:10] or None), rolls_plan=to_number(p.get("rollsPlan")))
    pick_by_name(m)
    audit(ctx, f"Created Pending MO {m.number} for {part} × {int(qty):,}")
    refresh_schedule("a Pending MO added")
    return {"msg": f"Pending MO {m.number} added. Schedule it like any order; when S2K sends the real MO, you'll be asked to merge.",
            "id": m.pk, "number": m.number, "matched": bool(item)}


@cmd("moPendingMerge", "schedule.edit")
def pending_merge(p, ctx):
    """Merge a Pending MO into the S2K MO: its counts and records move, the S2K MO takes its place on the board and
    the line queue (the planner's placement wins), and the Pending MO is removed."""
    from scheduler.models import Job
    f = MO.objects.select_for_update().filter(pk=to_number(p.get("id")) or 0, source="pending").first()
    need(f, "That Pending MO isn't on file any more. Reload the page.")
    m = MO.objects.select_for_update().filter(pk=to_number(p.get("mo")) or 0, status="OPEN").exclude(source="pending").first()
    need(m, "That S2K MO isn't open any more. Reload the page.")
    need(part_key(m.asked) == part_key(f.asked), f"MO {m.floor_number} is for {m.asked}, not {f.asked}.")
    if f.ordered_part and not m.ordered_part:   # the filter picked for the Pending MO goes with it
        m.ordered_part, m.part = m.asked, (m.part[0] if part_key(m.part) != m.part.strip().upper() else "") + part_key(f.part)
        m.save(update_fields=["part", "ordered_part"])
    need(not ShiftRun.objects.filter(active=True, mo=m).exclude(mo=f).exists(),
         f"MO {m.floor_number} is already running on a line. Merge once that run ends.")
    made = f.produced
    lines = move_records(f, m, ctx)
    if Job.objects.filter(mo=f).exists():
        Job.objects.filter(mo=m).delete()
        Job.objects.filter(mo=f).update(mo=m)
        for fld in ("line", "seq", "plan_start", "plan_end", "plan_co"):
            setattr(m, fld, getattr(f, fld))
    m.ops = {k: bool((m.ops or {}).get(k) or (f.ops or {}).get(k)) for k in {*(m.ops or {}), *(f.ops or {})}}
    m.hot = m.hot or f.hot
    m.rolls_plan = m.rolls_plan if m.rolls_plan is not None else f.rolls_plan
    m.item_uid = m.item_uid or f.item_uid
    m.pleats = m.pleats if m.pleats is not None else f.pleats
    m.save()
    f.delete()
    st = settings_obj()
    st.config["pendingSkip"] = {k: v for k, v in (st.config.get("pendingSkip") or {}).items() if k != str(f.pk)}
    st.save()
    audit(ctx, f"Merged Pending MO {f.number} into MO {m.floor_number} ({m.part}): {made:,} made moved to it"
               + (f"; {', '.join(lines)} runs it from here" if lines else ""))
    refresh_schedule("a Pending MO merged")
    return {"msg": f"Pending MO {f.number} is MO {m.floor_number} now" + (f": {made:,} made moved to it" if made else "") + "."}


@cmd("moPendingSkip", "schedule.edit")
def pending_skip(p, ctx):
    """Not this one: the S2K MO isn't offered for that Pending MO again."""
    f = MO.objects.filter(pk=to_number(p.get("id")) or 0, source="pending").first()
    need(f, "That Pending MO isn't on file any more. Reload the page.")
    mid = int(to_number(p.get("mo")) or 0)
    st = settings_obj()
    skip = st.config.get("pendingSkip") or {}
    skip[str(f.pk)] = sorted({*skip.get(str(f.pk), []), mid})
    st.config["pendingSkip"] = skip
    st.save()
    audit(ctx, f"Pending MO {f.number}: MO id {mid} is not it")
    return {"msg": "Got it. That MO won't be offered for this Pending MO again."}
