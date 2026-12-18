"""Maintenance as a work-order system (CMMS): assets and their history, work orders (assigned, due, hours, labor,
cost, failure code / cause / remedy, checklist), meters, calibration, spare-part reservations, maintenance windows
the Scheduler plans around, and corrective actions for failures that keep coming back.

Commands are registered with the engine (checked, logged and rolled back like every other); the read side
(costs, downtime, workload, suggestions, by-asset figures) is used by maintenance/views.py.
"""
from datetime import datetime, time as dtime, timedelta

from django.db.models import Q
from django.utils import timezone

from hmi.engine import Need, audit, cmd, event, need, notify, rules
from hmi.models import Downtime, Ticket, TicketNote
from plant.models import Machine
from plant.util import local, strf

from .actions import _num, machines
from .models import (Asset, AssetEvent, Calibration, InventoryItem, InventoryMove, MaintWindow, Meter, MeterReading, Reservation,
                     TicketLabor)

CA_COUNT = 3     # the same failure this many times …
CA_DAYS = 90     # … in this many days on one machine: suggest a corrective action


def _ticket(p, lock=True):
    qs = Ticket.objects.select_for_update() if lock else Ticket.objects
    t = qs.filter(pk=p.get("id") or p.get("ticket") or 0).first()
    need(t, "That request is no longer on file.")
    return t


def _date(v, what):
    s = str(v or "").strip()
    if not s:
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        need(False, f"{what}: pick a date.")


def _aware(v, what):
    s = str(v or "").strip()
    need(s, f"{what}: pick a date and time.")
    try:
        d = datetime.strptime(s[:16], "%Y-%m-%dT%H:%M")
    except ValueError:
        need(False, f"{what}: pick a date and time.")
    return timezone.make_aware(d)


def failure_key(t):
    """What a failure is, for spotting repeats: its failure code, else the request's issue type."""
    return (t.failure or t.type or "").strip()


# ------------------------------------------------------------------ work orders
@cmd("woSet", "maint.plan")
def wo_set(p, ctx):
    """A request's work-order details: who it's assigned to, when it's due, estimated hours, the asset, failure
    code / cause / remedy and outside costs. Only the fields sent are changed."""
    t = _ticket(p)
    changed = []
    if "assigned" in p:
        who = str(p.get("assigned") or "").strip()[:120]
        if who != t.assigned:
            t.assigned = who
            changed.append(f"assigned to {who}" if who else "unassigned")
            if who:
                notify(f"Maintenance request #{t.id} ({t.machine} · {t.type}) is assigned to {who}", "maint", lines=[t.machine], go="maintenance")
    if "due" in p:
        t.due = _date(p.get("due"), "Due")
        changed.append(f"due {strf(t.due, '%b %-d')}" if t.due else "no due date")
    if "est_hours" in p:
        v = str(p.get("est_hours") or "").strip()
        t.est_hours = _num(v, "estimated hours") if v else None
    if "asset" in p:
        a = str(p.get("asset") or "")
        t.asset = Asset.objects.filter(pk=a).first() if a.isdigit() else None
        need(not a or t.asset, "That asset is no longer on file.")
    for f in ("failure", "cause", "remedy"):
        if f in p:
            setattr(t, f, str(p.get(f) or "").strip()[:80])
    if "outside_cost" in p:
        v = str(p.get("outside_cost") or "").strip()
        t.outside_cost = _num(v, "outside cost", allow_zero=True) if v else None
    t.updated, t.updated_by = ctx.now, ctx.by
    t.save()
    if changed:
        TicketNote.objects.create(ticket=t, t=ctx.now, by=ctx.by, kind="note", text="Work order: " + ", ".join(changed))
    audit(ctx, f"Maintenance request #{t.id}: work order saved" + (f" ({', '.join(changed)})" if changed else ""))
    return {"msg": "Work order saved."}


@cmd("woCheck", "tickets.work")
def wo_check(p, ctx):
    """Tick (or untick) a checklist step on a request."""
    t = _ticket(p)
    try:
        i = int(p.get("i"))
    except (TypeError, ValueError):
        i = -1
    cl = list(t.checklist or [])
    need(0 <= i < len(cl), "That step is no longer on the checklist.")
    kind, extra = cl[i].get("kind", "check"), {}
    if kind == "passfail":   # a procedure's pass / fail step: the result is the tick
        res = str(p.get("result") or "")
        need(res in ("pass", "fail", ""), "Pick Pass or Fail.")
        done, extra = bool(res), {"result": res}
    elif kind == "reading":   # a reading typed in (blank clears it)
        raw = str(p.get("value") or "").strip()
        done = bool(raw)
        if done:
            v = _num(raw, "reading", allow_zero=True) if not raw.startswith("-") else -_num(raw[1:], "reading", allow_zero=True)
            extra = {"value": round(v, 4)}
        else:
            extra = {"value": None}
    else:
        done = str(p.get("done") or "") in ("1", "true", "on")
    cl[i] = {**cl[i], **extra, "done": done, "by": ctx.by if done else "", "t": ctx.now.isoformat() if done else ""}
    t.checklist = cl
    t.save(update_fields=["checklist"])
    what = {"pass": "Passed: ", "fail": "Failed: "}.get(extra.get("result"), "Done: " if done else "Not done: ")
    return {"msg": what + cl[i]["text"] + (f" ({extra['value']:g} {cl[i].get('unit', '')})".replace(" )", ")") if extra.get("value") is not None else "")}


@cmd("laborAdd", "tickets.work")
def labor_add(p, ctx):
    t = _ticket(p, lock=False)
    who = str(p.get("who") or ctx.by).strip()[:120]
    need(who, "Who did the work?")
    h = _num(p.get("hours"), "hours")
    need(h <= 24, "Hours: 24 at most for one entry.")
    day = _date(p.get("day"), "Day") or local(ctx.now).date()
    need(day <= local(ctx.now).date(), "The day can't be in the future.")
    TicketLabor.objects.create(ticket=t, who=who, hours=h, day=day, note=str(p.get("note") or "").strip()[:200], t=ctx.now, by=ctx.by)
    audit(ctx, f"Maintenance request #{t.id}: {h:g} h by {who} on {day}")
    return {"msg": f"{h:g} h by {who} recorded."}


@cmd("laborDelete", "tickets.work")
def labor_delete(p, ctx):
    x = TicketLabor.objects.filter(pk=p.get("id") or 0).first()
    need(x, "That entry is no longer on file.")
    audit(ctx, f"Maintenance request #{x.ticket_id}: removed {x.hours:g} h by {x.who} on {x.day}")
    x.delete()
    return {"msg": "Hours removed."}


