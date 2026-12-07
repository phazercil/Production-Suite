"""Supervisor › Line status "target so far": per line from the rated speed × efficiency, its own 30-day average, or a
filters-per-minute rate set in Admin › Rules."""
import json
from datetime import timedelta

from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from hmi import engine, targets
from hmi.models import PpmReading, ShiftRun
from plant.demo import seed_demo
from plant.models import Machine, Person


class TargetTests(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.lead = engine.Ctx(user=Person.objects.get(pin="9999"))
        self.m = Machine.objects.get(name="Barbara")
        self.now = timezone.now()

    def target(self, sched=100, per=20.0, eff=85):
        return targets.target_so_far(None, self.m, sched, engine.config(), self.now, per, eff)

    def test_rated_by_default(self):
        self.assertEqual(self.target(), round(100 * self.m.ppm / 20 * 0.85))

    def test_a_set_rate(self):
        self.assertFalse(engine.execute("targetSet", {"m": "Barbara", "mode": "set", "fpm": ""}, self.lead)["ok"])   # needs a rate
        self.assertFalse(engine.execute("targetSet", {"m": "Nowhere", "mode": "set", "fpm": "9"}, self.lead)["ok"])
        self.assertTrue(engine.execute("targetSet", {"m": "Barbara", "mode": "set", "fpm": "9.5"}, self.lead)["ok"])
        self.assertEqual(self.target(), 950)

    def test_its_average(self):
        sh = ShiftRun.objects.filter(machine=self.m).exclude(shift_name="No shift").first()
        PpmReading.objects.filter(line="Barbara").delete()
        for i in range(10):   # 10 scheduled minutes, 60 filters: 6 a minute (a break minute doesn't count)
            PpmReading.objects.create(line="Barbara", shift=sh, t=self.now - timedelta(hours=1, minutes=i), ppm=180, units=6)
        PpmReading.objects.create(line="Barbara", shift=sh, t=self.now - timedelta(hours=2), ppm=0, units=0, planned=True)
        self.assertEqual(targets.average_fpm("Barbara", self.now), 6.0)
        engine.execute("targetSet", {"m": "Barbara", "mode": "avg"}, self.lead)
        self.assertEqual(self.target(sched=50), 300)

    def test_rules_tab_shows_it(self):
        c = Client(HTTP_HX_REQUEST="true")
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        h = c.get("/kiosk/v/admin?tab=rules").content.decode()
        self.assertIn("Target so far", h)
        self.assertIn("Expected efficiency", h)
        self.assertIn('"c": "targetSet"', h)
