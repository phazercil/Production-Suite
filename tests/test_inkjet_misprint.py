"""The inkjet's print count as a misprint indicator, nothing more: when the machine counts more filters than the
inkjet prints, beyond the filters on their way to it, for 2 minutes, the line is told. No count moves."""
from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone

from hmi import inkjet
from hmi.models import Notice, ShiftRun
from plant.demo import seed_demo
from plant.models import PlantSettings


class MisprintTests(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.sh = ShiftRun.objects.filter(line="Barbara", active=True).first()
        ps = PlantSettings.load()
        ps.config.setdefault("inkjet", {})["Barbara"] = {"db": "machines", "table": "ink", "order": "id", "cols": {"count": "cnt"}, "transit": 3}
        ps.save()
        self.cfg = ps.config
        self.t = timezone.now()

    def step(self, made, printed):
        self.sh.count = made
        with mock.patch.object(inkjet, "read", return_value={"ok": True, "v": {"count": printed}}):
            return inkjet.watch(self.sh, self.cfg, self.t)

    def test_steady_running_says_nothing(self):
        for i in range(10):
            self.assertIsNone(self.step(1000 + 10 * i, 500 + 10 * i - (3 if i else 0)))   # 3 always on the way

    def test_unprinted_filters_are_flagged_once(self):
        self.step(1000, 500)
        self.step(1010, 507)        # 3 on the way: normal
        self.assertIsNone(self.step(1020, 515))   # 5 behind: over, minute 1
        said = self.step(1030, 525)               # still 5 behind: minute 2
        self.assertIn("2 filters counted but not printed", said)
        self.assertTrue(Notice.objects.filter(kind="inkjet", text__contains="not printed").exists())
        self.assertIsNone(self.step(1040, 535))   # said once; that's the new normal

    def test_off_when_blank_and_a_reset_counter(self):
        self.cfg["inkjet"]["Barbara"].pop("transit")
        self.assertIsNone(self.step(1000, 0))
        self.cfg["inkjet"]["Barbara"]["transit"] = 3
        self.step(1000, 500)
        self.assertIsNone(self.step(1010, 5))     # the inkjet's count was reset: start again
        self.assertIsNone(self.step(1020, 15))