# ------------------------------------------------------------------ reservations
@cmd("reserve", "tickets.work")
def reserve(p, ctx):
    """Set parts aside for a request: what's free (on hand less reserved) goes down; on hand doesn't, until used."""
    t = _ticket(p, lock=False)
    need(t.status != "Closed", "That request is completed.")
    it = InventoryItem.objects.select_for_update().filter(pk=p.get("item") or 0, active=True).first()
    need(it, "Pick the item.")
    n = _num(p.get("qty"), "quantity")
    free = it.qty - sum(r.qty for r in Reservation.objects.filter(item=it, status="reserved"))
    need(n <= free + 1e-9, f"Only {max(free, 0):g} {it.unit} of {it.name} free ({it.qty:g} on hand, the rest reserved).")
    Reservation.objects.create(item=it, ticket=t, qty=n, t=ctx.now, by=ctx.by)
    TicketNote.objects.create(ticket=t, t=ctx.now, by=ctx.by, kind="note", text=f"Reserved {n:g} × {it.name}")
    audit(ctx, f"Inventory: reserved {n:g} × {it} for request #{t.id}")
    return {"msg": f"{n:g} × {it.name} reserved."}


@cmd("reserveRelease", "tickets.work")
def reserve_release(p, ctx):
    r = Reservation.objects.select_for_update().filter(pk=p.get("id") or 0, status="reserved").first()
    need(r, "That reservation is no longer open.")
    r.status = "released"
    r.save(update_fields=["status"])
    audit(ctx, f"Inventory: released {r.qty:g} × {r.item} (request #{r.ticket_id})")
    return {"msg": "Reservation released."}


def reserve_pm_parts(ticket, task, now, by):
    """A PM request opened: its parts list is reserved for it (as much as is free)."""
    from .models import PMPart
    for b in PMPart.objects.filter(task=task).select_related("item"):
        it = b.item
        free = it.qty - sum(r.qty for r in Reservation.objects.filter(item=it, status="reserved"))
        n = min(b.qty, max(free, 0))
        if n > 0:
            Reservation.objects.create(item=it, ticket=ticket, qty=n, t=now, by=str(by)[:120])


def used_reserved(ticket, item, n):
    """Parts used on a request: its reservation of that item is used up by as much."""
    for r in Reservation.objects.select_for_update().filter(ticket=ticket, item=item, status="reserved").order_by("t"):
        if n <= 0:
            break
        if r.qty <= n + 1e-9:
            n -= r.qty
            r.status = "used"
            r.save(update_fields=["status"])
        else:
            Reservation.objects.filter(pk=r.pk).update(qty=round(r.qty - n, 3))
            Reservation.objects.create(item=item, ticket=ticket, qty=n, status="used", t=r.t, by=r.by)
            n = 0


def on_completed(t, ctx):
    """A request was completed: what's still reserved for it goes back to free; its asset's history notes it."""
    Reservation.objects.filter(ticket=t, status="reserved").update(status="released")
    if t.asset_id:
        AssetEvent.objects.create(asset_id=t.asset_id, kind="note", ticket=t, t=ctx.now, by=ctx.by,
                                  text=f"Request #{t.id} completed: {t.type}" + (f" · {t.failure}" if t.failure else "")
                                  + (f" · cause: {t.cause}" if t.cause else "") + (f" · fix: {t.remedy}" if t.remedy else ""))


def completion_problem(t):
    """Why a request can't be completed yet (None: it can)."""
    left = [c["text"] for c in (t.checklist or []) if not c.get("done")]
    if left:
        return f"Tick off the checklist first ({len(left)} step{'s' if len(left) > 1 else ''} left: {left[0]}{'…' if len(left) > 1 else ''})."
    if not t.pm_id and not t.corrective and int(rules().get("failRequired", 0) or 0) and not t.failure:
        return "Pick the failure code (what failed) before completing it."
    return None


# ------------------------------------------------------------------ assets, meters, calibration
def below(pk):
    """An asset's id and the ids of everything under it."""
    ids, todo = set(), [pk]
    while todo:
        x = todo.pop()
        if x in ids:
            continue
        ids.add(x)
        todo += list(Asset.objects.filter(parent_id=x).values_list("pk", flat=True))
    return ids


def asset_problems(p, a=None):
    """What's wrong with an asset's form, by field ({} when it can be saved), with the asset it goes under and its
    machine. The rules are here, on the server: the form itself decides nothing."""
    e = {}
    if not str(p.get("name") or "").strip():
        e["name"] = "Name the asset."
    pid = str(p.get("parent") or "")
    par = Asset.objects.filter(pk=pid).first() if pid.isdigit() else None
    machine = str(p.get("machine") or "").strip()[:60]
    if pid and not par:
        e["parent"] = "That asset is no longer on file. Pick another one to put this under."
    elif par and a and a.pk and par.pk == a.pk:
        e["parent"] = "An asset can't be under itself."
    elif par and a and a.pk and par.pk in below(a.pk):
        e["parent"] = f"{par.name} is under {a.name}, so {a.name} can't go under it. An asset can't be under itself."
    if par and "parent" not in e:   # under another asset: on that asset's machine, always
        if machine and machine != par.machine:
            e["machine"] = (f"{par.name} is on {par.machine}, and an asset under it has to be on {par.machine} too. "
                            f"Leave the machine as \"same as the asset it's under\", or pick another asset to put this under.")
        machine = par.machine
    elif not machine:
        e["machine"] = "Pick the machine or equipment it belongs to."
    elif machine not in machines() and not (a and machine == a.machine):
        e["machine"] = "Pick the machine or equipment from the list."
    tag = str(p.get("tag") or "").strip()[:40]
    if tag and not (a and a.pk and tag.lower() == a.tag.lower()):   # a tag it already had is left alone
        dup = Asset.objects.filter(tag__iexact=tag).exclude(pk=a.pk if a else None).first()
        if dup:
            e["tag"] = f"Tag {tag} is already on {dup.path()} ({dup.machine}). A tag belongs to one asset."
    for f, what in (("installed", "Installed"), ("retired", "Retired")):
        try:
            d = _date(p.get(f), what)
            if d and f == "retired" and d > timezone.localdate():
                e[f] = "The retirement date can't be in the future."
        except Need as x:
            e[f] = str(x)
    ce = str(p.get("cal_every") or "").strip()
    if ce:
        try:
            if int(_num(ce, "calibration interval (days)")) < 1:
                raise Need("Calibrate every: a whole number of days, 1 or more.")
        except Need as x:
            e["cal_every"] = str(x)
    return e, par, machine


