"""Charts: a gold dotted line where the machine's recipe changes, named at the bottom, and at a shift's start the
recipe it carries on with."""
from datetime import timedelta

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone

from hmi.models import PpmReading
from hmi.recipes import recipe_marks
from plant.demo import seed_demo
from plant.models import Machine
from suite.svg import speed_chart


class RecipeMarks(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.m = Machine.objects.get(name="Barbara")
        self.t = timezone.now().replace(second=0, microsecond=0) - timedelta(hours=3)
        PpmReading.objects.filter(line="Barbara", t__gte=self.t - timedelta(hours=13)).delete()
        PpmReading.objects.bulk_create([PpmReading(machine=self.m, line="Barbara", t=self.t + timedelta(minutes=i), ppm=200, units=6,
                                                   recipe="AQ1225" if i < 90 else "AQ1062") for i in range(150)])

    def test_changes_and_shift_starts(self):
        start, end = self.t, self.t + timedelta(minutes=150)
        shift2 = self.t + timedelta(minutes=60)   # a new shift carrying on with AQ1225
        got = recipe_marks("Barbara", start, end, starts=[shift2])
        self.assertEqual(got, [(shift2, "AQ1225"), (self.t + timedelta(minutes=90), "AQ1062")])
        html = speed_chart([(self.t, 200), (end, 200)], 300, start=start, end=end, rx=got)
        self.assertEqual(html.count('class="c-rx"'), 2)
        self.assertIn(">AQ1062</span>", html)

    def test_first_recipe_without_a_shift_start(self):
        got = recipe_marks("Barbara", self.t, self.t + timedelta(minutes=150))
        self.assertEqual(got[0], (self.t, "AQ1225"))
