"""The changeover checklists (Admin › Changeover steps: End of order, Changeover, Inkjet change, Same-recipe changeover;
the standard lists and each machine's own copy) become approved work instructions of those kinds, kept, revised and
approved in Quality › Work instructions like every other. Each list becomes rev 1, approved, with one step per item;
a machine's own copy is for that machine only, so it wins over the standard one there. A list whose kind already has
an instruction for every machine and part (it replaced the list already) isn't copied."""
import secrets

from django.db import migrations, models
from django.utils import timezone

KINDS = [("endSteps", "endorder", "End of order checklist"), ("coSteps", "changeover", "Changeover checklist"),
         ("inkjetSteps", "inkjet", "Inkjet change checklist"), ("rxSteps", "samerecipe", "Same-recipe changeover checklist")]
BY = "Production Suite (from Admin › Changeover steps)"


def lists_to_instructions(apps, schema_editor):
    from plant.models import DEFAULT_CONFIG
    PlantSettings = apps.get_model("plant", "PlantSettings")
    Machine = apps.get_model("plant", "Machine")
    Instruction = apps.get_model("instructions", "Instruction")
    Revision = apps.get_model("instructions", "Revision")
    st = PlantSettings.objects.filter(pk=1).first()
    cfg = dict(st.config or {}) if st else {}
    now = timezone.now()

    def doc_no():
        n = Instruction.objects.count() + 1
        while Instruction.objects.filter(doc_no=f"WI-{n:03d}").exists():
            n += 1
        return f"WI-{n:03d}"

    def make(kind, title, items, machine=None):
        x = Instruction.objects.create(doc_no=doc_no(), title=title, kind=kind, created=now, created_by=BY)
        if machine:
            x.machines.set([machine])
        Revision.objects.create(instruction=x, rev=1, status="approved", author=BY, created=now, updated=now, approved_by=BY, approved_at=now,
                                change_note="Moved from Admin › Changeover steps", params=[],
                                steps=[{"id": "s" + secrets.token_hex(3), "text": str(t), "caution": "", "media": []} for t in items])

    if not st:   # a new install: nothing to move (its demo and setup write instructions directly)
        return
    for key, kind, title in KINDS:
        std = cfg[key] if key in cfg else DEFAULT_CONFIG.get(key) or []
        general = Instruction.objects.filter(kind=kind, active=True, parts="", condition="", machines__isnull=True).exists()
        if std and not general:
            make(kind, title, std)
        for name, items in ((cfg.get("machineLists") or {}).get(key) or {}).items():
            m = Machine.objects.filter(name=name).first()
            if m and items:
                make(kind, f"{title}: {name}", items, m)


class Migration(migrations.Migration):

    dependencies = [
        ("instructions", "0004_instruction_extra_done"),
        ("plant", "0029_partspec_speed"),
    ]

    operations = [
        migrations.AlterField(
            model_name="instruction",
            name="kind",
            field=models.CharField(
                choices=[
                    ("changeover", "Changeover"),
                    ("inkjet", "Inkjet change"),
                    ("samerecipe", "Same-recipe changeover"),
                    ("endorder", "End of order"),
                    ("note", "Special note card"),
                    ("operation", "Operation"),
                    ("quality", "Quality check"),
                    ("safety", "Safety"),
                    ("maintenance", "Maintenance"),
                ],
                default="changeover",
                max_length=12,
            ),
        ),
        migrations.RunPython(lists_to_instructions, migrations.RunPython.noop),
    ]
