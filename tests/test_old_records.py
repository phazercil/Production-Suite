"""Supervisor › Rules › Old records: records from before a day are left out, not deleted (plant/oldrecords.py)."""
from datetime import datetime, timedelta

from django.test import Client, TestCase
from django.utils import timezone

from hmi import engine
from hmi.models import MoRun, PpmReading, ShiftRun
from plant.demo import seed_demo
from plant.models import Machine, Person
from plant.oldrecords import since
from reports import engine as reports

from .test_supervisor import login


class OldRecords(TestCase):
    def setUp(self):
        seed_demo(reset=True)
        for model in (MoRun, PpmReading):
            model.objects.all().delete()
        ShiftRun.objects.all().delete()
        self.m = Machine.objects.get(name="Barbara")
        self.today = timezone.localdate()
        self.old, self.new = self.log(4, 100, "OLD-1"), self.log(2, 40, "NEW-1")

    def at(self, days, h=9):
        d = self.today - timedelta(days=days)
        return timezone.make_aware(datetime(d.year, d.month, d.day, h))

    def log(self, days, n, mo):
        a = self.at(days)
        sh = ShiftRun.objects.create(machine=self.m, line="Barbara", shift_name="1st shift", start=a, end=a + timedelta(hours=1), active=False, state="idle", count=n)
        PpmReading.objects.create(machine=self.m, line="Barbara", shift=sh, t=a + timedelta(minutes=5), ppm=100, units=n, run=True)
        MoRun.objects.create(shift=sh, line="Barbara", mo=mo, item="1247C", qty=n, start_time=a, end_time=a + timedelta(hours=1))
        return sh

    def hide(self, d):
        return engine.execute("hideBefore", {"d": d}, engine.Ctx(user=Person.objects.get(name="Plant Admin")))

    def report(self):
        d = self.today - timedelta(days=2)
        return reports.report("plant", f"year:{d.year}")

    def test_hidden_everywhere_and_back_again(self):
        c = Client()
        login(c, "9999")
        q = f"?from={self.today - timedelta(days=10)}&to={self.today}"
        pages = {"/supervisor/": "&tab=morun", "/scheduler/s2k/": "", "/supervisor/build/": ""}
        words = lambda p: c.get(p + q + pages[p]).content.decode()
        self.assertIn("OLD-1", words("/supervisor/"))
        before = self.report()["total"]["units"]
        r = self.hide((self.today - timedelta(days=3)).isoformat())
        self.assertTrue(r["ok"], r)
        for p in ("/supervisor/", "/scheduler/s2k/"):
            s = words(p)
            self.assertNotIn("OLD-1", s, p)
            self.assertIn("NEW-1", s, p)
            self.assertIn("are hidden", s, p)
        s = words("/supervisor/build/")
        self.assertNotIn(f"/supervisor/build/{self.old.pk}/", s)
        self.assertIn(f"/supervisor/build/{self.new.pk}/", s)
        self.assertEqual(c.get(f"/supervisor/build/{self.old.pk}/").status_code, 200)   # by its own address it still opens
        rep = self.report()
        self.assertEqual(rep["total"]["units"], 40)
        self.assertTrue(rep["period"]["hidden"])
        self.assertEqual(ShiftRun.objects.count(), 2)   # nothing deleted
        self.assertTrue(self.hide("")["ok"])
        self.assertIn("OLD-1", words("/supervisor/"))
        self.assertEqual(self.report()["total"]["units"], before)

    def test_it_can_be_set_from_the_rules_page(self):
        c = Client()
        login(c, "9999")
        d = (self.today - timedelta(days=3)).isoformat()
        c.post("/kiosk/do/run", {"c": "hideBefore", "d": d}, HTTP_X_CSRFTOKEN=c.cookies["csrftoken"].value)
        self.assertEqual(engine.config()["hideBefore"], d)

    def test_a_period_that_is_all_hidden_is_empty(self):
        self.hide((self.today - timedelta(days=3)).isoformat())
        r = reports.report("plant", f"day:{self.today - timedelta(days=4)}")
        self.assertEqual((r["total"]["units"], r["buckets"]), (0, []))

    def test_the_day_itself_is_shown_and_a_wrong_date_is_refused(self):
        d = self.today - timedelta(days=4)
        self.hide(d.isoformat())
        self.assertEqual(since(self.at(30)), self.at(4, 0))
        self.assertEqual(since(self.at(1)), self.at(1))
        self.assertIn("Pick today", self.hide((self.today + timedelta(days=1)).isoformat())["error"])
        self.assertIn("Pick a date", self.hide("x")["error"])
        self.assertEqual(since(self.at(30)), self.at(4, 0))

    def test_the_averages_start_there_too(self):
        from hmi.targets import average_fpm
        self.assertEqual(average_fpm("Barbara", timezone.now()), 70)
        self.hide((self.today - timedelta(days=3)).isoformat())
        self.assertEqual(average_fpm("Barbara", timezone.now()), 40)