# Assets › Information: the ratings and details kept on hand for a piece of equipment (and any others typed in)
SPECS = ["Air flow (CFM)", "Air pressure (psi)", "Power (watts)", "Current (amps)", "Voltage (volts)", "Phase", "Frequency (Hz)",
         "Power supply", "Motor (HP)", "Breaker / fuse", "Air fitting / line size", "Lubricant", "Weight", "Dimensions", "Manual / documents"]
EXTRA_ROWS = 3


def spec_rows(specs):
    """The Information rows for the form: the standard ones, the asset's own others, and a few blank ones to add."""
    specs = specs or {}
    std = [{"i": i, "label": l, "value": specs.get(l, "")} for i, l in enumerate(SPECS)]
    extra = [{"label": k, "value": v} for k, v in specs.items() if k not in SPECS]
    return std, extra + [{"label": "", "value": ""}] * EXTRA_ROWS


def read_specs(post):
    """The Information typed on the form, as {label: value}; blank ones left out."""
    out = {}
    for i, label in enumerate(SPECS):
        v = str(post.get(f"spec_{i}") or "").strip()[:200]
        if v:
            out[label] = v
    for k, v in zip(post.getlist("xlabel"), post.getlist("xvalue")):
        k, v = str(k or "").strip()[:60], str(v or "").strip()[:200]
        if k and v:
            out[k] = v
    return out


def read_issues(text):
    """An asset's issue list, one per line (no repeats, at most 40)."""
    return list(dict.fromkeys(x.strip()[:80] for x in str(text or "").splitlines() if x.strip()))[:40]


def issues_for(a, fallback):
    """The issues a request for this asset can pick: its own list, else the nearest one above it, else the plant's."""
    while a:
        if a.issues:
            return list(a.issues) + ([] if "Other" in a.issues else ["Other"])
        a = a.parent
    return list(fallback)


@cmd("assetSave", "assets.edit")
def asset_save(p, ctx):
    pk = str(p.get("id") or "")
    a = Asset.objects.filter(pk=pk).first() if pk.isdigit() else None
    need(a or not pk, "That asset is no longer on file.")
    errors, parent, machine = asset_problems(p, a)
    need(not errors, next(iter(errors.values()), ""))
    new = a is None
    a = a or Asset()
    was, was_machine = (None if new else a.state), a.machine
    a.parent, a.machine, a.name = parent, machine, str(p.get("name")).strip()[:120]
    a.kind = p.get("kind") if p.get("kind") in dict(Asset.KINDS) else "component"
    for f, n in (("tag", 40), ("make", 80), ("model", 80), ("serial", 80), ("cal_spec", 160)):
        setattr(a, f, str(p.get(f) or "").strip()[:n])
    a.notes = str(p.get("notes") or "").strip()[:4000]
    if isinstance(p.get("specs"), dict):   # Information (the form sends it whole)
        a.specs = {str(k)[:60]: str(v)[:200] for k, v in p["specs"].items() if str(k).strip() and str(v).strip()}
    if isinstance(p.get("issues"), list):   # its own issue list
        a.issues = read_issues("\n".join(str(x) for x in p["issues"]))
    a.installed = _date(p.get("installed"), "Installed")
    ce = str(p.get("cal_every") or "").strip()
    a.cal_every = int(_num(ce, "calibration interval (days)")) if ce else None
    if p.get("status") in ("in", "out", "retired"):   # the form's Status: in service, out of service or retired
        a.active = p.get("status") == "in"
        a.retired = (_date(p.get("retired"), "Retired") or a.retired or local(ctx.now).date()) if p.get("status") == "retired" else None
    elif "active" in p:
        a.active = str(p.get("active")) in ("1", "true", "on")
        a.retired = None if a.active else a.retired
    a.updated, a.updated_by = ctx.now, ctx.by
    if new and parent and parent.template:   # added under an equipment type: part of the type (pushed to what follows it)
        a.template = True
    if new:
        from .numbers import number
        number(a)   # no tag given: its in-house number (BAR-M01)
    a.save()
    from .types import note_own
    note_own(a)   # follows a type: what was changed by hand here is now its own
    moved = 0
    if not new and machine != was_machine:   # moved to another machine: what's under it goes with it
        moved = Asset.objects.filter(pk__in=below(a.pk) - {a.pk}).update(machine=machine)
    if new and a.installed:
        AssetEvent.objects.create(asset=a, kind="installed", text=ADDED, t=ctx.now, by=ctx.by)
    if not new and a.state != was and {a.state, was} != {"in", "hold"}:   # in / out of service or retired: on its history
        AssetEvent.objects.create(asset=a, kind="note", t=ctx.now, by=ctx.by,
                                  text={"retired": f"Retired {strf(a.retired, '%b %-d, %Y')}" if a.retired else "", "out": "Taken out of service"}
                                  .get(a.state, "Put back in service"))
    audit(ctx, f"Assets: {'added' if new else 'changed'} {a.path()} ({a.machine})" + (f" · {a.state_label.lower()}" if a.state != was else ""))
    return {"msg": f"{a.name} {'added' if new else 'saved'}." + (f" The {moved} under it moved to {machine} with it." if moved else ""),
            "data": {"id": a.pk}}


# what a copy takes: the description of the equipment, not what belongs to the one physical piece (tag, serial, install
# date, calibrations, history), nor its readings
COPY_SKIP = {"id", "parent", "machine", "tag", "serial", "installed", "active", "retired", "cal_last", "cal_status", "cal_hold",
             "updated", "updated_by", "template", "follows", "own"}
PM_SKIP = {"id", "machine", "asset", "meter", "meter_at", "created", "last_done", "last_by", "updated_by", "active"}
METER_SKIP = {"id", "machine", "asset", "value", "read_at", "read_by", "checked_at", "fault", "active"}


def copy_plan(a):
    """What copying an asset takes: it and everything under it that isn't retired, in tree order (parents first)."""
    out, todo = [], [a]
    while todo:
        x = todo.pop(0)
        out.append(x)
        todo += list(Asset.objects.filter(parent=x, retired__isnull=True).order_by("name", "pk"))
    return out


def _fields(obj, skip):
    return {f.attname: getattr(obj, f.attname) for f in obj._meta.concrete_fields if f.name not in skip and f.attname not in skip}


