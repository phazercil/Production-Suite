"""An MO only starts counting once the machine has the MO's recipe loaded, when the filter's Recipe is set on its
information sheet (3D filter library). With no recipe set for it, the first recipe counts and is learned as before."""
from django.test import TestCase

from hmi.models import ShiftRun
from plant.models import MO

from .test_audit_fixes import RecipeChange


class RecipeCheck(TestCase):
    setUp = RecipeChange.setUp
    minutes = RecipeChange.minutes

    def fresh(self, recipe="R77"):
        ShiftRun.objects.filter(pk=self.sh.pk).update(rx=None)   # as if the MO was just scanned
        if recipe:   # the Recipe set on the filter's information sheet
            from plant.models import FilterModel3D
            FilterModel3D.objects.update_or_create(pid=self.old.part, defaults={"part": self.old.part, "data": {"part": self.old.part, "info": {"recipe": recipe}}})

    def test_wrong_recipe_holds_until_the_right_one_runs(self):
        self.fresh()
        part = self.old.part
        before = MO.objects.get(pk=self.old.pk).produced
        self.minutes(["AQ1234"] * 3)
        sh = ShiftRun.objects.get(pk=self.sh.pk)
        self.assertTrue(sh.rx["check"] and sh.rx["off"])
        self.assertEqual(sh.rx["held"], 21)
        self.assertEqual(MO.objects.get(pk=self.old.pk).produced, before)     # nothing counts on the wrong recipe
        self.minutes(["R77"] * 2, start=3)
        sh = ShiftRun.objects.get(pk=self.sh.pk)
        self.assertEqual(sh.rx, {"mo": self.old.pk, "recipe": "R77"})
        self.assertEqual(MO.objects.get(pk=self.old.pk).produced - before, 21 + 14)   # held, then given to the MO

    def test_the_right_recipe_counts_straight_away(self):
        self.fresh()
        before = MO.objects.get(pk=self.old.pk).produced
        self.minutes(["R77", self.old.part])   # the recipe set for it, or one named for the filter itself
        self.assertEqual(MO.objects.get(pk=self.old.pk).produced - before, 14)

    def test_no_recipe_set_counts_and_learns(self):
        self.fresh(recipe="")
        before = MO.objects.get(pk=self.old.pk).produced
        self.minutes(["AQ1234"] * 2)   # nothing set to compare with: counted, and this is the MO's recipe from here
        self.assertEqual(MO.objects.get(pk=self.old.pk).produced - before, 14)
        self.assertEqual(ShiftRun.objects.get(pk=self.sh.pk).rx, {"mo": self.old.pk, "recipe": "AQ1234"})
