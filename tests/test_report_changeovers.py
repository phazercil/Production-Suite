"""Reports › changeovers: each counted once, where it ended, by line, shift and operator."""
from datetime import timedelta

from django.core.cache import cache
from django.test import Client, TestCase

from hmi import engine
from hmi.models import ChangeoverPiece, Downtime, PpmReading, ShiftRun
from plant.demo import seed_demo
from plant.models import Machine
from tests.test_platform import at, login


class Changeovers(TestCase):
    def setUp(self):
        cache.clear()
        engine._planned_cache.clear()
        seed_demo(reset=True)
        for m in (PpmReading, Downtime, ChangeoverPiece):
            m.objects.all().delete()
        self.m = Machine.objects.get(name="Barbara")
        self.first = ShiftRun.objects.create(machine=self.m, line="Barbara", shift_name="1st shift", user_name="Ann", start=at(2026, 3, 4, 6), end=at(2026, 3, 4, 14), active=False)
        self.second = ShiftRun.objects.create(machine=self.m, line="Barbara", shift_name="2nd shift", user_name="Bob", start=at(2026, 3, 4, 14), end=at(2026, 3, 4, 22), active=False)
        self.c = Client()
        login(self.c, "9999")

    def stop(self, sh, h, mi, mins):
        a = at(2026, 3, 4, h) + timedelta(minutes=mi)
        Downtime.objects.create(shift=sh, line="Barbara", start_time=a, end_time=a + timedelta(minutes=mins), minutes=mins, reason="Changeover")

    def made(self, sh, h, mi, units=5):
        PpmReading.objects.create(machine=self.m, line="Barbara", shift=sh, t=at(2026, 3, 4, h) + timedelta(minutes=mi), ppm=180, units=units, run=True)

    def get(self, **q):
        return self.c.get("/api/report", {"scope": "plant", "period": "day:2026-03-04", **q}).json()

    def test_kiosk_and_recipe_changes_each_count_once(self):
        for sh, h, mi, end in ((self.first, 13, 40, "shift change"), (self.second, 14, 0, "finished")):   # one at the kiosk, over the shift change
            ChangeoverPiece.objects.create(line="Barbara", co_id="x1", shift=sh, start=at(2026, 3, 4, h) + timedelta(minutes=mi),
                                           end=at(2026, 3, 4, 14) + timedelta(minutes=0 if h == 13 else 25), minutes=20 if h == 13 else 25, ended=end)
        self.stop(self.second, 14, 5, 10)   # its own stop: not another one
        self.stop(self.first, 8, 0, 15)     # nobody pressed this one; the break cut it in two
        self.stop(self.first, 8, 30, 5)
        self.made(self.first, 9, 0)
        self.stop(self.first, 9, 30, 12)    # filters were made since: another changeover
        r = self.get()
        self.assertEqual((r["total"]["cos"], r["total"]["coMin"]), (3, 45 + 20 + 12))
        self.assertEqual(r["total"]["coGrid"], {"shifts": ["1st shift", "2nd shift"], "rows": [{"line": "Barbara", "n": [2, 1], "total": 3, "mins": 77}]})
        self.assertEqual({x["label"]: x["cos"] for x in self.get(scope="line:Barbara")["rows"]}, {"1st shift": 2, "2nd shift": 1})
        self.assertEqual({x["label"]: x["cos"] for x in self.get(by="operator")["rows"]}, {"Ann": 2, "Bob": 1})
        self.assertEqual(self.get(period="day:2026-03-05")["total"]["cos"], 0)