def copy_tree(a, machine, parent, ctx, meters=True, pm=True, spares=True, as_template=False):
    """Copy a and everything under it (not retired) to machine, under parent (or at the top). With meters, PM tasks
    (and their parts) and spare-part links if asked. A copy of an equipment type's piece (or of an asset that follows
    one) follows that piece; as_template makes the copy part of an equipment type itself (kept off the lines: its PM
    tasks and meters are off, they only come due on the assets that follow it).
    Returns (the assets copied, {old id: new id}, meters, PM tasks, spare parts)."""
    from hmi.models import PMTask
    from .models import PMPart
    plan = copy_plan(a)
    new_id, meter_id = {}, {}
    for x in plan:
        c = Asset(**_fields(x, COPY_SKIP), machine=machine, updated=ctx.now, updated_by=ctx.by, template=as_template)
        c.parent_id = parent.pk if x is a and parent else new_id.get(x.parent_id) if x is not a else None
        if not as_template:
            c.follows_id = x.pk if x.template else x.follows_id
            from .numbers import number
            number(c)   # a copy is another piece of equipment: its own in-house number
        c.save()
        new_id[x.pk] = c.pk
    olds = list(new_id)
    live = {} if a.template else {"active": True}   # a type's own PM tasks and meters are off by design
    n_meters = n_pm = n_spares = 0
    if meters:
        for m in Meter.objects.filter(asset_id__in=olds, **live):
            c = Meter.objects.create(**_fields(m, METER_SKIP), machine=machine, asset_id=new_id[m.asset_id], active=not as_template)
            meter_id[m.pk] = c.pk
            n_meters += 1
    if pm:
        for t in PMTask.objects.filter(asset_id__in=olds, **live).prefetch_related("parts"):
            if t.meter_id and t.meter_id not in meter_id:
                continue   # on a meter that wasn't copied: it would have nothing to count by
            c = PMTask.objects.create(**_fields(t, PM_SKIP), machine=machine, asset_id=new_id[t.asset_id], created=ctx.now,
                                      meter_id=meter_id.get(t.meter_id), meter_at=0 if t.meter_id else None, updated_by=ctx.by,
                                      active=not as_template)
            PMPart.objects.bulk_create([PMPart(task=c, item_id=x.item_id, qty=x.qty) for x in t.parts.all()])
            n_pm += 1
    if spares:
        for item in InventoryItem.objects.filter(fit_assets__in=olds).distinct():
            item.fit_assets.add(*[new_id[i] for i in item.fit_assets.filter(pk__in=olds).values_list("pk", flat=True)])
            n_spares += 1
    return plan, new_id, n_meters, n_pm, n_spares


@cmd("assetNumbers", "assets.edit")
def asset_numbers(p, ctx):
    """Assets › Assign numbers: every asset without a tag gets its in-house number (BAR-M01, BAR-A07, BAR-C112)."""
    from .numbers import line_codes, number
    codes, n = line_codes(), 0
    for a in Asset.objects.filter(template=False, tag="").order_by("machine", "parent_id", "name", "pk"):
        if number(a, codes):
            a.save(update_fields=["tag"])
            n += 1
    audit(ctx, f"Assets: in-house numbers given to {n} asset{'s' if n != 1 else ''}")
    return {"msg": f"{n} asset{'s' if n != 1 else ''} given a number." if n else "Every asset already has a tag."}


@cmd("assetCopy", "assets.edit")
def asset_copy(p, ctx):
    """Copy a machine, assembly or component, with everything under it, to another line (or under an asset there):
    names, types, make and model, notes and calibration interval, and (ticked) their meters, PM tasks with their
    parts, and the spare parts that go on them. Not the tag, serial, install date, calibrations or history: those
    belong to the one piece of equipment."""
    a = Asset.objects.filter(pk=p.get("id") or 0).first()
    need(a, "That asset is no longer on file.")
    where = str(p.get("to") or "")
    parent = None
    if where.startswith("a:"):
        parent = Asset.objects.filter(pk=int(where[2:]) if where[2:].isdigit() else 0, retired__isnull=True, template=False).first()
        need(parent, "Pick where to copy it to.")
        need(parent.pk not in below(a.pk), "It can't go under itself or something under it. Pick another place.")
        machine = parent.machine
    else:
        machine = where[2:] if where.startswith("m:") else ""
        need(machine in machines(), "Pick the line or equipment to copy it to.")
    plan, new_id, n_meters, n_pm, n_spares = copy_tree(a, machine, parent, ctx, p.get("meters"), p.get("pm"), p.get("spares"))
    top = Asset.objects.get(pk=new_id[a.pk])
    extra = [f"{n} {one if n == 1 else many}" for n, one, many in (
        (len(plan) - 1, "asset under it", "assets under it"), (n_meters, "meter", "meters"), (n_pm, "PM task", "PM tasks"),
        (n_spares, "spare part that goes on it", "spare parts that go on it")) if n]
    audit(ctx, f"Assets: copied {a.path()} ({a.machine}) to {top.path()} ({machine})" + (f" with {', '.join(extra)}" if extra else ""))
    return {"msg": f"{a.name} copied to {machine}" + (f", with {', '.join(extra)}" if extra else "") + ". Add its tag and serial number there.",
            "data": {"id": top.pk}}


@cmd("assetCopyPm", "pm.edit")
def asset_copy_pm(p, ctx):
    """Copy only an asset's PM tasks (with their parts) onto another asset that's already there, or onto a line or
    equipment: each a task of its own there, counted from today. A task of the same title already there is left as is."""
    from hmi.commands.floor import pm_copy_to
    from hmi.models import PMTask
    a = Asset.objects.filter(pk=p.get("id") or 0).first()
    need(a, "That asset is no longer on file.")
    tasks = list(PMTask.objects.filter(asset=a, active=True))
    need(tasks, f"{a.name} has no PM tasks to copy.")
    where = str(p.get("to") or "")
    target = None
    if where.startswith("a:"):
        target = Asset.objects.filter(pk=int(where[2:]) if where[2:].isdigit() else 0, retired__isnull=True, template=False).first()
        need(target and target.pk != a.pk, "Pick the asset to copy its PM tasks onto.")
    else:
        need(where.startswith("m:") and where[2:] in machines(), "Pick the asset or line to copy its PM tasks onto.")
    added, skipped = [], []
    for t in tasks:
        ad, sk = pm_copy_to(t, [] if target else [where[2:]], ctx, asset=target)
        added += [f"{t.title}" for _ in ad]
        skipped += [f"{t.title}" for _ in sk]
    dest = f"{target.machine} › {target.path()}" if target else where[2:]
    audit(ctx, f"Assets: copied {len(added)} PM task(s) of {a.path()} ({a.machine}) to {dest}")
    return {"msg": (f"Copied to {dest}: {', '.join(added)}." if added else f"Nothing new to copy to {dest}.")
                   + (f" Already there: {', '.join(skipped)}." if skipped else ""),
            "data": {"id": target.pk if target else a.pk}}


