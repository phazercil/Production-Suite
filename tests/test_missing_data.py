"""Reports: where a line's machine data is missing. A line whose readings cover too little of its planned time lists
the stretches of planned time with no readings, in the ⚠ note and on the line's own report."""
from datetime import timedelta
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from hmi.models import Downtime, PpmReading
from plant.demo import seed_demo
from reports import engine as rep


class MissingData(TestCase):
    def setUp(self):
        seed_demo(reset=True)
        PpmReading.objects.all().delete()
        Downtime.objects.all().delete()   # (time in a logged stop isn't missing data)
        rep._kept.machines.clear()
        self.a = timezone.now().replace(minute=0, second=0, microsecond=0) - timedelta(hours=5)
        self.b = self.a + timedelta(hours=4)
        # readings 0:00–1:00 and 2:30–3:00 (a 3-minute blip at 1:30 is too short to list); 3:00–4:00 is a break
        mins = list(range(1, 61)) + [91, 92] + list(range(151, 181))
        PpmReading.objects.bulk_create([PpmReading(line="Barbara", t=self.a + timedelta(minutes=i), ppm=180, units=3, run=True) for i in mins])
        p = mock.patch.object(rep, "_off_windows", return_value=[(self.a + timedelta(hours=3), self.a + timedelta(hours=4)),
                                                                 (self.a + timedelta(hours=6), self.a + timedelta(hours=7))])   # (after the period)
        p.start()
        self.addCleanup(p.stop)

    def test_stretches_with_no_readings(self):
        gaps, more = rep.missing_data("Barbara", self.a, self.b)
        self.assertEqual([(g["min"], g["from"]) for g in gaps],
                         [(30, (self.a + timedelta(hours=1)).isoformat()), (58, (self.a + timedelta(minutes=92)).isoformat())])
        self.assertEqual(more, 0)
        self.assertIn(" – ", gaps[0]["label"])   # e.g. "Tue 12/15 9:00 am – 9:30 am"
        with mock.patch.object(rep, "GAPS_SHOWN", 1):
            gaps, more = rep.missing_data("Barbara", self.a, self.b)
        self.assertEqual(([g["min"] for g in gaps], more), ([58], 1))   # the longest, and how many more

    def test_on_the_report(self):
        with mock.patch.object(rep, "planned_minutes", return_value=180.0):
            tot, rows = rep.summarize({"level": "line", "line": "Barbara"}, self.a, self.b, 10, with_rows=False)
            plant, lines = rep.summarize({"level": "plant"}, self.a, self.b, 10)
        self.assertTrue(tot["lowCoverage"])
        self.assertEqual(len(tot["gaps"]), 2)
        self.assertEqual(len(lines["Barbara"]["gaps"]), 2)
        self.assertNotIn("gaps", plant)   # the plant's total is many lines: each line's row has its own
