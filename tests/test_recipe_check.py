"""An MO only starts counting once the machine has the MO's recipe loaded (the filter's own part number, or its
recipe on file). With nothing on file to compare, the first recipe is learned as before."""
from django.test import TestCase

from hmi.models import ShiftRun
from plant.models import MO

from .test_audit_fixes import RecipeChange


class RecipeCheck(TestCase):
    setUp = RecipeChange.setUp
    minutes = RecipeChange.minutes

    def fresh(self):
        ShiftRun.objects.filter(pk=self.sh.pk).update(rx=None)   # as if the MO was just scanned

    def test_wrong_recipe_holds_until_the_right_one_runs(self):
        self.fresh()
        part = self.old.part
        before = MO.objects.get(pk=self.old.pk).produced
        self.minutes(["AQ1234"] * 3)
        sh = ShiftRun.objects.get(pk=self.sh.pk)
        self.assertTrue(sh.rx["check"] and sh.rx["off"])
        self.assertEqual(sh.rx["held"], 21)
        self.assertEqual(MO.objects.get(pk=self.old.pk).produced, before)     # nothing counts on the wrong recipe
        self.minutes([part] * 2, start=3)
        sh = ShiftRun.objects.get(pk=self.sh.pk)
        self.assertEqual(sh.rx, {"mo": self.old.pk, "recipe": part})
        self.assertEqual(MO.objects.get(pk=self.old.pk).produced - before, 21 + 14)   # held, then given to the MO

    def test_the_right_recipe_counts_straight_away(self):
        self.fresh()
        before = MO.objects.get(pk=self.old.pk).produced
        self.minutes([self.old.part] * 2)
        self.assertEqual(MO.objects.get(pk=self.old.pk).produced - before, 14)

    def test_nothing_on_file_counts_and_learns(self):
        self.fresh()
        before = MO.objects.get(pk=self.old.pk).produced
        from unittest import mock
        with mock.patch("hmi.recipes.recipe_for", return_value=("", "")):
            self.minutes(["17"] * 2)
        self.assertEqual(MO.objects.get(pk=self.old.pk).produced - before, 14)
        self.assertEqual(ShiftRun.objects.get(pk=self.sh.pk).rx, {"mo": self.old.pk, "recipe": "17"})