ADDED = "Added to the asset list"   # the event an asset gets by itself when it's added with an install date


def unused(a):
    """What came with an asset (added or copied with it) and was never used, so it goes when the asset is deleted:
    PM tasks never done and never requested, meters never read, and the spare parts listed as going on it."""
    pm = a.pm_tasks.filter(last_done__isnull=True).exclude(pk__in=Ticket.all_objects.filter(pm__isnull=False).values("pm_id"))
    meters = a.meters.filter(readings__isnull=True, read_at__isnull=True)
    return {"pm": list(pm), "meters": list(meters), "spares": a.spares.count()}


def delete_blockers(a):
    """Why an asset can't be deleted: what it has that deleting it would lose or leave pointing at nothing. What was
    never used (unused()) doesn't stop it: it goes with the asset."""
    free = unused(a)
    counts = [(Asset.objects.filter(parent=a).count(), "asset under it", "assets under it"),
              (Ticket.all_objects.filter(asset=a).count(), "maintenance request", "maintenance requests"),
              (a.pm_tasks.count() - len(free["pm"]), "PM task that has been done", "PM tasks that have been done"),
              (InventoryMove.objects.filter(asset=a).count(), "part used on it", "parts used on it"),
              (a.calibrations.count(), "calibration", "calibrations"),
              (a.events.exclude(kind="installed", text=ADDED).count(), "history entry", "history entries"),
              (a.meters.count() - len(free["meters"]), "meter with readings", "meters with readings")]
    return [f"{n} {one if n == 1 else many}" for n, one, many in counts if n]


@cmd("assetDelete", "assets.edit")
def asset_delete(p, ctx):
    """Only for an asset added by mistake: one with nothing under it and no history. Anything else is retired or
    taken out of service instead, so its requests, parts, calibrations and events stay on file."""
    a = Asset.objects.select_for_update().filter(pk=p.get("id") or 0).first()
    need(a, "That asset is no longer on file.")
    why = delete_blockers(a)
    need(not why, f"{a.name} can't be deleted: it has {', '.join(why)}. Nothing was removed. To stop using it and keep its "
                  f"history, set its status to Out of service or Retired (Edit asset).")
    name = f"{a.path()} ({a.machine})"
    free = unused(a)
    gone = [f"{len(free['pm'])} PM task{'s' if len(free['pm']) != 1 else ''} never done" if free["pm"] else "",
            f"{len(free['meters'])} meter{'s' if len(free['meters']) != 1 else ''} never read" if free["meters"] else "",
            f"{free['spares']} spare part{'s' if free['spares'] != 1 else ''} listed for it" if free["spares"] else ""]
    gone = [g for g in gone if g]
    for t in free["pm"]:
        t.delete()   # (its parts list goes with it)
    for m in free["meters"]:
        m.delete()
    a.spares.clear()   # the parts stay in stock; they just aren't listed as going on this asset
    a.events.all().delete()   # only the automatic "Added to the asset list" can be left
    a.delete()
    audit(ctx, f"Assets: deleted {name} (it had no history)" + (f", with {', '.join(gone)}" if gone else ""))
    return {"msg": f"{a.name} deleted" + (f", with {', '.join(gone)}." if gone else ".")}


@cmd("assetEvent", "tickets.work")
def asset_event(p, ctx):
    a = Asset.objects.filter(pk=p.get("asset") or 0).first()
    need(a, "That asset is no longer on file.")
    kind = p.get("kind") if p.get("kind") in dict(AssetEvent.KINDS) else "note"
    text = str(p.get("text") or "").strip()[:2000]
    need(text or kind != "note", "Say what happened.")
    tid = str(p.get("ticket") or "")
    AssetEvent.objects.create(asset=a, kind=kind, text=text, ticket=Ticket.objects.filter(pk=tid).first() if tid.isdigit() else None,
                              t=ctx.now, by=ctx.by)
    if kind == "replaced":
        a.installed = local(ctx.now).date()
        a.save(update_fields=["installed"])
    audit(ctx, f"Assets: {a.path()} · {dict(AssetEvent.KINDS)[kind]}" + (f": {text}" if text else ""))
    return {"msg": f"{a.name}: {dict(AssetEvent.KINDS)[kind].lower()} recorded."}


@cmd("calRecord", "assets.edit")
def cal_record(p, ctx):
    a = Asset.objects.select_for_update().filter(pk=p.get("asset") or 0).first()
    need(a, "That instrument is no longer on file.")
    res = p.get("result")
    need(res in dict(Calibration.RESULTS), "Pick the result: pass, adjusted or fail.")
    day = _date(p.get("day"), "Date") or local(ctx.now).date()
    need(day <= local(ctx.now).date(), "The date can't be in the future.")
    c = Calibration.objects.create(asset=a, day=day, result=res, t=ctx.now, by=ctx.by,
                                   **{f: str(p.get(f) or "").strip()[:200] for f in ("as_found", "as_left", "standard", "cert")},
                                   notes=str(p.get("notes") or "").strip()[:2000])
    if not a.cal_last or day >= a.cal_last:
        # a fail puts it on calibration hold until it passes again. The hold is its own switch: passing lifts it, and
        # never puts back in service an asset that was taken out of service or retired for another reason.
        a.cal_last, a.cal_status, a.cal_hold = day, res, res == "fail"
        a.save(update_fields=["cal_last", "cal_status", "cal_hold"])
    AssetEvent.objects.create(asset=a, kind="note", t=ctx.now, by=ctx.by, text=f"Calibrated {strf(day, '%b %-d, %Y')}: {dict(Calibration.RESULTS)[res]}"
                              + (f" · as found {c.as_found}" if c.as_found else "") + (f" · as left {c.as_left}" if c.as_left else ""))
    if res == "fail":
        notify(f"{a.name} ({a.machine}) failed calibration: it's on calibration hold until it passes again", "maint", go="maintenance")
    audit(ctx, f"Calibration: {a.path()} {res} on {day}")
    still = "" if res == "fail" or a.state == "in" else \
        f" It stays {a.state_label.lower()}: that was set on the asset itself, not by calibration (Assets › Edit asset to change it)."
    return {"msg": f"{a.name}: calibration recorded ({dict(Calibration.RESULTS)[res]})." + still}


