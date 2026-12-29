"""The first changeover instructions of a new plant (setup_plant, seed_demo). A changeover's steps only ever come from an
approved work instruction, so a new plant starts with a plain one of each kind to revise in Quality › Work instructions.
A plant that already has an instruction of a kind, in use or retired, is left as it is. (Plants set up before
instructions held the steps had their lists moved by migration 0005.)"""
import secrets

from django.utils import timezone

from plant.models import DEFAULT_CONFIG

from .models import Instruction, Revision

KINDS = [("endSteps", "endorder", "End of order checklist"), ("coSteps", "changeover", "Changeover checklist"),
         ("inkjetSteps", "inkjet", "Inkjet change checklist"), ("rxSteps", "samerecipe", "Same-recipe changeover checklist")]
BY = "Production Suite (starter)"


def write():
    now = timezone.now()
    for key, kind, title in KINDS:
        if Instruction.objects.filter(kind=kind).exists():
            continue
        n = Instruction.objects.count() + 1
        while Instruction.objects.filter(doc_no=f"WI-{n:03d}").exists():
            n += 1
        x = Instruction.objects.create(doc_no=f"WI-{n:03d}", title=title, kind=kind, created=now, created_by=BY)
        Revision.objects.create(instruction=x, rev=1, status="approved", author=BY, created=now, updated=now, approved_by=BY, approved_at=now,
                                change_note="Starter checklist: revise it for your machines", params=[],
                                steps=[{"id": "s" + secrets.token_hex(3), "text": t, "caution": "", "media": []} for t in DEFAULT_CONFIG[key]])
