"""Line Display (/display/<line>/): the filter on a line, its MO, tooling and dimensions, by link (view only with
?view=1). It changes over by itself: once a changeover picks the next MO, the screen shows that filter."""
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import Client, TestCase

from hmi import engine
from hmi.models import LineState, MoRun, PpmReading, ShiftRun
from plant.demo import seed_demo
from plant.models import MO, FilterModel3D, Machine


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

    def test_no_mo_shows_the_filter_for_the_recipe_loaded(self):
        ShiftRun.objects.filter(pk=self.sh.pk).update(mo=None, state="stopped")
        m = Machine.objects.get(name="Barbara")
        show = lambda rx: (LineState.objects.update_or_create(machine=m, defaults={"feed": {"type": "db", "ok": True, "t": 0, "recipe": rx}}),
                           self.c.get("/display/Barbara/r").content.decode())[1]
        with mock.patch("hmi.stagework.queue", return_value=[]):
            self.assertIn("No MO is running or scheduled", show(""))
            FilterModel3D.objects.create(pid="AQ1225", part="AQ1225", data={})
            page = show("aq1225")                                   # the recipe is the filter's own number
            self.assertIn("FROM RECIPE", page)
            self.assertIn("Recipe loaded", page)
            self.assertIn("Dimensions", page)
            FilterModel3D.objects.create(pid="AQ7001", part="AQ7001", data={"info": {"recipe": "41"}})
            self.assertIn('<h2 class="h2 grow">AQ7001</h2>', show("41"))   # a filter whose Recipe is set to it
            t = self.sh.start
            MoRun.objects.create(line="Barbara", mo="999001", item="AQ8123", start_time=t, end_time=t + timedelta(hours=1))
            PpmReading.objects.create(line="Barbara", t=t + timedelta(minutes=20), recipe="57", ppm=0)
            self.assertIn('<h2 class="h2 grow">AQ8123</h2>', show("57"))   # what the line ran with that recipe last
            self.assertIn("No MO is running or scheduled", show("99"))  # an unknown recipe: nothing to show