@cmd("meterSave", "assets.edit")
def meter_save(p, ctx):
    pk = str(p.get("id") or "")
    m = Meter.objects.filter(pk=pk).first() if pk.isdigit() else None
    need(m or not pk, "That meter is no longer on file.")
    name = str(p.get("name") or "").strip()[:80]
    need(name, "Name the meter (e.g. Knife cycles).")
    machine = str(p.get("machine") or "").strip()[:60]
    need(machine in machines() or (m and machine == m.machine), "Pick the machine or equipment.")
    src = p.get("source") if p.get("source") in dict(Meter.SOURCES) else "manual"
    field = str(p.get("field") or "").strip()[:80]
    need(src == "manual" or (field and Machine.objects.filter(name=machine).exists()), "A meter from the machine's data needs a machine and the field.")
    new = m is None
    m = m or Meter()
    m.name, m.machine, m.source, m.field = name, machine, src, field if src == "field" else ""
    m.unit = str(p.get("unit") or "").strip()[:20] or "cycles"
    a = str(p.get("asset") or "")
    m.asset = Asset.objects.filter(pk=a).first() if a.isdigit() else None
    if "active" in p:
        m.active = str(p.get("active")) in ("1", "true", "on")
    m.save()
    audit(ctx, f"Meters: {'added' if new else 'changed'} {m}")
    return {"msg": f"{m.name} {'added' if new else 'saved'}."}


@cmd("meterRead", "tickets.work")
def meter_read(p, ctx):
    m = Meter.objects.select_for_update().filter(pk=p.get("id") or 0, active=True).first()
    need(m, "That meter is no longer on file.")
    v = _num(p.get("value"), "reading", allow_zero=True)
    need(v >= m.value or str(p.get("reset") or "") in ("1", "on"),
         f"That's below the last reading ({m.value:g}). Tick 'Meter was reset or replaced' if it was.")
    if v < m.value:   # reset: PMs on it count from zero again
        rebase_pms(m, v)
    reset = v < m.value
    m.value, m.read_at, m.read_by = v, ctx.now, ctx.by
    m.save(update_fields=["value", "read_at", "read_by"])
    MeterReading.objects.create(meter=m, value=v, t=ctx.now, by=ctx.by, reset=reset)
    return {"msg": f"{m.name}: {v:g} {m.unit}."}


def rebase_pms(m, v):
    """The meter went down to v (reset or replaced): each PM on it keeps what it had used since it was last done, and
    counts on from the new reading, so it still comes due after the same amount more."""
    from hmi.models import PMTask
    for task in PMTask.objects.filter(meter=m):
        used = max(0.0, m.value - (task.meter_at if task.meter_at is not None else m.value))
        PMTask.objects.filter(pk=task.pk).update(meter_at=v - used)


def meters_from_sample(machine, sample, t):
    """The ticker: meters read from a machine's data, each minute. A field that's missing or isn't a number is never
    taken as zero: the meter keeps its last reading and says what was wrong (Meters & readings)."""
    for m in Meter.objects.filter(machine=machine.name, source="field", active=True).exclude(field=""):
        raw = (sample or {}).get(m.field)
        try:
            v = float(raw)
            if v != v or v in (float("inf"), float("-inf")):
                raise ValueError
        except (TypeError, ValueError):
            fault = "missing" if raw is None else "invalid"
            if m.fault != fault:
                Meter.objects.filter(pk=m.pk).update(fault=fault)
            continue
        if m.fault or not m.checked_at or (t - m.checked_at) >= timedelta(minutes=5):   # seen, at most one write per 5 minutes
            Meter.objects.filter(pk=m.pk).update(fault="", checked_at=t)
        if v != m.value:
            if v < m.value:
                rebase_pms(m, v)   # the machine's counter was reset: its PMs count on from the new reading
            Meter.objects.filter(pk=m.pk).update(value=v, read_at=t, read_by="machine data")
            # an hourly reading is kept, for the rate; and every time the count went down (the counter was reset)
            if v < m.value or not m.read_at or (t - m.read_at) >= timedelta(hours=1):
                MeterReading.objects.create(meter=m, value=v, t=t, by="machine data", reset=v < m.value and m.read_at is not None)


CAL = {"fail": ("failed", "Failed · on calibration hold"), "due": ("offline", "Overdue"), "never": ("warning", "Not calibrated yet"),
       "soon": ("warning", "Due soon"), "ok": ("ok", "Current")}   # state: (badge, words)


def cal_state(a, today):
    """Where an instrument's calibration stands: fail (on hold) | due (overdue) | never | soon (14 days) | ok; None
    when it isn't calibrated. A failed one says so whatever else is true of the asset."""
    if not a.cal_every:
        return "fail" if a.cal_hold else None
    due = a.cal_due
    return "fail" if a.cal_hold or a.cal_status == "fail" else "never" if not a.cal_last else "due" if due and due <= today else \
        "soon" if due and (due - today).days <= 14 else "ok"


def calibration_rows(today):
    out = []
    for a in Asset.objects.filter(cal_every__isnull=False, template=False).order_by("machine", "name"):
        st = cal_state(a, today)
        out.append({"a": a, "due": a.cal_due, "state": st, "badge": CAL[st], "last": a.calibrations.first()})
    order = {"fail": 0, "due": 1, "never": 2, "soon": 3, "ok": 4}
    return sorted(out, key=lambda r: (order[r["state"]], r["due"] or today))


# ------------------------------------------------------------------ maintenance windows
@cmd("windowSave", "maint.plan")
def window_save(p, ctx):
    m = Machine.objects.filter(name=str(p.get("machine") or "")).first()
    need(m, "Pick the machine.")
    a, b = _aware(p.get("start"), "Starts"), _aware(p.get("end"), "Ends")
    need(b > a, "It has to end after it starts.")
    need(b - a <= timedelta(days=14), "A window can be 14 days at most.")
    need(b > ctx.now, "That's already over.")
    tid = str(p.get("ticket") or "")
    t = Ticket.objects.filter(pk=tid).first() if tid.isdigit() else None
    w = MaintWindow.objects.create(machine=m, start=a, end=b, ticket=t, note=str(p.get("note") or "").strip()[:160], t=ctx.now, by=ctx.by)
    _replan(f"maintenance window on {m.name}")
    if t:
        TicketNote.objects.create(ticket=t, t=ctx.now, by=ctx.by, kind="note", text=f"Maintenance window {fmt(a)} – {fmt(b)}")
    notify(f"Maintenance window on {m.name}: {fmt(a)} – {fmt(b)}" + (f" ({w.note})" if w.note else "") + ". No production is planned then.",
           "planner", lines=[m.name])
    audit(ctx, f"Maintenance window on {m.name}: {fmt(a)} – {fmt(b)}" + (f" for request #{t.id}" if t else ""))
    return {"msg": f"Window on {m.name} planned: the Scheduler plans around it."}


