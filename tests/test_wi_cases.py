"""Only if it changes, with cases: what to say when some of the compared values change and others stay the same."""
from django.test import TestCase

from instructions import formula


class _Now:
    def __init__(self, v):
        self.v = v

    def raw(self, name):
        return self.v.get(name)


class Cases(TestCase):
    def pick(self, step, now, old, monkey=None):
        orig = formula.same_value
        formula.same_value = lambda n, a, b: (a.raw(n) == b.raw(n)) if a.raw(n) is not None and b.raw(n) is not None else None
        try:
            return formula.changes_pick(step, _Now(now), _Now(old))
        finally:
            formula.same_value = orig

    step = {"watch": "Helix #, Screw #", "text": "Change both", "same": "",
            "cases": [{"same": "Screw #", "changed": "Helix #", "text": "Keep the screws, change the helix"},
                      {"same": "Helix #", "changed": "Screw #", "text": "Keep the helix, change the screws"}]}

    def test_cases(self):
        self.assertEqual(self.pick(self.step, {"Helix #": "24/32", "Screw #": "8.1"}, {"Helix #": "18/24", "Screw #": "8.1"}), "Keep the screws, change the helix")
        self.assertEqual(self.pick(self.step, {"Helix #": "24/32", "Screw #": "9.5"}, {"Helix #": "24/32", "Screw #": "8.1"}), "Keep the helix, change the screws")
        self.assertIsNone(self.pick(self.step, {"Helix #": "24/32", "Screw #": "9.5"}, {"Helix #": "18/24", "Screw #": "8.1"}))   # both change: its own text
        self.assertEqual(self.pick(self.step, {"Helix #": "1", "Screw #": "2"}, {"Helix #": "1", "Screw #": "2"}), "skip")         # nothing changes, no wording
        self.assertIsNone(self.pick(self.step, {"Helix #": "1"}, {"Helix #": "2", "Screw #": "2"}))   # not known: its own text

    def test_old_single_value_steps_still_work(self):
        step = {"watch": "Screw #", "text": "Swap", "same": "Leave them"}
        self.assertEqual(self.pick(step, {"Screw #": "8"}, {"Screw #": "8"}), "Leave them")
        self.assertIsNone(self.pick(step, {"Screw #": "9"}, {"Screw #": "8"}))

    def test_watch_names(self):
        self.assertEqual(formula.watch_names("[Helix #], {Screw #},  , Side A height (mm)"), ["Helix #", "Screw #", "Side A height (mm)"])
