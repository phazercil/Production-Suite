"""Digital work instructions (Quality › Work instructions): machine- and part-specific changeover and
operating instructions with photos, videos and approved process parameters, under revision control.

Special note cards are short call-outs for filters with something particular about them (a condition on the filter's
data, e.g. 2 mm side bands): every changeover to such a filter shows them at the top of the checklist, to be ticked.

Changeover and Inkjet change instructions are also the kiosk's changeover checklist: the approved one for the machine and
the part being changed to gives the steps operators tick off and the settings shown above them.

An Instruction is the document (WI-001 …). Each change is a Revision: written as a draft, approved by someone with
"Approve work instructions", and then it is the one the kiosks show; the revision it replaces becomes obsolete
(kept, read-only). Operators acknowledge each approved revision they're shown (Ack)."""
from django.db import models


class Instruction(models.Model):
    KINDS = [("changeover", "Changeover"), ("inkjet", "Inkjet change"), ("samerecipe", "Same-recipe changeover"), ("endorder", "End of order"),
             ("note", "Special note card"), ("operation", "Operation"), ("quality", "Quality check"), ("safety", "Safety"), ("maintenance", "Maintenance")]
    doc_no = models.CharField(max_length=20, unique=True)
    title = models.CharField(max_length=160)
    kind = models.CharField(max_length=12, choices=KINDS, default="changeover")
    machines = models.ManyToManyField("plant.Machine", blank=True, related_name="instructions", help_text="None: every machine")
    parts = models.CharField(max_length=400, blank=True, help_text="Part numbers it's for, comma-separated; * matches anything (MG4062*, AQ12*). Blank: every part")
    condition = models.CharField(max_length=400, blank=True, help_text="Only for filters where this is true, from the filter's data "
                                 "([Side A thickness (mm)] = 2 or [Side bands] = 1). Blank: every filter it's for")
    exclude = models.CharField(max_length=400, blank=True, help_text="Not for filters where this is true ([Side bands] = 0)")
    except_parts = models.CharField(max_length=400, blank=True, help_text="Never for these part numbers (comma-separated, * for any)")
    see_also = models.CharField(max_length=200, blank=True, help_text="Other instructions to read with this one: WI numbers, comma-separated")
    # {"assets": [asset names: only on a machine with one of them, Maintenance › Assets], "errors": [machine error codes
    #  that bring it up on the kiosk], "tools": [inventory ids], "consumables": [inventory ids], "doer": "operator" |
    #  "request" (maintenance: the operator does it, or asks maintenance to), "every": minutes (due again that often)}
    extra = models.JSONField(default=dict, blank=True)
    active = models.BooleanField(default=True)
    created = models.DateTimeField()
    created_by = models.CharField(max_length=120)

    class Meta:
        ordering = ["doc_no"]

    def __str__(self):
        return f"{self.doc_no} {self.title}"

    def current(self):
        """The approved revision: the one the kiosks show."""
        return self.revisions.filter(status="approved").order_by("-rev").first()

    def draft(self):
        return self.revisions.filter(status="draft").order_by("-rev").first()

    def see_also_list(self):
        return [d.strip().upper() for d in self.see_also.replace(";", ",").split(",") if d.strip()]

    def except_patterns(self):
        return [p.strip().upper() for p in self.except_parts.split(",") if p.strip()]

    def part_patterns(self):
        return [p.strip().upper() for p in self.parts.split(",") if p.strip()]


