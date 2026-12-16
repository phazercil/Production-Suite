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
        self.assertEqual(t["fpm"], 3.5)                           # 70 filters in 20 running minutes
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
        r = engine.execute("endShift", {"issues": "", "rolls": 1, "endRoll": "R1"}, engine.Ctx(user=Person.objects.get(pin="9999"), line="Barbara"))
        self.assertTrue(r["ok"], r)
        self.assertEqual(MoRun.objects.get(shift=sh).scrap, 4)   # End shift keeps the run's scrap


class OwnSpeedAndPleatsTests(ThroughputTests):
    """A filter's own speed (Part data) overrides the machine's rated speed; the pleat count the machine reports
    overrides Part data's for throughput."""
    def test_own_speed_is_the_target(self):
        PartSpec.objects.filter(key="TP200").update(speed=240)
        # 100 pleats at its own 240 P/m: 2.4 a minute is 100%; it ran at 240 and made 2 → speed 100%, throughput 83.3%
        self.run_part("TP200", 0, 10, 240, 2)
        t = self.summary()
        self.assertEqual(t["perf"], 100.0)
        self.assertEqual(t["tput"], round(100 * 20 / 24, 1))

    def test_the_machines_pleat_count_wins(self):
        # Part data says 50 pleats, the machine says it's set to 60: 300 ÷ 60 = 5 a minute, and it made 5 → 100%
        self.run_part("TP100", 0, 10, 300, 5)
        PpmReading.objects.update(pleats=60)
        self.assertEqual(self.summary()["tput"], 100.0)

    def test_the_minute_keeps_the_reported_pleats_and_the_scheduler_uses_the_own_speed(self):
        from hmi import engine
        from scheduler import engine as sched
        m = Machine.objects.get(name="Barbara")
        engine.tick(m, {"ppm": 300, "pleats": "64"}, timezone.now())
        self.assertEqual(PpmReading.objects.filter(line="Barbara").latest("t").pleats, 64)
        PartSpec.objects.filter(key="TP200").update(speed=240)
        sched._OWN["t"] = 0   # (read again now)
        mm = {"stage": "s1", "mode": "fixed", "ppm": 300, "unit": "ppm"}
        rate, basis = sched.rate_for(mm, {"pleats": 100}, {"part": "TP200"})
        self.assertEqual(rate, 240 * 60 / 100)
        self.assertIn("this filter's own speed", basis)
        self.assertEqual(sched.rate_for(mm, {"pleats": 50}, {"part": "TP100"})[0], 300 * 60 / 50)

    def test_shown_not_set_in_parts_and_specs(self):
        import json

        from django.test import Client
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        keys = list(PartSpec.objects.order_by("key").values_list("key", flat=True))[:500]
        post = {"action": "partsSave", "k": keys, "speed": ["240" if k == "TP200" else "" for k in keys]}
        for f in ("pleats", "len", "wid", "ph", "sb", "tol", "rev", "media"):
            post[f] = [("" if getattr(p, f) is None else str(getattr(p, f))) for p in [PartSpec.objects.get(key=k) for k in keys]]
        r = c.post("/quality/?tab=parts", post)
        self.assertEqual(r.status_code, 302, r.content.decode()[:300])
        self.assertIsNone(PartSpec.objects.get(key="TP200").speed)   # speeds are set in the Filter catalog only
        self.assertIn("Own speed", c.get("/quality/?tab=parts").content.decode())   # shown here, read-only


class PleatsFilterTests(TestCase):
    """Pleats per filter can have its own filter in the Connector builder, like the other inputs, so a table that keeps
    one value per row (source = BARB_pleats_per_filter) reads it without mixing it up with the speed."""
    def test_pleats_is_filterable_and_not_mixed(self):
        from hmi import connector, machinedata
        self.assertIn("pleats", connector.SLOT_FILTERABLE)
        m = Machine(name="Barbara", feed_type="db", feed_ppm_field="reportedvalue", feed_count_field="",
                    feed_src={"db": "machines", "table": "report", "orderCol": "id", "pleatsField": "reportedvalue",
                              "slotWhere": {"ppm": [{"col": "source", "val": "BARB_ppm"}],
                                            "pleats": [{"col": "source", "val": "BARB_pleats_per_filter"}]}})
        self.assertEqual(machinedata.mixed_inputs(m), [])
        self.assertEqual(connector.clean_slot_where(m.feed_src["slotWhere"], keys=connector.SLOT_FILTERABLE)["pleats"],
                         [{"col": "source", "val": "BARB_pleats_per_filter"}])