@cmd("windowCancel", "maint.plan")
def window_cancel(p, ctx):
    w = MaintWindow.objects.filter(pk=p.get("id") or 0, cancelled=False).first()
    need(w, "That window is no longer planned.")
    w.cancelled = True
    w.save(update_fields=["cancelled"])
    _replan(f"maintenance window cancelled on {w.machine.name}")
    audit(ctx, f"Maintenance window on {w.machine.name} cancelled ({fmt(w.start)} – {fmt(w.end)})")
    return {"msg": "Window cancelled."}


def fmt(d):
    return strf(local(d), "%a %b %-d %H:%M")


def _replan(why):
    try:
        from plant.schedule import forget
        forget()
        from hmi.engine import refresh_schedule
        refresh_schedule(why)
    except Exception:  # noqa: BLE001 - the plan catches up on its next refresh
        pass


def windows(start, end):
    """Maintenance windows between two times, for plant.util.extra_breaks: [{s, e, label, machines: {id}}]."""
    out = []
    for w in MaintWindow.objects.filter(cancelled=False, start__lt=end, end__gt=start).select_related("ticket"):
        out.append({"id": f"mw{w.pk}", "s": w.start, "e": w.end, "machines": {w.machine_id}, "by": w.by,
                    "label": "Maintenance" + (f": {w.ticket.type}" if w.ticket else f": {w.note}" if w.note else "")})
    return out


# ------------------------------------------------------------------ corrective actions
def open_ca(machine, key):
    return Ticket.objects.filter(machine=machine, corrective=True).exclude(status="Closed").filter(Q(failure=key) | Q(type=f"Corrective action: {key}"[:80])).first()


def link_to_ca(t):
    """A new request for a failure that already has a corrective action open on that machine: attached to it (the
    corrective action is the fix; this is one more time it happened)."""
    if t.pm_id or t.corrective:
        return None
    ca = open_ca(t.machine, failure_key(t))
    if ca:
        Ticket.objects.filter(pk=t.pk).update(ca=ca)
        TicketNote.objects.create(ticket=ca, t=t.t, by=t.by, kind="note", text=f"Happened again: request #{t.id} ({t.by})")
        notify(f"{t.machine}: {failure_key(t)} again (request #{t.id}). Corrective action #{ca.id} is open for it.", "maint",
               lines=[t.machine], go="maintenance")
    return ca


def suggestions(now, machine=""):
    """Failures that keep coming back on a machine (CA_COUNT times in CA_DAYS days) with no corrective action open:
    each one is a suggestion to fix the cause, not repair it again."""
    r = rules()
    n_min, days = int(r.get("caCount", CA_COUNT) or CA_COUNT), int(r.get("caDays", CA_DAYS) or CA_DAYS)
    qs = Ticket.objects.filter(t__gte=now - timedelta(days=days), pm__isnull=True, corrective=False, ca__isnull=True)
    if machine:
        qs = qs.filter(machine=machine)
    groups = {}
    for t in qs.order_by("t"):
        k = failure_key(t)
        if k:
            groups.setdefault((t.machine, k), []).append(t)
    out = []
    for (m, k), ts in groups.items():
        if len(ts) >= n_min and not open_ca(m, k):
            out.append({"machine": m, "key": k, "n": len(ts), "days": days, "tickets": ts,
                        "down": round(sum(ticket_down(t, now) for t in ts)), "first": ts[0].t, "last": ts[-1].t})
    return sorted(out, key=lambda x: (-x["n"], -x["down"]))


@cmd("caOpen", "maint.plan")
def ca_open(p, ctx):
    """Open a corrective action for a repeating failure: one request to fix the cause, with the repeats attached."""
    machine, key = str(p.get("machine") or "")[:60], str(p.get("key") or "").strip()[:80]
    need(machine and key, "Pick the failure.")
    need(not open_ca(machine, key), f"A corrective action is already open for {key} on {machine}.")
    days = int(rules().get("caDays", CA_DAYS) or CA_DAYS)
    reps = [t for t in Ticket.objects.filter(machine=machine, t__gte=ctx.now - timedelta(days=days), pm__isnull=True, corrective=False)
            if failure_key(t) == key]
    ca = Ticket.objects.create(t=ctx.now, line=machine if Machine.objects.filter(name=machine).exists() else "", by=ctx.by, machine=machine,
                               type=f"Corrective action: {key}"[:80], priority="High", corrective=True, failure=key,
                               assigned=str(p.get("assigned") or "").strip()[:120],
                               notes=(str(p.get("notes") or "").strip() + "\n\n" if p.get("notes") else "")
                               + f"{key} happened {len(reps)} times on {machine} in {days} days: "
                               + ", ".join(f"#{t.id} ({strf(local(t.t), '%b %-d')})" for t in reps)
                               + ". Find and fix the cause so it stops coming back.")
    Ticket.objects.filter(pk__in=[t.pk for t in reps]).update(ca=ca)
    event("maintenance", {"id": ca.id, "machine": machine, "type": ca.type, "priority": ca.priority, "corrective": True})
    notify(f"Corrective action opened on {machine}: {key} (happened {len(reps)} times)", "maint", lines=[machine], go="maintenance")
    audit(ctx, f"Corrective action #{ca.id} on {machine}: {key} ({len(reps)} repeats attached)")
    return {"msg": f"Corrective action #{ca.id} opened for {key} on {machine}.", "data": {"id": ca.id}}


# ------------------------------------------------------------------ figures
def ticket_down(t, now):
    """Minutes the machine was down for the request: the stops attached to it (kiosk: Call maintenance), whole, and the
    machine's other stops while it was open (in that time; lockout included). A stop is counted once."""
    end = t.closed_at or now
    mins = 0.0
    own = list(Downtime.objects.filter(ticket=t).only("start_time", "end_time"))
    for d in own:
        mins += max(0.0, (d.end_time - d.start_time).total_seconds() / 60)
    for d in Downtime.objects.filter(line=t.machine, start_time__lt=end, end_time__gt=t.t).exclude(ticket=t).only("start_time", "end_time"):
        mins += max(0.0, (min(d.end_time, end) - max(d.start_time, t.t)).total_seconds() / 60)
    return mins


