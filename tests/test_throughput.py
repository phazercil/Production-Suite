"""OEE's performance is throughput (filters made against what the rated speed makes of each filter), with speed beside
it; scrap logged during a run counts before the run is closed, and End shift keeps the run's scrap."""
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone

from hmi.models import MoRun, PpmReading, ShiftRun
from plant.demo import seed_demo
from plant.models import Machine, PartSpec


class ThroughputTests(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        Machine.objects.filter(name="Barbara").update(ppm=300, speed_unit="ppm")
        PartSpec.objects.update_or_create(key="TP100", defaults={"pleats": 50})
        PartSpec.objects.update_or_create(key="TP200", defaults={"pleats": 100})
        ShiftRun.objects.filter(line="Barbara", active=True).update(mo=None)   # only the runs made here
        PpmReading.objects.all().delete()
        MoRun.objects.all().delete()
        self.a = timezone.now().replace(minute=0, second=0, microsecond=0) - timedelta(hours=3)

    def run_part(self, part, start, minutes, ppm, units):
        s = self.a + timedelta(minutes=start)
        for i in range(minutes):
            PpmReading.objects.create(line="Barbara", t=s + timedelta(minutes=i), ppm=ppm, units=units, run=True)
        MoRun.objects.create(line="Barbara", mo=part, item=part, qty=minutes * units, start_time=s, end_time=s + timedelta(minutes=minutes))

    def summary(self):
        from reports import engine as rep
        with mock.patch.object(rep, "planned_minutes", return_value=60.0):
            tot, _ = rep.summarize({"level": "line", "line": "Barbara"}, self.a, self.a + timedelta(hours=1), 10, with_rows=False)
        return tot

    def test_speed_and_throughput_side_by_side(self):
        # 50-pleat filter at full speed: 300 P/m makes 6 a minute; it made 5 → speed 100%, throughput 83.3%
        self.run_part("TP100", 0, 10, 300, 5)
        # 100-pleat filter slowed to 240 P/m: 3 a minute at the rated speed; it made 2 → speed 80%, throughput 66.7%
        self.run_part("TP200", 10, 10, 240, 2)
        t = self.summary()
        self.assertEqual(t["perf"], 90.0)                          # (300 + 240) / 2 against 300
        self.assertEqual(t["tput"], round(100 * 70 / 90, 1))       # 50 + 20 made of 60 + 30 ideal
        self.assertEqual(t["oeeBasis"], "throughput")
        self.assertEqual(t["oee"], round(t["avail"] * t["tput"] * t["quality"] / 10000, 1))

    def test_no_pleat_count_falls_back_to_speed(self):
        self.run_part("NOSPEC", 0, 10, 300, 5)
        t = self.summary()
        self.assertIsNone(t["tput"])
        self.assertEqual(t["oeeBasis"], "speed")
        self.assertEqual(t["oee"], round(t["avail"] * t["perf"] * t["quality"] / 10000, 1))

    def test_scrap_during_a_run_counts_before_it_is_closed_and_end_shift_keeps_it(self):
        from hmi import engine
        from hmi.models import QCCheck
        from plant.models import Person
        sh = ShiftRun.objects.get(line="Barbara", active=True)
        from plant.models import MO
        mo = MO.objects.filter(status="OPEN").first()
        ShiftRun.objects.filter(pk=sh.pk).update(mo=mo, mo_start=self.a)
        for i in range(10):
            PpmReading.objects.create(line="Barbara", shift=sh, t=self.a + timedelta(minutes=i), ppm=300, units=5, run=True)
        QCCheck.objects.create(shift=sh, line="Barbara", mo=mo.number, t=self.a + timedelta(minutes=5), scrap=4, passed=True)
        self.assertEqual(self.summary()["scrap"], 4)   # the run is still going: its scrap counts already
        Machine.objects.filter(name="Barbara").update(feed_count_field="")   # (no counter: End shift doesn't ask for it)
        r = engine.execute("endShift", {"issues": "", "rolls": 1}, engine.Ctx(user=Person.objects.get(pin="9999"), line="Barbara"))
        self.assertTrue(r["ok"], r)
        self.assertEqual(MoRun.objects.get(shift=sh).scrap, 4)   # End shift keeps the run's scrap
