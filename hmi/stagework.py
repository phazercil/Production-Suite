"""Later-stage machines with operators on the Operator Kiosk (End Band, Arts & Crafts, Glue Bead).

A pleater's MOs come from its Stage 1 queue (MO.line, set by the Scheduler) and what it makes is the order's pleated
count (MO.produced). A later-stage machine with operators (Machine.operated, Maintenance › Machines) runs the same kiosk, but:

- its orders are its own stage's jobs on the Scheduler (Job, op = the machine's stage, not yet completed), in order;
  an order whose pleating is finished (status CLOSE) can still be run here while its stage is still to do;
- what it makes goes to that stage's job (Job.wip_qty, the number Stations logs), never to MO.produced;
- ending an order with "stage complete" completes the job (Job.wip_done), like Complete on Stations; the order itself
  stays as it is for its other stages.

Everything else on the kiosk (shifts, downtime, QC with the stage's own items, changeovers, rolls, maintenance and
reports) works on the shift and line, the same for every machine.
"""
from django.db.models import F, Q
from django.db.models.functions import Greatest
from django.utils import timezone

from plant.models import MO


def is_stage(machine):
    return bool(machine) and machine.stage != "s1"


def order_of(mo):
    """The order a stage MO (1MG…, 2MG…) belongs to: jobs are on the order."""
    return mo.parent if mo and mo.parent_id else mo


def lane(machine):
    return f"{machine.pk}:{machine.stage}"


def stage_job(machine, mo, create=True, now=None):
    """The job for this machine's stage of the order: the one on this machine (else another part not completed yet),
    made when the order isn't on the schedule for this stage yet. Started (and holding the machine's one lane) once
    the kiosk runs it."""
    from scheduler.models import Job
    mo = order_of(mo)
    if not mo:
        return None
    jobs = list(Job.objects.select_for_update().filter(mo=mo, op=machine.stage).order_by("part"))
    j = next((x for x in jobs if x.machine_id == machine.pk and not x.wip_done), None) or next((x for x in jobs if not x.wip_done), None)
    if not j and create:
        part = 1 + max([x.part for x in jobs] + [0])
        j = Job.objects.create(mo=mo, op=machine.stage, machine=machine, part=part, req_start=now or timezone.now())
    return j


def start_job(machine, mo, by, now=None):
    """The kiosk starts running this order on the machine: its job is started and holds the machine's lane."""
    from scheduler.models import Job, off_hold
    now = now or timezone.now()
    j = stage_job(machine, mo, now=now)
    if not j:
        return None
    off_hold(j.mo_id, j.op)   # (its rest was on hold: running it is making that)
    Job.objects.filter(wip_lane=lane(machine)).exclude(pk=j.pk).update(wip_lane=None)   # (the order run before, paused)
    fields = {"machine": machine, "wip_lane": lane(machine)}
    if not j.wip_started:
        fields.update(wip_started=now, wip_by=str(by or "")[:120])
    Job.objects.filter(pk=j.pk).update(**fields)
    return j


def add_made(machine, mo_pk, n):
    """n more (or fewer) made on this order by this machine: the pleated count for a pleater, the stage's progress
    (the job) for a later-stage machine."""
    n = int(n or 0)
    if not n or not mo_pk:
        return
    if not is_stage(machine):
        MO.objects.filter(pk=mo_pk).update(produced=Greatest(F("produced") + n, 0))
        return
    from scheduler.models import Job
    mo = MO.objects.filter(pk=mo_pk).select_related("parent").first()
    j = stage_job(machine, mo)
    if j:
        Job.objects.filter(pk=j.pk).update(wip_qty=Greatest(F("wip_qty") + n, 0))


def made(machine, mo):
    """What's been made of this order at this machine's stage (all its jobs), or the pleated count for a pleater."""
    if not is_stage(machine):
        return mo.produced
    from django.db.models import Sum

    from scheduler.models import Job
    return int(Job.objects.filter(mo=order_of(mo), op=machine.stage).aggregate(n=Sum("wip_qty"))["n"] or 0)


def total(machine, mo):
    """How many this machine's stage makes for the order (its stage quantity from S2K, else the order's)."""
    mo = order_of(mo)
    q = (mo.stage_qty or {}).get(machine.stage) if is_stage(machine) and isinstance(mo.stage_qty, dict) else None
    return int(q or mo.qty or 0)


def end_job(machine, mo, complete, now=None):
    """End order on a later-stage machine: the job lets go of the machine; with complete, the stage is done."""
    from scheduler.models import Job
    j = stage_job(machine, mo, create=False)
    if not j:
        return None
    upd = {"wip_lane": None}
    if complete:
        upd["wip_done"] = now or timezone.now()
    Job.objects.filter(pk=j.pk).update(**upd)
    return j


def queue(machine, exclude=None):
    """The orders lined up for the machine, in order: its Stage 1 queue for a pleater, its stage's jobs for a
    later-stage machine."""
    if not is_stage(machine):
        qs = MO.objects.filter(line=machine, status="OPEN").order_by("seq")
        if exclude:
            qs = qs.exclude(pk=exclude)
        return qs
    from scheduler.models import Job, made_up
    seen, out = set(), []
    for j in Job.objects.filter(machine=machine, op=machine.stage, wip_done__isnull=True).select_related("mo").order_by("req_start", "id"):
        if made_up(j.op, j.split_mode, j.split_qty, j.wip_qty):   # what's left of it is on hold
            continue
        if j.mo_id not in seen and j.mo_id != exclude:
            seen.add(j.mo_id)
            out.append(j.mo)
    return out


def can_run(machine, mo):
    """A later-stage machine can run an order that needs its stage and hasn't completed it (whatever Stage 1's state)."""
    from scheduler.models import Job
    mo = order_of(mo)
    if not mo:
        return False
    if Job.objects.filter(mo=mo, op=machine.stage, wip_done__isnull=True).exists():
        return True
    if Job.objects.filter(mo=mo, op=machine.stage).exists():
        return False   # its jobs for this stage are all completed
    return bool((mo.ops or {}).get(machine.stage))


def find(machine, v):
    """The order a later-stage machine is asked to run, by what was scanned or typed (the order's number, an S2K
    revision of it, or one of its stage MO numbers), if it can run it."""
    from plant.mofamily import split_number
    v = str(v).strip()
    if not v:
        return None
    base, _ = split_number(v)
    for mo in MO.objects.filter(Q(number=v) | Q(base=base)).select_related("parent").order_by("parent_id"):
        top = order_of(mo)
        if can_run(machine, top):
            return top
    return None
