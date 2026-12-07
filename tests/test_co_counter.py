"""Changeover: a reminder to clear the machine's parts counter, and Finish waits until the machine's counter is seen
cleared (rule Clear the parts counter at a changeover: Check it's cleared / Remind only / Off)."""
from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone

from hmi import engine
from hmi.models import LineState, ShiftRun
from plant.demo import seed_demo
from plant.models import MO, Machine, Person, PlantSettings
from plant.util import ms


class CounterTests(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.m = Machine.objects.get(name="Barbara")
        self.m.feed_count_field, self.m.count_kind = "count", "total"
        self.m.save()
        self.sh = ShiftRun.objects.get(machine=self.m, active=True)
        self.mo = MO.objects.filter(status="OPEN").exclude(pk=self.sh.mo_id).first()
        now = timezone.now()
        self.sh.co = {"step": 3, "start": ms(now), "first": ms(now), "oldMo": self.sh.mo_id, "newMo": self.mo.pk, "done": [], "steps": []}
        self.sh.state, self.sh.mo, self.sh.last_count = "changeover", None, 500
        self.sh.save()
        LineState.objects.update_or_create(machine=self.m, defaults={"gap": 0, "last_tick": now})
        self.ctx = engine.Ctx(user=Person.objects.get(pin="1111"), line="Barbara")

    def finish(self):
        with mock.patch("hmi.commands.changeover.co_counts", return_value=(0, 0)):
            return engine.execute("coFinish", {"line": "Barbara"}, self.ctx)

    def test_finish_waits_until_the_counter_is_cleared(self):
        self.assertEqual(engine.counter_check(self.sh), {"cleared": False, "reads": 500})
        r = self.finish()
        self.assertFalse(r["ok"])
        self.assertIn("still reads 500", r["error"])
        sh = ShiftRun.objects.select_for_update().get(pk=self.sh.pk)
        engine.tick(self.m, {"ppm": 0, "count": 0}, timezone.now())   # the operator reset it on the machine
        sh.refresh_from_db()
        self.assertTrue(sh.co.get("cleared"))
        LineState.objects.filter(machine=self.m).update(gap=0, last_tick=timezone.now())
        r = self.finish()
        self.assertTrue(r["ok"], r)

    def test_changeover_screen_shows_it(self):
        from django.test import Client
        c = Client(HTTP_HX_REQUEST="true")
        c.post("/kiosk/do/station", {"line": "Barbara"})
        c.post("/kiosk/do/login", {"pin": "1111"})
        h = c.get("/kiosk/m/changeover").content.decode()
        self.assertIn("Clear the parts counter on Barbara", h)
        self.assertIn("still reads", h)

    def test_not_held_up_without_data_or_when_only_reminding(self):
        LineState.objects.filter(machine=self.m).update(gap=3)
        self.assertIsNone(engine.counter_check(self.sh))   # no readings: can't be checked
        LineState.objects.filter(machine=self.m).update(gap=0)
        st = PlantSettings.load()
        st.config["rules"]["coCounter"] = 1
        st.save()
        self.assertIsNone(engine.counter_check(ShiftRun.objects.get(pk=self.sh.pk)))
        self.assertTrue(self.finish()["ok"])
