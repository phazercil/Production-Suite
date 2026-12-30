from django.db import models

from plant.models import MO, STAGES, Machine


class Job(models.Model):
    """One stage of one MO placed on a machine. The engine works out the actual start and end
    from the requested start, the machine's shifts, earlier jobs and (for later stages) Stage 1 output."""
    mo = models.ForeignKey(MO, on_delete=models.CASCADE, related_name="jobs")
    op = models.CharField(max_length=2, choices=STAGES)
    machine = models.ForeignKey(Machine, on_delete=models.CASCADE, related_name="jobs")
    req_start = models.DateTimeField()
    # Whether the run follows the one before it (True: it moves up when its line gets ahead) or holds its requested start
    # (False). Empty until worked out from where it was put (engine.decide_follow).
    follow = models.BooleanField(null=True, blank=True)
    # A stage can be split in two (the Scheduler's split button): part 1 stops at a time of day ("time", split_at),
    # after a quantity ("qty", split_qty) or when the operator ends the MO at the kiosk ("operator", Stage 1 only);
    # part 2 makes the rest, wherever it is placed.
    part = models.PositiveSmallIntegerField(default=1)
    split_mode = models.CharField(max_length=8, blank=True)
    split_at = models.DateTimeField(null=True, blank=True)
    split_qty = models.FloatField(null=True, blank=True)
    # what the stage had made (good filters, less scrap) when a quantity split was set: part 1 has split_qty to make
    # from there. Empty on a split saved before this was kept: part 1 then shows split_qty until the stage has less left.
    split_base = models.FloatField(null=True, blank=True)
    # End Band, Arts & Crafts and Glue Bead stations check in here (/stations/): started, how many done, completed
    wip_started = models.DateTimeField(null=True, blank=True)
    wip_qty = models.FloatField(default=0)
    wip_done = models.DateTimeField(null=True, blank=True)
    wip_by = models.CharField(max_length=120, blank=True)
    wip_lane = models.CharField(max_length=24, null=True, blank=True, unique=True,
                                help_text="'machine:stage' while this MO is under way at a station, else empty: one per station at a time")
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "sched_job"
        unique_together = [("mo", "op", "part")]
        ordering = ["req_start", "id"]

    @property
    def key(self):
        return job_key(self.mo_id, self.op, self.part)


def made_up(op, mode, split_qty, made):
    """A later-stage job kept only for its count: its part 1 is what's made already, and the rest is on hold (keep_made)."""
    return op != "s1" and mode == "qty" and bool(made) and (made or 0) >= (split_qty or 0)


def keep_made(mo, op):
    """Take a later stage that's partly made off the board without losing its count, which lives on the job (wip_qty): what's made stays as
    part 1 and the rest goes on hold. Returns how many are left (0: all were made, and the stage is completed), or None when nothing is made
    yet, so the jobs can simply be deleted."""
    from django.utils import timezone

    from .engine import _stage_total
    jobs = list(Job.objects.select_for_update().filter(mo=mo, op=op).order_by("part"))
    made = sum(j.wip_qty or 0 for j in jobs)
    if op == "s1" or made <= 0 or all(j.wip_done for j in jobs):
        return None
    left = max(0, round(_stage_total({"stageQty": dict(mo.stage_qty or {}), "qty": mo.qty, "net": 0}, op) - made))
    for x in jobs[1:]:
        x.delete()
    j = jobs[0]
    if j.part != 1:
        j.part = 1
    j.wip_qty, j.wip_lane, j.wip_done = made, None, None if left else timezone.now()
    j.split_mode, j.split_qty, j.split_at, j.split_base = ("qty", made, None, 0) if left else ("", None, None, None)
    if left:   # not under way any more: a started one would keep the station from starting another
        j.wip_started = None
    j.save()
    return left


def off_hold(mo_id, op):
    """A later stage kept for its count with the rest on hold (keep_made) is one run again. True when it was one."""
    j = Job.objects.select_for_update().filter(mo_id=mo_id, op=op, part=1).first()
    if not j or not made_up(op, j.split_mode, j.split_qty, j.wip_qty) or Job.objects.filter(mo_id=mo_id, op=op, part=2).exists():
        return False
    j.split_mode, j.split_qty, j.split_at, j.split_base = "", None, None, None
    j.save(update_fields=["split_mode", "split_qty", "split_at", "split_base"])
    return True


def job_key(mo_id, op, part=1):
    return f"{mo_id}__{op}" if int(part or 1) == 1 else f"{mo_id}__{op}__{part}"


class ScheduleChange(models.Model):
    """One change to the board: who made it, when, which run, and where it was and where it went. Written for every
    change to a run's line, start or split, whatever made it (scheduler/changes.py); never edited afterwards."""
    ACTIONS = [("placed", "Put on the board"), ("moved", "Moved"), ("removed", "Taken off the board"), ("split", "Split changed")]
    t = models.DateTimeField(db_index=True)
    by = models.CharField(max_length=120, blank=True)
    via = models.CharField(max_length=40, blank=True)          # what made it: "job", "job/split", "kiosk", …
    action = models.CharField(max_length=8, choices=ACTIONS)
    mo = models.ForeignKey(MO, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    mo_number = models.CharField(max_length=40)                # kept as text too: the record outlives its MO
    item = models.CharField(max_length=40, blank=True)
    op = models.CharField(max_length=2, choices=STAGES)
    part = models.PositiveSmallIntegerField(default=1)
    machine_from = models.ForeignKey(Machine, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    machine_to = models.ForeignKey(Machine, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    start_from = models.DateTimeField(null=True, blank=True)
    start_to = models.DateTimeField(null=True, blank=True)
    split_from = models.JSONField(default=dict, blank=True)    # {"mode", "at" (ms), "qty"} or {} when not split
    split_to = models.JSONField(default=dict, blank=True)
    why = models.CharField(max_length=300, blank=True)

    class Meta:
        db_table = "sched_change"
        ordering = ["-t", "-id"]

