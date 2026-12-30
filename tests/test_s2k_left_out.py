"""The S2K pull runs every few minutes: a row it leaves out is named, and said once."""
from django.core.cache import cache
from django.test import TestCase

from hmi import engine
from hmi.models import Notice
from plant.models import MO

GOOD = {"mo": "900001", "item": "MG3012", "qty": 100}


class LeftOut(TestCase):
    def setUp(self):
        cache.clear()

    def pull(self, *rows, source="s2k"):
        ctx = engine.Ctx()
        engine.import_mos(ctx, list(rows), source)
        return engine.left_out(ctx)

    def test_an_mo_closed_here_isnt_an_error(self):
        MO.objects.create(number="306556", base="306556", part="MG4091", qty=10, status="CLOSE")
        with self.assertNoLogs("plant", "WARNING"):
            words = self.pull(GOOD, {"mo": "306556-003", "item": "MG4091", "qty": 5}, {"mo": "900002", "item": "MG3012", "qty": 0})
        self.assertIn("closed here, still open in S2K: 306556-003", words)
        self.assertIn("nothing left to make: 900002", words)
        self.assertFalse(Notice.objects.filter(text__contains="skipped").exists())
        self.assertEqual(MO.objects.get(number="306556").status, "CLOSE")

    def test_a_bad_row_is_named_and_said_once_until_it_changes(self):
        bad = {"mo": "900003", "item": "", "qty": 5}
        with self.assertLogs("plant", "WARNING") as got:
            self.assertIn("MO 900003: no item number", self.pull(GOOD, bad))
            self.pull(GOOD, bad)
        self.assertEqual(len([x for x in got.output if "900003" in x]), 1)
        self.assertEqual(Notice.objects.filter(text__contains="900003").count(), 1)
        self.pull(GOOD, bad, {"mo": "900004", "item": "MG3012", "qty": "lots"})
        self.assertEqual(Notice.objects.filter(text__contains="900004: the quantity is lots").count(), 1)
        self.pull(GOOD)   # fixed in S2K, then wrong again: said again
        self.pull(GOOD, bad)
        self.assertEqual(Notice.objects.filter(text__contains="900003").count(), 3)

    def test_nothing_left_out_says_nothing(self):
        self.assertEqual(self.pull(GOOD), "")
