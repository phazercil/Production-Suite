"""Scheduler: a part with 3 or more runs in the last 180 days, on any line, is planned at the rate those runs really
made (their OEE carried in), shown with the runs, OEE and speed it's based on; fewer runs, or the setting off: the
line's rated speed less its downtime %, as before."""
from datetime import timedelta

from django.core.cache import cache
from django.test import TestCase

from hmi.models import MoRun, PpmReading, ShiftRun
from plant.demo import seed_demo
from plant.models import MO, Machine, PlantSettings
from plant.util import now
from scheduler import runhist
from scheduler.engine import compute, load_world
from scheduler.models import Job


class RunHistoryTests(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.bar = Machine.objects.get(name="Barbara")
        self.sal = Machine.objects.get(name="Salvatore")
        ShiftRun.objects.filter(machine=self.bar).update(mo=None)
        Job.objects.all().delete()
        self.t = now() - timedelta(days=3)
        self.mo = MO.objects.create(number="900101", part="ZZ7000", qty=1200, status="OPEN", pleats=30)
        Job.objects.create(mo=self.mo, op="s1", machine=self.bar, req_start=now())

    def past_run(self, i, line, made=600, scrap=0, minutes=100, running=80, speed=150):
        """One past run: `minutes` production minutes, `running` of them running at `speed`."""
        a = self.t - timedelta(days=i)
        MoRun.objects.create(line=line.name, mo=f"80{i}", item="ZZ7000", qty=made, scrap=scrap, start_time=a, end_time=a + timedelta(minutes=minutes))
        PpmReading.objects.bulk_create([PpmReading(machine=line, line=line.name, t=a + timedelta(minutes=k + 1), ppm=speed if k < running else 0,
                                                   run=k < running, units=0) for k in range(minutes)])

    def job(self):
        return compute(load_world())["res"][f"{self.mo.id}__s1"]

    def test_planned_at_the_rate_the_runs_made(self):
        before = self.job()
        self.past_run(1, self.bar)
        self.past_run(2, self.bar)
        self.past_run(3, self.sal, made=500, scrap=50)              # any line
        cache.clear()
        h = runhist.estimates(["ZZ7000"])["ZZ7000"]
        self.assertEqual(h["runs"], 3)
        self.assertAlmostEqual(h["rate"], 1700 / 300 * 60)            # filters ÷ production minutes
        self.assertEqual(h["lines"], ["Barbara", "Salvatore"])
        self.assertIsNotNone(h["oee"])
        r = self.job()
        self.assertIn("Past runs: 3 runs of ZZ7000 (Barbara, Salvatore)", r["basis"])
        self.assertIn("OEE", r["basis"])
        self.assertNotEqual(round(r["runMin"]), round(before["runMin"]))
        self.assertAlmostEqual(r["runMin"], r["gross"] / h["rate"] * 60, delta=1)

    def test_fewer_than_three_runs_or_off_keeps_todays_estimate(self):
        before = self.job()
        self.past_run(1, self.bar)
        self.past_run(2, self.bar)
        cache.clear()
        self.assertEqual(round(self.job()["runMin"]), round(before["runMin"]))
        self.past_run(3, self.bar)
        st = PlantSettings.load()
        st.planner = {**st.planner, "runHistory": False}
        st.save()
        cache.clear()
        r = self.job()
        self.assertNotIn("Past runs", r["basis"])
        self.assertEqual(round(r["runMin"]), round(before["runMin"]))

    def test_oee_from_uptime_speed_and_good(self):
        rated = float(self.bar.ppm)
        for i in (1, 2, 3):
            self.past_run(i, self.bar, made=500, scrap=50, minutes=100, running=80, speed=rated / 2)
        cache.clear()
        h = runhist.estimates(["ZZ7000"])["ZZ7000"]
        self.assertEqual(h["oee"], round(0.8 * 0.5 * 0.9 * 100))     # uptime 80% × speed 50% × good 90%
        self.assertEqual(h["speed"], round(rated / 2))
