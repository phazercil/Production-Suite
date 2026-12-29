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

    def test_lifetime_counter_is_not_checked_or_reminded(self):
        # Barbara's counter is the machine's lifetime total: operators can't clear it, so Finish isn't held up
        Machine.objects.filter(pk=self.m.pk).update(count_kind="lifetime")
        self.sh.refresh_from_db()
        self.assertIsNone(engine.counter_check(self.sh))
        self.assertTrue(self.finish()["ok"])

    def test_a_lifetime_tag_is_known_by_its_name(self):
        """Salvatore's count is read from SALV_lifetime_count, but the machine was never set to a lifetime total."""
        def wired(tag):
            Machine.objects.filter(pk=self.m.pk).update(count_kind="total", feed_src={"slotWhere": {"count": [{"col": "source", "val": tag}]}})
            return ShiftRun.objects.get(pk=self.sh.pk)
        self.assertFalse(engine.counter_check(wired("SALV_batch_count"))["cleared"])   # one they can clear: still checked
        self.assertIsNone(engine.counter_check(wired("SALV_lifetime_count")))
        self.assertTrue(self.finish()["ok"])

    def test_lifetime_counter_screen_has_no_clear_step(self):
        from django.test import Client
        Machine.objects.filter(pk=self.m.pk).update(count_kind="lifetime")
        c = Client(HTTP_HX_REQUEST="true")
        c.post("/kiosk/do/station", {"line": "Barbara"})
        c.post("/kiosk/do/login", {"pin": "1111"})
        self.assertNotIn("Clear the parts counter on Barbara", c.get("/kiosk/m/changeover").content.decode())


class CounterResetTests(TestCase):
    """A running total that goes down was reset (or rolled over): what it reads now was made since the reset."""
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.m = Machine.objects.get(name="Barbara")
        Machine.objects.filter(pk=self.m.pk).update(feed_count_field="count", count_kind="lifetime", count_from_speed=False)
        self.m.refresh_from_db()

    def test_counts_after_a_reset(self):
        t = timezone.now().replace(second=0, microsecond=0)
        for i, c in enumerate([1000, 1010, 4, 9]):
            engine.tick(self.m, {"ppm": 300, "count": c}, t + timezone.timedelta(minutes=i))
        from hmi.models import PpmReading
        times = [t + timezone.timedelta(minutes=i) for i in range(4)]
        made = [PpmReading.objects.filter(machine=self.m, t=x).order_by("-id").values_list("units", flat=True).first() for x in times]
        self.assertEqual(made, [0, 10, 4, 5])   # (each minute's own reading: a shift change in between doesn't matter)

    def _made(self, counts):
        from hmi.models import PpmReading
        t = timezone.now().replace(second=0, microsecond=0)
        times = [t + timezone.timedelta(minutes=i) for i in range(len(counts))]
        for x, c in zip(times, counts):
            engine.tick(self.m, {"ppm": 300, "count": c}, x)
        return [PpmReading.objects.filter(machine=self.m, t=x).order_by("-id").values_list("units", flat=True).first() for x in times]

    def test_a_short_glitch_to_zero_is_not_the_lifetime_total(self):
        # a logger restarting sends 0 for a minute, then the true total again: only the 10 new filters count
        self.assertEqual(self._made([14300900, 0, 14300910]), [0, 0, 10])
        self.assertEqual(self._made([14300920, 0, 0, 14300935, 14300940]), [10, 0, 0, 15, 5])

    def test_a_glitch_to_a_low_value_is_not_counted_either(self):
        self.assertEqual(self._made([50000, 50020, 3, 50030]), [0, 20, 3, 7])

    def test_rewiring_the_counter_starts_afresh(self):
        # wired to the speed's column first, then to the lifetime counter's own rows: that jump isn't filters made
        sh = ShiftRun.objects.get(machine=self.m, active=True)
        ShiftRun.objects.filter(pk=sh.pk).update(last_count=300)
        Machine.objects.filter(pk=self.m.pk).update(feed_type="db", feed_src={"db": "machines", "table": "report", "orderCol": "id"})
        admin = engine.Ctx(user=Person.objects.get(pin="9999"))
        engine.execute("lineSet", {"id": "Barbara", "f": "feed.countField", "v": "reportedvalue"}, admin)
        self.assertIsNone(ShiftRun.objects.get(pk=sh.pk).last_count)
        ShiftRun.objects.filter(pk=sh.pk).update(last_count=300)
        engine.execute("lineSet", {"id": "Barbara", "f": "rated", "v": "400"}, admin)   # not about the counter: kept
        self.assertEqual(ShiftRun.objects.get(pk=sh.pk).last_count, 300)

    def test_card_warns_when_speed_and_counter_share_a_row(self):
        from hmi.machinedata import mixed_inputs
        m = Machine.objects.get(pk=self.m.pk)
        m.feed_type, m.feed_ppm_field, m.feed_count_field = "db", "reportedvalue", "reportedvalue"
        m.feed_src = {"db": "machines", "table": "report", "orderCol": "id"}
        self.assertEqual(mixed_inputs(m), ["ppm", "count"])   # neither can tell its rows from the other's
        m.feed_src["slotWhere"] = {"ppm": [{"col": "source", "val": "BARB_ppm"}], "count": [{"col": "source", "val": "BARB_filter_count"}]}
        self.assertEqual(mixed_inputs(m), [])
        m.uptime_src = {"type": "feed", "field": "reportedvalue"}   # the run signal with no filter of its own: mixed again
        self.assertEqual(mixed_inputs(m), ["run"])
        from hmi import machinedata
        from hmi.integrations import ConnError
        with self.assertRaisesRegex(ConnError, "Not counted: run signal"):
            machinedata.fetch_feed(m, {}, 0)   # nothing is logged while the inputs would read each other's rows


class ChangeoverGoalTests(TestCase):
    """Admin › Machines: the changeover goal can be set there too (it was only on Scheduler › Lines & Shifts)."""
    def test_set_in_admin_machines(self):
        cache.clear()
        seed_demo(reset=True)
        admin = engine.Ctx(user=Person.objects.get(pin="9999"))
        self.assertTrue(engine.execute("lineSet", {"id": "Barbara", "f": "changeover", "v": "25"}, admin)["ok"])
        self.assertEqual(Machine.objects.get(name="Barbara").changeover_min, 25)
        self.assertFalse(engine.execute("lineSet", {"id": "Barbara", "f": "changeover", "v": "-5"}, admin)["ok"])
        from django.test import Client
        import json
        c = Client(HTTP_HX_REQUEST="true")
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        self.assertIn('"f": "changeover"', c.get("/kiosk/v/admin?tab=machines").content.decode())
