"""The changeover checklists are work instructions: End of order, Changeover, Inkjet change and Same-recipe
changeover, written, revised and approved in Quality › Work instructions. An update moves the lists from Admin ›
Changeover steps (the standard ones and each machine's own copy) into approved instructions; Admin's page is gone."""
import importlib
import json

from django.apps import apps
from django.core.cache import cache
from django.test import Client, TestCase

from hmi import engine
from instructions.cmds import end_steps, kind_checklist
from instructions.models import Instruction
from plant.demo import seed_demo
from plant.models import Machine, PlantSettings

move = importlib.import_module("instructions.migrations.0005_checklists_as_instructions").lists_to_instructions


class ChecklistsAsInstructions(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        Instruction.objects.filter(kind__in=("endorder", "changeover", "inkjet", "samerecipe")).delete()
        st = PlantSettings.load()
        cfg = st.config
        cfg["endSteps"] = ["Count the last filters", "Scrap in the bin"]
        cfg["coSteps"] = ["Change the dies", "Check the first filter"]
        cfg["machineLists"] = {"endSteps": {"Barbara": ["Barbara: count", "Barbara: glue off", "Barbara: labels"]}}
        st.config = cfg
        st.save()
        self.bar, self.sal = Machine.objects.get(name="Barbara"), Machine.objects.get(name="Salvatore")

    def test_lists_become_approved_instructions(self):
        self.assertEqual(end_steps(self.sal), [])                                               # the old list alone is never used
        move(apps, None)
        ends = Instruction.objects.filter(kind="endorder")
        self.assertEqual(ends.count(), 2)
        own = ends.get(machines=self.bar)
        self.assertEqual(own.current().status, "approved")
        self.assertEqual([s["text"] for s in own.current().steps], ["Barbara: count", "Barbara: glue off", "Barbara: labels"])
        self.assertEqual(end_steps(self.bar), ["Barbara: count", "Barbara: glue off", "Barbara: labels"])   # its own wins there
        self.assertEqual(end_steps(self.sal), ["Count the last filters", "Scrap in the bin"])
        steps, _, wi = kind_checklist("changeover", self.sal, "MG4062HP")
        self.assertEqual(([s["text"] for s in steps], bool(wi)), (["Change the dies", "Check the first filter"], True))
        self.assertTrue(Instruction.objects.filter(kind="samerecipe").exists())   # (the default list)

    def test_a_general_instruction_already_there_isnt_doubled(self):
        from django.utils import timezone

        from instructions.models import Revision
        x = Instruction.objects.create(doc_no="WI-900", title="Our changeover", kind="changeover", created=timezone.now(), created_by="x")
        Revision.objects.create(instruction=x, rev=1, status="approved", steps=[{"id": "a", "text": "Ours"}], author="x",
                                created=timezone.now(), updated=timezone.now(), approved_by="y")
        move(apps, None)
        self.assertEqual(Instruction.objects.filter(kind="changeover").count(), 1)

    def test_one_a_person_wrote_wins_over_a_converted_list(self):
        from django.utils import timezone

        from instructions.cmds import changeover_for
        from instructions.models import Revision
        st = PlantSettings.load()
        st.config["machineLists"] = {"coSteps": {"Barbara": ["Barbara's old list"]}}
        st.save()
        move(apps, None)                                                       # a list for every machine, and Barbara's own
        t = timezone.now()
        x = Instruction.objects.create(doc_no="WI-999", title="Ours", kind="changeover", created=t, created_by="Q")
        Revision.objects.create(instruction=x, rev=1, status="approved", steps=[{"id": "a", "text": "Ours"}], author="Q", created=t, updated=t, approved_by="y")
        for m in (self.bar, self.sal):
            self.assertEqual(changeover_for(m, "MG4062HP")[0], x)
        # someone revised the converted one for Barbara: it's theirs now, and aimed closer
        own = Instruction.objects.get(kind="changeover", machines=self.bar)
        own.current().delete()
        Revision.objects.create(instruction=own, rev=2, status="approved", steps=[{"id": "a", "text": "New"}], author="Q", created=t, updated=t, approved_by="y")
        self.assertEqual(changeover_for(self.bar, "MG4062HP")[0], own)

    def test_with_an_instruction_of_its_kind_the_list_isnt_used(self):
        move(apps, None)
        Instruction.objects.filter(kind="endorder").update(active=False)
        self.assertEqual(end_steps(self.sal), [])          # none for it: nothing to tick, never the old list

    def test_end_order_needs_the_instructions_items(self):
        move(apps, None)
        from hmi.models import ShiftRun
        sh = ShiftRun.objects.filter(line="Barbara", active=True).first()
        lead = engine.Ctx(user=__import__("plant.models", fromlist=["Person"]).Person.objects.get(pin="4444"), line="Barbara")
        self.assertTrue(engine.execute("coOpen", {}, lead)["ok"])
        r = engine.execute("coEnd", {"rolls": 1, "qty": sh.mo_count, "checks": [True, True]}, lead)
        self.assertFalse(r["ok"])
        self.assertIn("all 3 end-of-order items", r["error"])

    def test_admin_page_gone(self):
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        self.assertEqual(c.get("/admin/checklists/")["Location"], "/instructions/?kind=endorder")
        nav = c.get("/kiosk/v/admin?tab=overview", HTTP_HX_REQUEST="true").content.decode()
        self.assertNotIn('data-adm-item="checklists"', nav)
        self.assertIn("End of order", c.get("/instructions/").content.decode())   # a kind to write and filter by
