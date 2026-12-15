"""Admin › Setup checks: a value the machine sends against the filter's design, every minute; warn or must-verify on the
kiosk, and mismatches logged for reports."""
import json
from unittest import mock

from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from hmi import engine, setupchecks as sc
from hmi.models import LineState, MachineError, ShiftRun
from plant.demo import seed_demo
from plant.models import MO, Machine, PartSpec, PlantSettings, Person


class SetupCheckTests(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.ctx = engine.Ctx(user=Person.objects.get(pin="9999"))
        self.m = Machine.objects.get(name="Barbara")
        self.sh = ShiftRun.objects.get(line="Barbara", active=True)
        PartSpec.objects.update_or_create(key=self.sh.mo.part, defaults={"pleats": 30})
        self.t = timezone.now()

    def add(self, **kw):
        r = engine.execute("setupCheckSave", {"machine": "pleats", "design": "pleats", "action": "warn", "log": True, **kw}, self.ctx)
        self.assertTrue(r["ok"], r)
        return PlantSettings.load().config["setupChecks"][-1]

    def check(self, **vals):
        return sc.run(self.m, ShiftRun.objects.get(pk=self.sh.pk), {"vals": vals}, self.t)

    def test_pleat_count_against_the_design(self):
        self.add(name="Pleat count")
        self.assertTrue(self.check(pleats=30)[0]["ok"])
        r = self.check(pleats=32)[0]
        self.assertFalse(r["ok"])
        self.assertEqual((r["got"], r["want"]), ("32", "30"))
        self.assertEqual(self.check(), [])                     # the machine doesn't send it: nothing to say

    def test_tolerance_and_inches(self):
        with mock.patch.object(sc, "design_values", return_value={"wid": 249.0, "part": "X", "recipe": "X"}):
            self.add(machine="filterMm", design="wid", tol="2")
            self.assertTrue(self.check(filterMm=250.5)[0]["ok"])
            self.assertFalse(self.check(filterMm=252)[0]["ok"])
            PlantSettings.objects.filter(pk=1).update(config={**PlantSettings.load().config, "setupChecks": []})
            self.add(machine="filterMm", design="wid", tol="0.05", toInches=True)
            r = self.check(filterMm=9.8)[0]                       # 249 mm = 9.803 in
            self.assertTrue(r["ok"], r)

    def test_text_and_orientation(self):
        self.add(machine="recipe", design="part")
        self.assertTrue(self.check(recipe=self.sh.mo.part.lower())[0]["ok"])   # case doesn't matter
        self.assertFalse(self.check(recipe="AQ9999")[0]["ok"])
        self.assertIn("one is a number", engine.execute("setupCheckSave", {"machine": "pleats", "design": "ink.orient"}, self.ctx)["error"])
        self.assertIn("only applies to numbers", engine.execute("setupCheckSave", {"machine": "recipe", "design": "part", "tol": "1"}, self.ctx)["error"])

    def test_mismatch_periods_are_logged(self):
        self.add(name="Pleat count")
        self.check(pleats=32)
        self.check(pleats=32)
        e = MachineError.objects.get(source="setup")
        self.assertIsNone(e.end)
        self.assertIn("the machine has 32, the filter", e.text)
        self.check(pleats=33)                                  # another value: a new period
        self.assertEqual(MachineError.objects.filter(source="setup").count(), 2)
        self.check(pleats=30)                                  # matches: closed
        self.assertFalse(MachineError.objects.filter(source="setup", end__isnull=True).exists())
        from maintenance.errorlog import key
        self.assertEqual(key(e), "Setup: Pleat count")

    def test_during_a_changeover_the_next_mo_is_checked(self):
        nxt = MO.objects.filter(status="OPEN").exclude(pk=self.sh.mo_id).exclude(part=self.sh.mo.part).first()
        PartSpec.objects.update_or_create(key=nxt.part, defaults={"pleats": 44})
        ShiftRun.objects.filter(pk=self.sh.pk).update(state="changeover", co={"step": 2, "newMo": nxt.pk})
        self.add()
        r = self.check(pleats=44)[0]
        self.assertTrue(r["ok"])
        self.assertEqual(r["part"], nxt.part)

    def test_kiosk_warn_and_verify(self):
        c = self.add(name="Pleat count", action="verify")
        res = self.check(pleats=32)
        LineState.objects.update_or_create(machine=self.m, defaults={"feed": {"type": "db", "ok": True, "t": 0, "setup": res}})
        k = Client(HTTP_HX_REQUEST="true")
        k.post("/kiosk/do/station", {"line": "Barbara"})
        k.post("/api/hmi/login", json.dumps({"pin": "1111"}), content_type="application/json")
        r = k.get("/kiosk/v/controls").content.decode()
        self.assertIn("The machine's setup doesn't match the filter", r)
        self.assertIn("setupVerify", r)
        self.assertIn("Setup check: Pleat count", k.get("/kiosk/m/alarms").content.decode())
        k.post("/kiosk/do/setupVerify", {"id": c["id"]})
        self.assertNotIn("The machine's setup doesn't match", k.get("/kiosk/v/controls").content.decode())

    def test_admin_builder(self):
        a = Client(HTTP_HX_REQUEST="true")
        a.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        self.assertContains(a.get("/kiosk/v/admin?tab=setupchecks"), "Add a check")
        r = a.post("/kiosk/do/setupCheckSave", {"name": "Orientation", "machine": "ink.orient", "design": "ink.orient", "action": "verify",
                                                "log": "1", "on": "1", "lines": ["Barbara"]}).content.decode()
        self.assertIn("Orientation", r)
        c = PlantSettings.load().config["setupChecks"][0]
        self.assertEqual((c["lines"], c["action"], c["log"]), (["Barbara"], "verify", True))
        a.post("/kiosk/do/setupCheckDelete", {"id": c["id"]})
        self.assertEqual(PlantSettings.load().config["setupChecks"], [])
