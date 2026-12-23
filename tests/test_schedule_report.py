"""Scheduler › Report (time saved or lost against the plan), splitting an order's later stages with Stage 1, one run
history for every number of a design, and the message for a base number several filters share."""
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.utils import timezone

from hmi.models import MoRun, PpmReading
from plant.models import MO, FilterModel3D, Machine
from scheduler import report, runhist
from scheduler.engine import load_world, rate_for
from scheduler.models import Job

from .test_scheduler_end_split import Base
from .test_scheduler_split import post


class LaterStages(Base):
    def setUp(self):
        super().setUp()
        self.eb = Machine.objects.filter(stage="eb").first()
        MO.objects.filter(pk=self.mo.pk).update(ops={"s1": True, "eb": True}, stage_qty={"s1": 3000, "eb": 3000}, qty=3000)
        self.assertTrue(post(self.c, "/api/scheduler/job", {**self.body, "reqStart": self.now})["ok"])
        self.assertTrue(post(self.c, "/api/scheduler/job", {**self.body, "op": "eb", "machineId": self.eb.pk, "reqStart": self.now})["ok"])

    def split(self, **kw):
        return post(self.c, "/api/scheduler/job/split", {"key": self.key, "mode": "qty", "qty": 1000, **kw})

    def test_the_later_stage_splits_at_what_part_1_leaves_ready(self):
        r = self.split(park=True, also=True)
        self.assertTrue(r["ok"], r)
        self.assertEqual(len(r["also"]), 1)
        j = Job.objects.get(mo=self.mo, op="eb", part=1)
        self.assertEqual((j.split_mode, j.split_qty), ("qty", 1000))
        self.assertFalse(Job.objects.filter(mo=self.mo, part=2).exists())        # both rests are on hold
        held = self.c.get("/api/scheduler/state").json()["onHold"]
        self.assertEqual({h["op"]: h["left"] for h in held if h["mo"] == self.mo.number}, {"s1": 2000, "eb": 2000})

    def test_made_already_counts_as_ready(self):
        MO.objects.filter(pk=self.mo.pk).update(produced=500)
        self.assertTrue(self.split(also=True)["ok"])
        self.assertEqual(Job.objects.get(mo=self.mo, op="eb", part=1).split_qty, 1500)
        self.assertTrue(Job.objects.filter(mo=self.mo, op="eb", part=2).exists())   # not parked: right after its part 1

    def test_two_per_filter_makes_twice_as_many(self):
        MO.objects.filter(pk=self.mo.pk).update(stage_qty={"s1": 3000, "eb": 6000})
        self.split(also=True)
        self.assertEqual(Job.objects.get(mo=self.mo, op="eb", part=1).split_qty, 2000)

    def test_left_alone_unless_asked(self):
        self.split()
        self.assertEqual(Job.objects.get(mo=self.mo, op="eb", part=1).split_mode, "")
        r = post(self.c, "/api/scheduler/job/split", {"key": self.key, "mode": "operator", "also": True})
        self.assertFalse(r["ok"])


class Report(Base):
    def run_of(self, qty, minutes, stopped=0, readings=True):
        end = timezone.now().replace(second=0, microsecond=0) - timedelta(hours=1)
        start = end - timedelta(minutes=minutes)
        MoRun.objects.filter(line=self.m.name).delete()
        PpmReading.objects.filter(line=self.m.name).delete()
        MoRun.objects.create(line=self.m.name, mo=self.mo.number, item=self.mo.part, qty=qty, start_time=start, end_time=end)
        if readings:
            PpmReading.objects.bulk_create([PpmReading(machine=self.m, line=self.m.name, t=start + timedelta(minutes=i + 1), ppm=100, run=i >= stopped)
                                            for i in range(minutes)])
        # every minute counts as shift time and the plan is 600 an hour less 10%: the time of day doesn't matter
        with mock.patch("scheduler.engine.rate_for", return_value=(600, "600/hr")), \
             mock.patch("scheduler.engine.Calendar.between", side_effect=lambda m, s, e: [(s, e)]), \
             mock.patch("scheduler.report.load_world", side_effect=self.world):
            rows, _ = report.figures(start - timedelta(hours=1), timezone.now(), self.m.name)
        return rows

    def world(self):
        w = load_world()
        for m in w["cfg"]["machines"]:
            m["downtime"] = 10
        return w

    def test_faster_running_saves_and_stops_lose(self):
        r, = self.run_of(1080, 100, stopped=10)     # planned 1,080 ÷ 540 an hour = 120 min; took 100, stopped 10
        self.assertEqual((r["planMin"], r["workMin"], r["savedMin"]), (120, 100, 20))
        self.assertEqual((r["speed"], r["stops"]), (18, 2))   # 108 min at the planned speed, ran 90; 12 allowed, stopped 10

    def test_slower_is_lost_time(self):
        r, = self.run_of(540, 100, stopped=30)      # planned 60, took 100
        self.assertEqual((r["savedMin"], r["speed"], r["stops"]), (-40, -16, -24))
        g, = report.grouped([r], "line")
        self.assertEqual((g["saved"], g["pct"], g["noread"]), (-40, 60, 0))

    def test_no_readings_no_split(self):
        r, = self.run_of(540, 60, readings=False)
        self.assertEqual((r["savedMin"], r["speed"], r["stops"]), (0, None, None))
        self.assertEqual(report.grouped([r], "line")[0]["noread"], 1)

    def test_the_page_and_the_csv(self):
        self.run_of(540, 60)
        r = self.c.get("/scheduler/report/")
        self.assertContains(r, "Every run")
        self.assertContains(r, self.mo.number)
        self.assertIn(self.mo.number, self.c.get("/scheduler/report/?csv=1").content.decode())
        self.assertContains(self.c.get("/scheduler/report/?from=2020-01-01&to=2020-01-02"), "No MO run ended")


class OneDesign(Base):
    def design(self, pid, base, cust):
        return FilterModel3D.objects.create(pid=pid, part=pid, data={"part": pid, "info": {"base": base, "cust": cust}})

    def test_every_number_of_a_design_shares_its_history(self):
        self.design("AQ7700-P", "AQ7700", "MG7700")
        end = timezone.now() - timedelta(days=1)
        for i, item in enumerate(("AQ7700", "MG7700", "1MG7700")):
            e = end - timedelta(hours=3 * i)
            MoRun.objects.create(line=self.m.name, mo=f"H{i}", item=item, qty=600, start_time=e - timedelta(minutes=60), end_time=e)
            PpmReading.objects.bulk_create([PpmReading(machine=self.m, line=self.m.name, t=e - timedelta(minutes=k), ppm=100, run=True) for k in range(60)])
        cache.clear()
        h = runhist.estimates(["MG7700", "AQ7700", "MG7701"])
        self.assertEqual((h["MG7700"]["runs"], h["AQ7700"]["runs"]), (3, 3))
        self.assertNotIn("MG7701", h)
        self.assertIn("3 runs of AQ7700, MG7700", runhist.words("MG7700", h["MG7700"]))

    def test_a_shared_base_number_says_which_filters(self):
        self.design("AQ7800-Particulate", "AQ7800", "MG7800")
        self.design("AQ7800-HEPA", "AQ7800", "MG7800HP")
        w = load_world()
        m = next(x for x in w["cfg"]["machines"] if x["id"] == self.m.pk)
        notes = []
        rate_for({**m, "mode": "fixed"}, None, {"part": "AQ7800"}, notes)
        self.assertIn("base number of 2 filters", notes[-1]["text"])
        self.assertIn("AQ7800-HEPA (MG7800HP)", notes[-1]["text"])
