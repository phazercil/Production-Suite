"""Maintenance › Assets › equipment types. A type ("Mec-Vil Bander") is a tree of template assets kept off the lines
(machine TYPES), with its own meters, PM tasks and spare parts. Each real asset made from it follows its piece of the
type. Push sends the type's settings to every asset that follows it: names, make and model, notes, calibration
interval and range, and the meters, PM tasks (with their parts) and spare parts it has, adding any pieces they lack.
A field an asset was changed on by hand is kept as its own and not pushed, until it's set to follow the type again.
What belongs to the one physical piece is never pushed: tag, serial, install date, calibrations, history, readings."""
from hmi.engine import audit, cmd, need
from hmi.models import PMTask

from .cmms import METER_SKIP, PM_SKIP, _fields, below, copy_tree
from .models import Asset, InventoryItem, Meter, PMPart

TYPES = "Equipment types"   # the "machine" a type's template assets are filed under
SYNC = {"name": "Name", "kind": "Kind", "make": "Make", "model": "Model", "notes": "Notes", "cal_every": "Calibrate every",
        "cal_spec": "Calibration range", "specs": "Information", "issues": "Issue list"}


def top(a):
    while a and a.parent_id:
        a = a.parent
    return a


def types():
    """Every equipment type (its top template asset), by name."""
    return list(Asset.objects.filter(template=True, parent__isnull=True).order_by("name"))


def note_own(a):
    """After an asset that follows a type was edited by hand: the fields now different from the type are its own."""
    if a.follows_id:
        t = a.follows
        a.own = [f for f in SYNC if getattr(a, f) != getattr(t, f)]
        Asset.objects.filter(pk=a.pk).update(own=a.own)


def info(a):
    """What the asset panel shows about the asset's type."""
    if a.template:
        t = top(a)
        ids = below(t.pk)
        n = Asset.objects.filter(follows_id__in=ids, template=False).values("machine").distinct().count()
        return {"template": True, "type": t, "lines": n, "followers": a.followers.filter(template=False).count()}
    if a.follows_id:
        return {"follows": a.follows, "type": top(a.follows), "own": [SYNC[f] for f in a.own if f in SYNC]}
    return {"types": types()} if not a.parent_id or not a.parent.follows_id else {}


def _sync(t, x, ctx):
    """Bring one asset x in line with its type's piece t. Returns how many changes were made."""
    n = 0
    for f in SYNC:
        if f not in (x.own or []) and getattr(x, f) != getattr(t, f):
            setattr(x, f, getattr(t, f))
            n += 1
    if n:
        x.updated, x.updated_by = ctx.now, ctx.by
        x.save()
    meters = {}
    for m in Meter.objects.filter(asset=t):
        mine = Meter.objects.filter(asset=x, name__iexact=m.name).first()
        d = _fields(m, METER_SKIP)
        if mine:
            changed = {k: v for k, v in d.items() if getattr(mine, k) != v}
            if changed:
                Meter.objects.filter(pk=mine.pk).update(**changed)
                n += 1
        else:
            mine = Meter.objects.create(**d, machine=x.machine, asset=x, active=True)
            n += 1
        meters[m.pk] = mine.pk
    for task in PMTask.objects.filter(asset=t).prefetch_related("parts"):
        mine = PMTask.objects.filter(asset=x, title__iexact=task.title).first()
        d = {**_fields(task, PM_SKIP), "meter_id": meters.get(task.meter_id)}
        if mine:
            changed = {k: v for k, v in d.items() if getattr(mine, k) != v}
            if changed:
                PMTask.objects.filter(pk=mine.pk).update(**changed, updated_by=ctx.by)
                n += 1
        else:
            mine = PMTask.objects.create(**d, machine=x.machine, asset=x, created=ctx.now, meter_at=0 if task.meter_id else None,
                                         updated_by=ctx.by, active=True)
            n += 1
        want = sorted((b.item_id, b.qty) for b in task.parts.all())
        if sorted(mine.parts.values_list("item_id", "qty")) != want:
            mine.parts.all().delete()
            PMPart.objects.bulk_create([PMPart(task=mine, item_id=i, qty=q) for i, q in want])
            n += 1
    for item in InventoryItem.objects.filter(fit_assets=t).exclude(fit_assets=x):
        item.fit_assets.add(x)
        n += 1
    return n


def push(type_top, ctx):
    """Push a type to every asset following it, adding the pieces they lack. (assets brought in line, pieces added)"""
    synced = added = 0
    pieces = sorted(Asset.objects.filter(pk__in=below(type_top.pk), retired__isnull=True), key=lambda a: len(below(a.pk)) * -1)
    for t in pieces:
        for x in Asset.objects.filter(follows=t, template=False, retired__isnull=True):
            if _sync(t, x, ctx):
                synced += 1
            for kid in Asset.objects.filter(parent=t, retired__isnull=True):   # a piece the type has and this one lacks
                if not Asset.objects.filter(parent=x, follows=kid).exists():
                    plan, *_ = copy_tree(kid, x.machine, x, ctx)
                    added += len(plan)
    return synced, added


