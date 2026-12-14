"""Line Display (/display/<line>/): the filter on a line, its MO, tooling and dimensions, by link (view only with
?view=1). It changes over by itself: once a changeover picks the next MO, the screen shows that filter."""
from django.core.cache import cache
from django.test import Client, TestCase

from hmi import engine
from hmi.models import ShiftRun
from plant.demo import seed_demo
from plant.models import MO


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
