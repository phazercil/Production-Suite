"""Machine speed units: pleats per minute, linear mm per second, parts per minute."""
from django.test import Client, TestCase

from plant import units
from plant.demo import seed_demo
from plant.models import Machine
from scheduler.engine import rate_for


class UnitTests(TestCase):
    def test_per_part(self):
        spec = {"pleats": 30, "ph": 1.0}
        self.assertEqual(units.per_part({"unit": "ppm"}, spec), 30)
        self.assertEqual(units.per_part({"unit": "ppm"}, spec, pleats=20), 20)          # a run's own pleat count
        self.assertEqual(units.per_part({"unit": "pcs"}, spec), 1)
        belt = {"unit": "mms", "gap": 20}
        size = {**spec, "wid": 260 / 25.4, "len": 206.7 / 25.4}
        self.assertAlmostEqual(units.per_part(belt, size), 280 / 60)                       # the filter's width + the gap
        self.assertAlmostEqual(units.per_part({**belt, "travel": "len"}, size), 226.7 / 60)
        self.assertAlmostEqual(units.per_part({"unit": "mms", "mmPerPart": 300}, spec), 5)
        self.assertEqual(units.per_part(belt, {**size, "wid": None}), 0)                 # no width on file: unknown, not its length
        self.assertEqual(units.short({"unit": "nope"}), "P/m")

    def test_scheduler_rate(self):
        mo = {"part": "MG3045", "pleats": 30}
        item = {"pleats": 30}
        self.assertEqual(rate_for({"stage": "s1", "mode": "fixed", "ppm": 180, "unit": "ppm"}, item, mo)[0], 180 * 60 / 30)
        self.assertEqual(rate_for({"stage": "s1", "mode": "fixed", "ppm": 12, "unit": "pcs"}, item, mo)[0], 720)
        r, basis = rate_for({"stage": "s1", "mode": "fixed", "ppm": 50, "unit": "mms", "mmPerPart": 250}, item, mo)
        self.assertAlmostEqual(r, 50 * 3600 / 250)
        self.assertIn("mm/s", basis)


class AdminUnitTests(TestCase):
    def setUp(self):
        seed_demo(reset=True)
        self.c = Client(HTTP_HX_REQUEST="true")
        self.c.post("/kiosk/do/login", {"pin": "9999"})

    def set(self, f, v):
        return self.c.post("/kiosk/do/run", {"c": "lineSet", "id": "Barbara", "f": f, "v": v})

    def test_set_in_admin_machines(self):
        r = self.c.get("/kiosk/v/admin?tab=machines")
        self.assertContains(r, "Linear mm per second")
        self.set("unit", "mms")
        self.set("mmpp", "420")
        m = Machine.objects.get(name="Barbara")
        self.assertEqual((m.speed_unit, m.mm_per_part, m.speed_short), ("mms", 420, "mm/s"))
        self.set("unit", "furlongs")
        self.assertEqual(Machine.objects.get(name="Barbara").speed_unit, "mms")
        self.set("mmpp", "")
        self.assertIsNone(Machine.objects.get(name="Barbara").mm_per_part)
        r = self.c.get("/kiosk/v/status")
        self.assertContains(r, "mm/s")


class CountingTests(TestCase):
    def test_speed_turns_into_parts_in_the_machines_unit(self):
        from hmi import engine
        from hmi.models import ShiftRun
        seed_demo(reset=True)
        sh = ShiftRun.objects.select_related("machine", "mo").get(line="Barbara", active=True)
        pleats = engine.spec_for(sh.mo.part)["pleats"]
        self.assertEqual(engine.pleats_for(sh), pleats)
        Machine.objects.filter(pk=sh.machine_id).update(speed_unit="pcs")
        sh = ShiftRun.objects.select_related("machine", "mo").get(pk=sh.pk)
        self.assertEqual(engine.pleats_for(sh), 1)
        Machine.objects.filter(pk=sh.machine_id).update(speed_unit="mms", mm_per_part=600)
        sh = ShiftRun.objects.select_related("machine", "mo").get(pk=sh.pk)
        self.assertEqual(engine.pleats_for(sh), 10)                 # 600 mm per part at mm/s: 10 speed-minutes


class BeltLine(TestCase):
    """John Sr: an end band machine whose filters ride a belt. Its rate is belt speed ÷ (filter width + gap)."""

    def setUp(self):
        from django.core.cache import cache

        from scheduler import engine as sched

        from .test_viewer_stages import filt
        cache.clear()
        seed_demo(reset=True)
        sched._OWN["t"] = 0
        filt("BELT1", mw=257.0)                       # 257 media + 2 × 1.5 side bands = 260 wide; 240 pack + 3 end bands = 243 long
        self.m = Machine.objects.get(name="Salvatore")
        Machine.objects.filter(pk=self.m.pk).update(stage="eb", operated=True, speed_unit="mms", ppm=30, rate=999, mm_per_part=None)

    def rate(self, part="2BELT1"):
        from scheduler.engine import load_world
        m = next(x for x in load_world()["cfg"]["machines"] if x["id"] == self.m.pk)
        notes = []
        r, basis = rate_for(m, None, {"part": part}, notes)
        return r, basis, [n["code"] for n in notes]

    def test_the_scheduler_times_a_stage_2_belt_line_by_width_and_gap(self):
        r, basis, notes = self.rate()
        self.assertAlmostEqual(r, 30 * 3600 / 280, places=1)
        self.assertIn("filter width 260 + gap 20", basis)
        self.assertEqual(notes, [])                                                     # not the line's /hr rate, no pleat count wanted

    def test_the_toggle_and_the_belts_own_maximum_gap(self):
        c = Client(HTTP_HX_REQUEST="true")
        c.post("/kiosk/do/login", {"pin": "9999"})
        self.assertContains(c.get("/kiosk/v/admin?tab=machines"), "Size of the filter along the belt of Salvatore")
        c.post("/kiosk/do/run", {"c": "lineSet", "id": "Salvatore", "f": "travel", "v": "len"})
        Machine.objects.filter(pk=self.m.pk).update(feed_src={"belt": {"on": True, "minGap": 10, "maxGap": 17}})
        r, basis, _ = self.rate()
        self.assertAlmostEqual(r, 30 * 3600 / 260, places=1)
        self.assertIn("filter length 243 + gap 17", basis)
        c.post("/kiosk/do/run", {"c": "lineSet", "id": "Salvatore", "f": "travel", "v": "height"})
        self.assertEqual(Machine.objects.get(pk=self.m.pk).travel_side, "len")

    def test_no_size_on_file_is_an_error_not_a_guess(self):
        r, basis, notes = self.rate("NOPE9")
        self.assertEqual((r, notes), (0, ["no-size"]))
        self.assertIn("no width on file", basis)

    def test_the_budget_shows_the_same_speed(self):
        from django.utils import timezone

        from labor.sync import line_rate
        from plant.models import MO
        from plant.util import Catalog
        from scheduler.models import Job
        m = Machine.objects.get(pk=self.m.pk)
        Job.objects.filter(machine=m).delete()
        self.assertEqual(line_rate(m, Catalog())[0], 0)
        mo = MO.objects.create(number="770009", part="BELT1", qty=100, status="OPEN")
        Job.objects.create(mo=mo, op="eb", machine=m, req_start=timezone.now())
        self.assertEqual(line_rate(m, Catalog())[0], round(30 * 3600 / 280))
