"""Reports: filters made and machine throughput (filters per running hour) by stage. Supervisor › Shift logs: OEE and
scrap % instead of uptime. The shift report: when the line first ran against the scheduled start."""
import json
from datetime import timedelta

from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from hmi.kscreen import first_start
from hmi.logoee import for_logs
from hmi.models import MoRun, PpmReading, QCCheck, ShiftRun
from plant.demo import seed_demo
from plant.models import Machine
from plant.util import shift_at
from reports import engine as reports


def ago(hours):
    """A time `hours` back and its day for the report. Just after midnight that would be yesterday while the report is
    for today, so the readings go in yesterday afternoon instead and the report is for that day."""
    now = timezone.now().replace(second=0, microsecond=0)
    t = now - timedelta(hours=hours)
    if timezone.localtime(t).date() != timezone.localdate():
        t = now - timedelta(hours=12)
    return t, f"day:{timezone.localtime(t).date().isoformat()}"


class StageTests(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)

    def test_filters_and_throughput_by_stage(self):
        wil = Machine.objects.get(name="William")       # Stage 2 · End Bands
        PpmReading.objects.filter(line="William").delete()
        t, day = ago(1)
        PpmReading.objects.bulk_create([PpmReading(machine=wil, line="William", t=t + timedelta(minutes=i), ppm=6, units=6 if i < 30 else 0,
                                                   run=i < 30) for i in range(40)])
        T = reports.report("plant", day)["total"]
        st = {x["stage"]: x for x in T["byStage"]}
        self.assertEqual(st["eb"]["label"], "Stage 2 · End Bands")
        self.assertEqual((st["eb"]["units"], st["eb"]["perHr"]), (180, 360))   # 180 filters in 30 running minutes
        self.assertIn("s1", st)
        self.assertEqual(sum(x["units"] for x in T["byStage"]), T["units"])


