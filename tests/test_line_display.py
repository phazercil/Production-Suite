"""Line Display (/display/<line>/): the filter on a line, its MO, tooling and dimensions, by link (view only with
?view=1). It changes over by itself: once a changeover picks the next MO, the screen shows that filter."""
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import Client, TestCase

from hmi import engine
from hmi.models import LineState, MoRun, PpmReading, ShiftRun
from plant.demo import seed_demo
from plant.models import MO, FilterModel3D


class LineDisplayTests(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.c = Client()
        self.sh = ShiftRun.objects.get(line="Barbara", active=True)

    def test_shows_the_running_mo_its_dimensions_and_tooling(self):
        r = self.c.get("/display/Barbara/")
        self.assertEqual(r.status_code, 200)
        mo = self.sh.mo
        self.assertContains(r, f"MO {mo.floor_number}")
        self.assertContains(r, "Dimensions")
        self.assertContains(r, "Tooling")
        self.assertContains(r, "/display/Barbara/?view=1")       # the link to put on a screen at the line
        self.assertEqual(self.c.get("/display/Nowhere/").status_code, 404)

    def test_view_only_has_no_menu(self):
        r = self.c.get("/display/Barbara/?view=1")
        self.assertNotContains(r, "TV / share")
        self.assertNotContains(r, 'class="suitetabs"')

    def test_changes_over_by_itself(self):
        nxt = MO.objects.filter(status="OPEN", parent__isnull=True).exclude(pk=self.sh.mo_id).exclude(part=self.sh.mo.part).first()
        ShiftRun.objects.filter(pk=self.sh.pk).update(state="changeover", co={"step": 2, "start": engine.ms(self.sh.start), "done": [], "newMo": nxt.pk})
        r = self.c.get("/display/Barbara/r")
        self.assertContains(r, f"Changing over to <b>MO {nxt.floor_number}</b>")
        self.assertContains(r, "Next MO")
        self.assertContains(r, nxt.part)

    def test_changeover_before_the_next_mo_is_picked(self):
        ShiftRun.objects.filter(pk=self.sh.pk).update(state="changeover", co={"step": 1, "start": engine.ms(self.sh.start), "done": []})
        self.assertContains(self.c.get("/display/Barbara/r"), "the screen shows the next filter as soon as its MO is picked")

    def test_linked_from_the_live_production_board(self):
        self.assertContains(self.c.get("/data/Barbara/"), 'href="/display/Barbara/"')

    def _no_mo(self, recipe):
        """Barbara running with no MO and nothing queued, with recipe loaded in the machine."""
        ShiftRun.objects.filter(pk=self.sh.pk).update(mo=None)
        ls, _ = LineState.objects.get_or_create(machine=self.sh.machine)
        ls.feed = {**(ls.feed or {}), "recipe": recipe}
        ls.save(update_fields=["feed"])
        with mock.patch("hmi.stagework.queue", return_value=[]):
            return self.c.get("/display/Barbara/r")

    def test_no_mo_shows_the_filter_the_recipe_names(self):
        part = self.sh.mo.part
        r = self._no_mo(part.lower())             # the recipe is the AQ number itself
        self.assertContains(r, "FROM RECIPE")
        self.assertContains(r, "Loaded in the machine")
        self.assertContains(r, part)
        self.assertContains(r, "Dimensions")
        self.assertContains(r, "Tooling")
        self.assertNotContains(r, "No MO is running or scheduled")

    def test_no_mo_recipe_number_on_file_for_a_filter(self):
        FilterModel3D.objects.create(pid="AQ1234", part="AQ1234", data={"info": {"recipe": "R-417"}})
        r = self._no_mo("R-417")
        self.assertContains(r, "AQ1234")
        self.assertContains(r, "the recipe on file for")

    def test_no_mo_recipe_learned_from_the_last_run_with_it(self):
        part, t = self.sh.mo.part, self.sh.start
        MoRun.objects.create(line="Barbara", mo="M1", item=part, start_time=t - timedelta(hours=3), end_time=t - timedelta(hours=1))
        PpmReading.objects.create(line="Barbara", t=t - timedelta(hours=2), ppm=40, recipe="77")
        PpmReading.objects.create(line="Barbara", t=t - timedelta(minutes=30), ppm=40, recipe="77")   # outside any run
        r = self._no_mo("77")
        self.assertContains(r, part)
        self.assertContains(r, "last run with")

    def test_no_mo_unknown_recipe_says_so(self):
        r = self._no_mo("ZZ-NOT-A-RECIPE")
        self.assertContains(r, "has recipe ZZ-NOT-A-RECIPE loaded, which isn&#x27;t matched to a filter yet")
        self.assertNotContains(r, "FROM RECIPE")

    def test_a_queued_mo_still_comes_before_the_recipe(self):
        ShiftRun.objects.filter(pk=self.sh.pk).update(mo=None)
        ls, _ = LineState.objects.get_or_create(machine=self.sh.machine)
        ls.feed = {**(ls.feed or {}), "recipe": self.sh.mo.part}
        ls.save(update_fields=["feed"])
        r = self.c.get("/display/Barbara/r")
        self.assertNotContains(r, "FROM RECIPE")
