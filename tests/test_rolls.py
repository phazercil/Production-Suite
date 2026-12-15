"""Media rolls: the Scheduler plans how many rolls an order should take; operators log the rolls they used when they
end the order at a changeover or end their shift with it running. Each entry adds to the order's total."""
from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from hmi import engine
from hmi.models import MoRun, ShiftRun
from plant.demo import seed_demo
from plant.models import MO, Person, PlantSettings


class RollsTests(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.sh = ShiftRun.objects.get(line="Barbara", active=True)
        self.mo = self.sh.mo
        self.lead = Person.objects.get(pin="9999")

    def cmd(self, c, p):
        return engine.execute(c, p, engine.Ctx(user=self.lead, line="Barbara", t=timezone.now()))

    def set_rule(self, v):
        s = PlantSettings.load()
        s.config["rules"]["rollsLog"] = v
        s.save()
        cache.clear()

    def test_end_order_needs_rolls_and_adds_them(self):
        self.assertTrue(self.cmd("coOpen", {})["ok"])
        r = self.cmd("coEnd", {"checks": [True] * 10, "qty": 10})
        self.assertFalse(r["ok"])
        self.assertIn("media rolls", r["error"])
        for bad in ("1.5", "-1", "abc", "5000"):
            self.assertFalse(self.cmd("coEnd", {"checks": [True] * 10, "qty": 10, "rolls": bad})["ok"], bad)
        self.assertTrue(self.cmd("coEnd", {"checks": [True] * 10, "qty": 10, "rolls": "3"})["ok"])
        self.assertEqual(MO.objects.get(pk=self.mo.pk).rolls_used, 3)
        self.assertEqual(MoRun.objects.filter(mo=self.mo.number).latest("id").rolls, 3)

    def test_end_shift_adds_to_the_total(self):
        MO.objects.filter(pk=self.mo.pk).update(rolls_used=4, rolls_plan=10)
        self.assertFalse(self.cmd("endShift", {"issues": ""})["ok"])
        self.assertTrue(self.cmd("endShift", {"issues": "", "rolls": 2, "endRoll": "R1"})["ok"])
        mo = MO.objects.get(pk=self.mo.pk)
        self.assertEqual((mo.rolls_used, mo.rolls_plan), (6, 10))
        self.assertEqual(MoRun.objects.filter(mo=self.mo.number).latest("id").rolls, 2)

    def test_optional_when_the_rule_is_off(self):
        self.set_rule(0)
        self.assertTrue(self.cmd("endShift", {"issues": ""})["ok"])
        self.assertEqual(MO.objects.get(pk=self.mo.pk).rolls_used, 0)
        self.assertIsNone(MoRun.objects.filter(mo=self.mo.number).latest("id").rolls)

    def test_kiosk_forms_show_the_field(self):
        MO.objects.filter(pk=self.mo.pk).update(rolls_used=4, rolls_plan=10)
        c = Client(HTTP_HX_REQUEST="true")
        c.post("/kiosk/do/station", {"line": "Barbara"})
        c.post("/kiosk/do/login", {"pin": "9999"})
        h = c.get("/kiosk/m/end").content.decode()
        self.assertIn('name="rolls"', h)
        self.assertIn("4 of 10 planned", h)

    def test_scheduler_plans_rolls(self):
        from scheduler.views import _mo_fields
        from plant.api import BadRequest
        mo = MO.objects.get(pk=self.mo.pk)
        _mo_fields(mo, {"rollsPlan": "12"})
        self.assertEqual(mo.rolls_plan, 12)
        _mo_fields(mo, {"rollsPlan": ""})
        self.assertIsNone(mo.rolls_plan)
        for bad in ("2.5", "-1"):
            with self.assertRaises(BadRequest):
                _mo_fields(mo, {"rollsPlan": bad})