class Revision(models.Model):
    STATUSES = [("draft", "Draft"), ("approved", "Approved"), ("obsolete", "Obsolete")]
    instruction = models.ForeignKey(Instruction, related_name="revisions", on_delete=models.CASCADE)
    rev = models.PositiveIntegerField()
    status = models.CharField(max_length=10, choices=STATUSES, default="draft", db_index=True)
    steps = models.JSONField(default=list, blank=True, help_text="[{text, caution, media: [media ids]}]")
    params = models.JSONField(default=list, blank=True, help_text="[{name, target, min, max, unit}]: approved process parameters")
    change_note = models.TextField(blank=True, help_text="What changed and why")
    author = models.CharField(max_length=120)
    created = models.DateTimeField()
    updated = models.DateTimeField()
    approved_by = models.CharField(max_length=120, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    obsolete_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["instruction", "-rev"]
        unique_together = [("instruction", "rev")]

    @property
    def label(self):
        return f"{self.instruction.doc_no} rev {self.rev}"


class Media(models.Model):
    """A photo or video for an instruction's steps. Never changed once added (a revision that drops it leaves it for
    the revisions that still use it). Photos are kept in the database (backed up with it); videos are files under
    media/instructions/ in the suite's folder."""
    instruction = models.ForeignKey(Instruction, related_name="media", on_delete=models.CASCADE)
    kind = models.CharField(max_length=6, choices=[("image", "Photo"), ("video", "Video")])
    content_type = models.CharField(max_length=60)
    data = models.BinaryField(default=b"", blank=True)
    thumb = models.BinaryField(default=b"", blank=True)
    file = models.CharField(max_length=200, blank=True, help_text="Videos: the file's name under media/instructions/")
    name = models.CharField(max_length=200, blank=True)
    size = models.BigIntegerField(default=0)
    t = models.DateTimeField()
    by = models.CharField(max_length=120)

    class Meta:
        ordering = ["t", "id"]


class Ack(models.Model):
    """Someone read an approved revision (Read and understood, on the kiosk)."""
    revision = models.ForeignKey(Revision, related_name="acks", on_delete=models.CASCADE)
    person = models.ForeignKey("plant.Person", null=True, blank=True, on_delete=models.SET_NULL)
    who = models.CharField(max_length=120)
    machine = models.CharField(max_length=60, blank=True)
    t = models.DateTimeField()

    class Meta:
        unique_together = [("revision", "who")]
        ordering = ["-t"]


class Done(models.Model):
    """An instruction with an interval (every N minutes) done on a machine: who and when. The next one is due that many
    minutes later."""
    instruction = models.ForeignKey(Instruction, related_name="done", on_delete=models.CASCADE)
    revision = models.ForeignKey(Revision, null=True, blank=True, on_delete=models.SET_NULL)
    who = models.CharField(max_length=120)
    machine = models.CharField(max_length=60, db_index=True)
    t = models.DateTimeField(db_index=True)

    class Meta:
        ordering = ["-t"]


class Capture(models.Model):
    """A value recorded at a work instruction step on the kiosk: a measurement against its limits, a yes / no, a serial
    or lot number, or a sign-off (instructions/capture.py). Kept as recorded: a later revision, a change to the step's
    limits or a renamed machine never rewrites it; a mistake is recorded again, and both stay."""
    instruction = models.ForeignKey(Instruction, related_name="captures", on_delete=models.PROTECT)
    revision = models.ForeignKey(Revision, null=True, blank=True, on_delete=models.SET_NULL)
    step = models.CharField(max_length=40, help_text="The step's id in the revision")
    label = models.CharField(max_length=160, help_text="What was asked for, as the step said then")
    kind = models.CharField(max_length=8, choices=[("number", "Measurement"), ("yesno", "Yes / no"), ("text", "Serial or lot number"), ("signoff", "Sign-off")])
    value = models.CharField(max_length=200, help_text="As typed or picked")
    number = models.FloatField(null=True, blank=True, help_text="A measurement as a number")
    unit = models.CharField(max_length=20, blank=True)
    lo = models.FloatField(null=True, blank=True, help_text="The step's lower limit then")
    hi = models.FloatField(null=True, blank=True, help_text="The step's upper limit then")
    ok = models.BooleanField(null=True, help_text="Inside the limits / the expected answer; blank when the step has none")
    machine = models.CharField(max_length=60, db_index=True)
    shift = models.ForeignKey("hmi.ShiftRun", null=True, blank=True, on_delete=models.SET_NULL)
    mo = models.CharField(max_length=40, blank=True)
    part = models.CharField(max_length=60, blank=True)
    who = models.CharField(max_length=120)
    t = models.DateTimeField(db_index=True)

    class Meta:
        ordering = ["-t", "-id"]


class Skill(models.Model):
    """A skill or certification a person can hold (Quality › Work instructions › Skills), e.g. "Knife change" or
    "Forklift". A work instruction can need some (Instruction.extra["skills"]); the kiosk warns when the person on the
    line doesn't hold them, and with the rule on, won't let them sign the steps off."""
    name = models.CharField(max_length=120, unique=True)
    notes = models.CharField(max_length=400, blank=True)
    valid_days = models.PositiveIntegerField(null=True, blank=True, help_text="How long a certification lasts; blank: it doesn't run out")
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class PersonSkill(models.Model):
    """Someone certified for a skill: since when, until when (blank: no end), who certified them. Taking it away keeps
    the row with the date and who did it, so what someone held on a past day can still be told."""
    person = models.ForeignKey("plant.Person", related_name="skills", on_delete=models.CASCADE)
    skill = models.ForeignKey(Skill, related_name="holders", on_delete=models.CASCADE)
    since = models.DateField()
    expires = models.DateField(null=True, blank=True)
    by = models.CharField(max_length=120)
    t = models.DateTimeField()
    note = models.CharField(max_length=200, blank=True)
    revoked = models.DateTimeField(null=True, blank=True)
    revoked_by = models.CharField(max_length=120, blank=True)

    class Meta:
        ordering = ["skill__name", "person__name", "-since"]


class TsNode(models.Model):
    """One step of the troubleshooting guide (Quality › Work instructions › Troubleshooting guide): a problem the
    operator picks, narrowed down step by step. A step with steps under it asks "which of these?"; one without is
    the fix: what to do, and the work instruction that shows how. If that doesn't fix it, the operator sends it on to
    Maintenance or Quality (instructions/troubleshoot.py)."""
    AREAS = [("machine", "Machine"), ("product", "Product")]
    SEND = [("maint", "Maintenance"), ("qc", "Quality")]
    parent = models.ForeignKey("self", null=True, blank=True, related_name="children", on_delete=models.PROTECT)
    area = models.CharField(max_length=8, choices=AREAS, default="machine", help_text="Top-level steps only: a machine or a product problem")
    title = models.CharField(max_length=160)
    hint = models.CharField(max_length=400, blank=True, help_text="What to look for to tell it apart")
    fix = models.TextField(blank=True, help_text="What to do (a step with nothing under it)")
    instruction = models.ForeignKey(Instruction, null=True, blank=True, on_delete=models.SET_NULL, related_name="ts_nodes")
    send = models.CharField(max_length=6, choices=SEND, blank=True, help_text="Who it goes to when the fix doesn't work; blank: as the top-level step's area")
    machines = models.JSONField(default=list, blank=True, help_text="Machine ids it shows on; empty: every machine")
    sort = models.IntegerField(default=0)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["sort", "id"]

    def __str__(self):
        return self.title


class TsRun(models.Model):
    """One time an operator went through the troubleshooting guide: the path they took, where it ended (fixed, or sent
    to Maintenance or Quality, with the request or issue it made), on which line, shift and MO, who and when."""
    OUTCOMES = [("fixed", "Fixed"), ("maint", "Sent to Maintenance"), ("qc", "Sent to Quality")]
    node = models.ForeignKey(TsNode, null=True, blank=True, on_delete=models.SET_NULL, related_name="runs")
    path = models.JSONField(default=list, help_text="The titles picked, top first, as they read then")
    outcome = models.CharField(max_length=6, choices=OUTCOMES)
    ticket = models.IntegerField(null=True, blank=True, help_text="The maintenance request it made")
    issue = models.IntegerField(null=True, blank=True, help_text="The quality issue it made")
    notes = models.TextField(blank=True)
    line = models.CharField(max_length=60, db_index=True)
    shift = models.ForeignKey("hmi.ShiftRun", null=True, blank=True, on_delete=models.SET_NULL)
    mo = models.CharField(max_length=40, blank=True)
    part = models.CharField(max_length=60, blank=True)
    who = models.CharField(max_length=120)
    t = models.DateTimeField(db_index=True)

    class Meta:
        ordering = ["-t", "-id"]