class ShiftLogTests(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.sh = ShiftRun.objects.filter(line="Barbara").exclude(count=0).order_by("-start").first()

    def test_oee_and_scrap_pct(self):
        sh = self.sh
        ShiftRun.objects.filter(pk=sh.pk).update(count=1000, uptime=80)
        sh.refresh_from_db()
        PpmReading.objects.filter(shift=sh).delete()
        rated = float(sh.machine.ppm)
        PpmReading.objects.bulk_create([PpmReading(machine=sh.machine, line="Barbara", shift=sh, t=sh.start + timedelta(minutes=i + 1),
                                                   ppm=rated / 2, run=True) for i in range(10)])
        QCCheck.objects.filter(shift=sh).delete()
        MoRun.objects.filter(shift=sh).update(scrap=0)
        MoRun.objects.create(shift=sh, line="Barbara", mo="1", item="X", qty=500, scrap=100, start_time=sh.start, end_time=sh.start + timedelta(hours=1))
        f = for_logs([sh])[sh.pk]
        self.assertEqual((f["scrapPct"], f["oee"]), (10.0, round(0.8 * 0.5 * 0.9 * 100)))
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        r = c.get(f"/supervisor/?tab=logs&line=Barbara&from={timezone.localtime(sh.start).date()}&to={timezone.localdate()}").content.decode()
        self.assertIn(">OEE</th>", r)
        self.assertIn(">Scrap</th>", r)
        self.assertNotIn('class="n">Uptime</th>', r)
        self.assertIn("10.0%", r)
        csv = c.get(f"/supervisor/?tab=logs&line=Barbara&from={timezone.localtime(sh.start).date()}&to={timezone.localdate()}&csv=1").content.decode()
        self.assertIn("OEE %,Scrap %", csv)


class FirstStartTests(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.m = Machine.objects.get(name="Salvatore")
        day = timezone.localtime().replace(hour=7, minute=30, second=0, microsecond=0) - timedelta(days=7)
        while day.weekday() > 4:   # a weekday the demo's 1st shift works
            day -= timedelta(days=1)
        from plant.util import from_ms, ms
        w = shift_at(ms(day))
        self.sched = from_ms(w["s"])
        PpmReading.objects.filter(line="Salvatore", t__gte=self.sched - timedelta(hours=4), t__lte=self.sched + timedelta(hours=3)).delete()
        self.sh = ShiftRun.objects.create(machine=self.m, line="Salvatore", shift_name=w["name"], start=self.sched,
                                          end=self.sched + timedelta(hours=2), active=False)

    def readings(self, start, n, run):
        PpmReading.objects.bulk_create([PpmReading(machine=self.m, line="Salvatore", shift=self.sh if start + timedelta(minutes=i + 1) > self.sched else None,
                                                   t=start + timedelta(minutes=i + 1), ppm=150 if run else 0, run=run) for i in range(n)])

    def test_late(self):
        self.readings(self.sched, 56, False)
        self.readings(self.sched + timedelta(minutes=56), 30, True)
        s = first_start(self.sh)
        self.assertEqual(s["late"], 56)
        self.assertIn("56 min late against the", s["words"])

    def test_early(self):
        self.readings(self.sched - timedelta(minutes=30), 10, False)
        self.readings(self.sched - timedelta(minutes=20), 60, True)     # running 20 minutes before the shift began
        s = first_start(self.sh)
        self.assertEqual(s["late"], -20)
        self.assertIn("20 min early", s["words"])

    def test_on_the_report(self):
        self.readings(self.sched + timedelta(minutes=10), 30, True)
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        r = c.get(f"/supervisor/log/{self.sh.pk}/").content.decode()
        self.assertIn("First running", r)
        self.assertIn("10 min late", r)


class RecipeAndSpeedLossTests(TestCase):
    """Reports: filters made with each recipe loaded, and the filters slow running cost (the running minutes'
    shortfall against the target speed)."""
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)

    def test_by_recipe_and_lost_to_speed(self):
        wil = Machine.objects.get(name="William")
        PpmReading.objects.filter(line="William").delete()
        t, day = ago(1)
        PpmReading.objects.bulk_create([PpmReading(machine=wil, line="William", t=t + timedelta(minutes=i), ppm=6, units=6, run=True,
                                                   recipe="R7" if i < 20 else "R9") for i in range(30)])
        T = reports.report("plant", day)["total"]
        rows = {(x["line"], x["recipe"]): x for x in T["byRecipe"]}
        self.assertEqual((rows[("William", "R7")]["units"], rows[("William", "R7")]["perHr"]), (120, 360))
        self.assertEqual(rows[("William", "R9")]["units"], 60)
        self.assertIn("lostSpeed", T)


class ByPartTests(TestCase):
    """Reports: each filter number, and the ones running slower than their speed goal (most filters lost first)."""
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)

    def test_by_filter_and_slow_ones(self):
        from plant.models import PartSpec
        bar = Machine.objects.get(name="Barbara")
        Machine.objects.filter(pk=bar.pk).update(ppm=300, speed_unit="ppm")
        PartSpec.objects.update_or_create(key="BP30", defaults={"pleats": 30})
        PartSpec.objects.update_or_create(key="BP20", defaults={"pleats": 20, "speed": 200})
        t, day = ago(2)
        PpmReading.objects.filter(line="Barbara", t__gte=t).delete()
        MoRun.objects.create(line="Barbara", mo="880001", item="BP30", qty=200, start_time=t, end_time=t + timedelta(minutes=30))
        MoRun.objects.create(line="Barbara", mo="880002", item="BP20", qty=300, start_time=t + timedelta(minutes=30), end_time=t + timedelta(minutes=60))
        PpmReading.objects.bulk_create(
            [PpmReading(machine=bar, line="Barbara", t=t + timedelta(minutes=i, seconds=30), ppm=240, units=8, run=True) for i in range(30)]       # BP30: 240 of 300
            + [PpmReading(machine=bar, line="Barbara", t=t + timedelta(minutes=30 + i, seconds=30), ppm=200, units=10, run=True) for i in range(30)])  # BP20: its own 200
        T = reports.report("line:Barbara", day)["total"]
        rows = {x["part"]: x for x in T["byPart"]}
        self.assertEqual((rows["BP30"]["units"], rows["BP30"]["speed"], rows["BP30"]["target"], rows["BP30"]["speedPct"]), (240, 240, 300, 80))
        self.assertEqual(rows["BP30"]["lostSpeed"], 60)                       # 30 min × 10 a minute = 300, made 240
        self.assertEqual((rows["BP20"]["target"], rows["BP20"]["speedPct"]), (200, 100))
        slow = [x["part"] for x in T["slowParts"]]
        self.assertIn("BP30", slow)
        self.assertNotIn("BP20", slow)
