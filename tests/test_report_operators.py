"""Reports › Break down by Operator: a row per person who ran the lines, one person's own report, and the
"See operators' numbers" permission (shift leads and Admins)."""
from datetime import timedelta

from django.core.cache import cache
from django.test import Client, TestCase

from hmi import engine
from hmi.models import Downtime, PpmReading, ShiftRun
from plant.demo import seed_demo
from plant.models import Machine
from tests.test_platform import at, login


class OperatorReportTests(TestCase):
    def setUp(self):
        cache.clear()
        engine._planned_cache.clear()
        seed_demo(reset=True)
        PpmReading.objects.all().delete()
        Downtime.objects.all().delete()
        bar = Machine.objects.get(name="Barbara")
        ann = ShiftRun.objects.create(machine=bar, line="Barbara", shift_name="1st shift", user_name="Ann", start=at(2026, 3, 4, 6), active=False)
        bob = ShiftRun.objects.create(machine=bar, line="Barbara", shift_name="2nd shift", user_name="Bob", start=at(2026, 3, 4, 15), active=False)
        nobody = ShiftRun.objects.create(machine=bar, line="Barbara", shift_name="3rd shift", user_name="", start=at(2026, 3, 5, 0), active=False)
        for sh, h, n, up in ((ann, 7, 60, 45), (bob, 16, 30, 30), (nobody, 1, 10, 10)):
            for i in range(n):
                PpmReading.objects.create(machine=bar, line="Barbara", shift=sh, t=at(2026, 3, 4 if h > 1 else 5, h) + timedelta(minutes=i),
                                          ppm=180 if i < up else 0, units=7 if i < up else 0, run=i < up)
        Downtime.objects.create(shift=ann, line="Barbara", mo="1", start_time=at(2026, 3, 4, 7, 45), end_time=at(2026, 3, 4, 8, 0), minutes=15, reason="Jam or misfeed")

    def get(self, c, **q):
        q.setdefault("scope", "plant")
        q.setdefault("period", "month:2026-03")
        return c.get("/api/report", q).json()

    def lead(self):
        c = Client()
        login(c, "9999")
        return c

    def test_rows_per_operator(self):
        r = self.get(self.lead(), by="operator")
        self.assertTrue(r["ops"])
        self.assertEqual(r["scope"]["by"], "operator")
        rows = {x["label"]: x for x in r["rows"]}
        self.assertEqual([x["label"] for x in r["rows"]], ["Ann", "Bob", "Nobody logged in"])   # most filters first, nobody last
        self.assertEqual((rows["Ann"]["units"], rows["Ann"]["run"], rows["Ann"]["down"], rows["Ann"]["uptime"]), (315, 45, 15, 75.0))
        self.assertEqual((rows["Bob"]["units"], rows["Bob"]["down"]), (210, 0))
        self.assertEqual(rows["Ann"]["who"], "Ann")
        self.assertEqual(r["total"]["units"], 315 + 210 + 70)
        self.assertIsNone(r["rows"][0]["laborCost"])   # never wages per person

    def test_one_operator(self):
        c = self.lead()
        r = self.get(c, who="Bob")
        self.assertEqual(r["scope"]["who"], "Bob")
        self.assertEqual((r["total"]["units"], r["total"]["down"]), (210, 0))
        self.assertEqual([x["label"] for x in r["rows"]], ["Barbara"])
        self.assertEqual(self.get(c, who="Nobody logged in")["total"]["units"], 70)
        # drilling a line keeps to that person
        self.assertEqual([x["label"] for x in self.get(c, scope="line:Barbara", who="Ann")["rows"]], ["1st shift"])

    def test_needs_permission(self):
        r = self.get(Client(), by="operator", who="Ann")   # nobody logged in: the ordinary report
        self.assertFalse(r["ops"])
        self.assertEqual(r["scope"]["by"], "")
        self.assertIsNone(r["scope"]["who"])
        self.assertEqual(r["total"]["units"], 595)
        c = Client()
        login(c, "1111")   # an operator
        self.assertFalse(self.get(c, by="operator")["ops"])