@cmd("typeFrom", "assets.edit")
def type_from(p, ctx):
    """Make an equipment type from an asset on a line: a copy of it (and what's under it, its meters, PM tasks and
    spare parts) kept as the type, and the asset (with what's under it) set to follow it."""
    a = Asset.objects.filter(pk=p.get("id") or 0, template=False).first()
    need(a, "That asset is no longer on file.")
    need(not a.follows_id, f"{a.name} already follows an equipment type.")
    name = str(p.get("name") or "").strip()[:120] or " ".join(x for x in (a.make, a.model, a.name) if x)[:120]
    need(not Asset.objects.filter(template=True, parent__isnull=True, name__iexact=name).exists(),
         f"There's already an equipment type called {name}. Give this one another name.")
    plan, new_id, *_ = copy_tree(a, TYPES, None, ctx, as_template=True)
    Asset.objects.filter(pk=new_id[a.pk]).update(name=name)
    for old, new in new_id.items():
        Asset.objects.filter(pk=old).update(follows_id=new, own=[])
    Asset.objects.filter(pk=a.pk).update(own=["name"] if name != a.name else [])
    audit(ctx, f"Assets: equipment type {name} made from {a.path()} ({a.machine})")
    return {"msg": f"Equipment type {name} made, with {len(plan)} piece{'s' if len(plan) != 1 else ''}. {a.name} on {a.machine} follows it. "
                   "Link the others like it, or use Copy to… from the type for a new line.", "data": {"id": new_id[a.pk]}}


@cmd("typeLink", "assets.edit")
def type_link(p, ctx):
    """Link an asset already on a line (and what's under it, matched by name) to an equipment type. Nothing on it
    changes: whatever differs from the type is kept as its own until it's set to follow the type."""
    a = Asset.objects.filter(pk=p.get("id") or 0, template=False).first()
    t = Asset.objects.filter(pk=p.get("type") or 0, template=True, parent__isnull=True).first()
    need(a, "That asset is no longer on file.")
    need(t, "Pick the equipment type.")
    linked, unmatched = 0, []

    def link(x, piece):
        nonlocal linked
        x.follows = piece
        x.save(update_fields=["follows"])
        note_own(x)
        linked += 1
        kids = {k.name.strip().lower(): k for k in Asset.objects.filter(parent=piece, retired__isnull=True)}
        for c in Asset.objects.filter(parent=x, retired__isnull=True):
            k = kids.get(c.name.strip().lower())
            if k:
                link(c, k)
            else:
                unmatched.append(c.name)
    link(a, t)
    audit(ctx, f"Assets: {a.path()} ({a.machine}) linked to equipment type {t.name}")
    return {"msg": f"{a.name} linked to {t.name}: {linked} piece{'s' if linked != 1 else ''}."
            + (f" Not in the type, left as they are: {', '.join(unmatched[:6])}." if unmatched else "")
            + " Push from the type to give it the type's settings, or Follow the type on each one."}


@cmd("typePush", "assets.edit")
def type_push(p, ctx):
    """Push an equipment type to every asset that follows it."""
    a = Asset.objects.filter(pk=p.get("id") or 0, template=True).first()
    need(a, "That equipment type is no longer on file.")
    t = top(a)
    synced, added = push(t, ctx)
    audit(ctx, f"Assets: pushed equipment type {t.name}: {synced} brought in line, {added} added")
    return {"msg": f"{t.name} pushed: {synced} asset{'s' if synced != 1 else ''} brought in line"
                   + (f", {added} piece{'s' if added != 1 else ''} added" if added else "") + ". Fields kept as their own were left alone."}


@cmd("typeFollow", "assets.edit")
def type_follow(p, ctx):
    """An asset that follows a type: drop the fields it kept as its own and take the type's again."""
    a = Asset.objects.filter(pk=p.get("id") or 0, follows__isnull=False).first()
    need(a, "That asset doesn't follow an equipment type.")
    a.own = []
    a.save(update_fields=["own"])
    _sync(a.follows, a, ctx)
    audit(ctx, f"Assets: {a.path()} ({a.machine}) follows its equipment type again")
    return {"msg": f"{a.name} follows {top(a.follows).name} again."}


@cmd("typeUnlink", "assets.edit")
def type_unlink(p, ctx):
    """Stop an asset (and what's under it) following its equipment type. Nothing on it changes."""
    a = Asset.objects.filter(pk=p.get("id") or 0, follows__isnull=False).first()
    need(a, "That asset doesn't follow an equipment type.")
    n = Asset.objects.filter(pk__in=below(a.pk)).update(follows=None, own=[])
    audit(ctx, f"Assets: {a.path()} ({a.machine}) no longer follows its equipment type")
    return {"msg": f"{a.name} no longer follows its type ({n} piece{'s' if n != 1 else ''})."}
