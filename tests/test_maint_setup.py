"""Maintenance › Maintenance setup: the maintenance lists (issue types, other equipment, failure, cause and remedy
codes) are edited with the rest of maintenance; Admin › Maintenance lists points there. The tab bar is grouped."""
import json

from django.test import Client, TestCase

from hmi import engine
from plant.demo import seed_demo
from plant.models import Person


class MaintenanceSetupTests(TestCase):
    def setUp(self):
        seed_demo(reset=True)
        self.c = Client()
        self.c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")

    def test_lists_are_edited_in_maintenance(self):
        r = self.c.get("/maintenance/?tab=setup")
        self.assertContains(r, "Failure codes")
        self.assertContains(r, 'action="/maintenance/do/listReplace"')
        for g in ("Work", "Preventive", "Equipment", "Parts", "Reliability", "Setup", "Repair guides"):
            self.assertContains(r, g)
        r = self.c.post("/maintenance/do/listReplace", {"k": "failureCodes", "items": "Bearing\n\nBelt\nBearing\n  Motor  ", "back": "/maintenance/?tab=setup"})
        self.assertIn("msg=", r["Location"])
        self.assertEqual(engine.config()["failureCodes"], ["Bearing", "Belt", "Motor"])   # blanks and repeats left out
        r = self.c.post("/maintenance/do/listReplace", {"k": "issueTypes", "items": "", "back": "/maintenance/?tab=setup"})
        self.assertIn("err=", r["Location"])                                                # keep at least one
        self.assertFalse(engine.execute("listReplace", {"k": "coSteps", "items": "x"}, engine.Ctx(user=Person.objects.get(pin="9999")))["ok"])

    def test_needs_day_to_day_lists_and_admin_points_here(self):
        op = engine.Ctx(user=Person.objects.get(pin="1111"))
        self.assertFalse(engine.execute("listReplace", {"k": "failureCodes", "items": "x"}, op)["ok"])
        k = Client(HTTP_HX_REQUEST="true")
        k.post("/kiosk/do/login", {"pin": "9999"})
        r = k.get("/kiosk/v/admin?tab=maintenance")
        self.assertContains(r, "/maintenance/?tab=setup")
        self.assertNotContains(r, '"c": "listAdd"')


class ChecklistHomesTests(TestCase):
    """The plant-wide checklists are edited where they're used: the QC and safety checklist in Quality › QC checks, the
    shift PM checklist in Maintenance › Maintenance setup. Admin keeps the per-machine changeover steps."""
    def setUp(self):
        seed_demo(reset=True)
        self.c = Client()
        self.c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")

    def test_homes(self):
        r = self.c.post("/quality/?tab=checks", {"action": "listReplace", "k": "safety", "items": "Guards on\nE-stop tested\n"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(engine.config()["safety"], ["Guards on", "E-stop tested"])
        self.assertContains(self.c.get("/quality/?tab=checks"), "QC and safety checklist")
        self.c.post("/maintenance/do/listReplace", {"k": "pm", "items": "Grease the cutter\nCheck the air", "back": "/maintenance/?tab=setup"})
        self.assertEqual(engine.config()["pm"], ["Grease the cutter", "Check the air"])
        self.assertContains(self.c.get("/maintenance/?tab=setup"), "Shift PM checklist")
        k = Client(HTTP_HX_REQUEST="true")
        k.post("/kiosk/do/login", {"pin": "9999"})
        r = k.get("/kiosk/v/admin?tab=checklists")
        self.assertContains(r, "/quality/?tab=checks#safety")
        self.assertContains(r, "/maintenance/?tab=setup#ml-pm")
        self.assertContains(r, "Changeover steps")
        self.assertNotContains(r, '"k": "safety"')                             # not edited here any more