def ticket_cost(t, labor=None, parts=None):
    """Parts (at their cost when used), labor (hours at the maintenance labor rate) and outside costs."""
    rate = float(rules().get("maintRate", 0) or 0)
    labor = list(t.labor.all()) if labor is None else labor
    parts = list(InventoryMove.objects.filter(ticket=t, kind="used").select_related("item")) if parts is None else parts
    hours = sum(x.hours for x in labor)
    p = sum(m.qty * (m.unit_cost if m.unit_cost is not None else (m.item.unit_cost or 0)) for m in parts)
    lab = hours * rate
    return {"hours": round(hours, 2), "parts": round(p, 2), "labor": round(lab, 2), "outside": round(t.outside_cost or 0, 2),
            "total": round(p + lab + (t.outside_cost or 0), 2), "rate": rate}


def workload(now):
    """Each technician's open work: requests, estimated hours, overdue; and hours logged in the last 30 days."""
    today = local(now).date()
    rows = {}
    for t in Ticket.objects.exclude(status="Closed"):
        w = rows.setdefault(t.assigned or "", {"who": t.assigned, "open": 0, "est": 0.0, "overdue": 0, "high": 0, "tickets": [], "logged": 0.0})
        w["open"] += 1
        w["est"] += t.est_hours or 0
        w["overdue"] += 1 if t.due and t.due < today else 0
        w["high"] += 1 if t.priority == "High" else 0
        w["tickets"].append(t)
    for x in TicketLabor.objects.filter(day__gte=today - timedelta(days=30)):
        w = rows.setdefault(x.who, {"who": x.who, "open": 0, "est": 0.0, "overdue": 0, "high": 0, "tickets": [], "logged": 0.0})
        w["logged"] += x.hours
    for w in rows.values():
        w["tickets"].sort(key=lambda t: (t.due or today + timedelta(days=9999), t.t))
    return sorted(rows.values(), key=lambda w: (w["who"] == "", -w["open"]))


def by_asset(now, days, machine=""):
    """Per machine (and asset): requests, downtime while they were open, labor hours, cost and the top failures."""
    a = now - timedelta(days=days)
    qs = Ticket.objects.filter(t__gte=a).select_related("asset").prefetch_related("labor")
    if machine:
        qs = qs.filter(machine=machine)
    used = {}
    for m in InventoryMove.objects.filter(kind="used", ticket__in=qs).select_related("item"):
        used.setdefault(m.ticket_id, []).append(m)
    out = {}
    for t in qs:
        key = (t.machine, t.asset.path() if t.asset else "")
        r = out.setdefault(key, {"machine": t.machine, "asset": key[1], "n": 0, "repairs": 0, "down": 0.0, "hours": 0.0, "cost": 0.0, "fails": {}})
        c = ticket_cost(t, list(t.labor.all()), used.get(t.id, []))
        r["n"] += 1
        r["repairs"] += 0 if t.pm_id else 1
        r["down"] += ticket_down(t, now)
        r["hours"] += c["hours"]
        r["cost"] += c["total"]
        k = failure_key(t)
        if k and not t.pm_id:
            r["fails"][k] = r["fails"].get(k, 0) + 1
    rows = list(out.values())
    for r in rows:
        r["down"] = round(r["down"])
        r["top"] = sorted(r["fails"].items(), key=lambda kv: -kv[1])[:3]
    return sorted(rows, key=lambda r: (-r["down"], -r["cost"]))


def asset_tree(machine=""):
    """The assets as a list in tree order, each with its depth. One whose place in the tree is wrong (records from
    before the rules were checked) is never dropped or quietly moved: it's listed at the top with what's wrong."""
    qs = list(Asset.objects.filter(machine=machine) if machine else Asset.objects.all())
    by_id = {a.pk: a for a in Asset.objects.all()} if machine else {a.pk: a for a in qs}
    kids = {}
    for a in qs:
        par = by_id.get(a.parent_id)
        ok = par is not None and par.machine == a.machine
        kids.setdefault(a.parent_id if ok else None, []).append(a)
    out, done = [], set()

    def problem(a):
        par = by_id.get(a.parent_id)
        if par and par.machine != a.machine:
            return f"It's listed under {par.name}, which is on {par.machine}. Pick the asset it goes under again (Edit asset)."
        return ""

    def walk(pid, depth):
        for a in sorted(kids.get(pid, []), key=lambda x: (x.machine, x.name.lower(), x.pk)):
            if a.pk in done:
                continue
            done.add(a.pk)
            out.append({"a": a, "depth": depth, "problem": problem(a) if depth == 0 else ""})
            walk(a.pk, depth + 1)
    walk(None, 0)
    for a in qs:   # never reached from the top: assets that are under each other in a circle
        if a.pk not in done:
            done.add(a.pk)
            out.append({"a": a, "depth": 0, "problem": "It's under an asset that is under it, in a circle. Pick the asset it goes under again (Edit asset)."})
            walk(a.pk, 1)
    return out


def history(asset):
    """Everything that happened to an asset (and what's under it): requests, parts used, events, calibrations."""
    ids = below(asset.pk)
    rows = []
    for t in Ticket.objects.filter(asset_id__in=ids):
        rows.append({"t": t.t, "kind": "request", "text": f"#{t.id} {t.type}" + (f" · {t.failure}" if t.failure else "")
                     + f" · {t.status_label}", "by": t.by, "ticket": t})
    for m in InventoryMove.objects.filter(Q(asset_id__in=ids) | Q(ticket__asset_id__in=ids), kind="used").select_related("item"):
        rows.append({"t": m.t, "kind": "part", "text": f"Used {m.qty:g} × {m.item}", "by": m.by, "ticket": m.ticket})
    for e in AssetEvent.objects.filter(asset_id__in=ids).select_related("asset"):
        rows.append({"t": e.t, "kind": e.kind, "text": (f"{e.asset.name}: " if e.asset_id != asset.pk else "") + f"{e.get_kind_display()}"
                     + (f": {e.text}" if e.text else ""), "by": e.by, "ticket": e.ticket})
    return sorted(rows, key=lambda r: r["t"], reverse=True)[:300]


def start_of_day(d):
    return timezone.make_aware(datetime.combine(d, dtime(0)))
