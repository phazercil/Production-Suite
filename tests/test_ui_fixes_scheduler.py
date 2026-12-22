"""UI review fixes (December 2026) on the Scheduler and Stations screens: the parts the server decides."""
import json

from django.conf import settings
from django.core.cache import cache
from django.test import Client, TestCase

from plant.demo import seed_demo
from plant.models import MO, Machine
from plant.util import ms, now
from scheduler.models import Job

from .test_suite import no_planned_time


def lead():
    c = Client()
    c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
    return c


class StationsRefresh(TestCase):
    """Bug 17: the Stations page watches for changes, so it needs htmx and thin.js and a region that re-loads itself."""

    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.c = lead()

    def test_page_loads_the_thin_client_and_a_region_that_reloads(self):
        r = self.c.get("/stations/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "suite/thin.js")
        self.assertContains(r, "vendor/htmx/htmx.min.js")
        self.assertContains(r, 'data-watch="/thin/watch?scope=data"')
        self.assertContains(r, 'id="st-body"')
        self.assertContains(r, 'hx-select="#st-body"')
        self.assertContains(r, "suite:changed from:body")

    def test_the_region_reloads_the_same_line(self):
        m = Machine.objects.filter(stage__in=("eb", "ac", "gb"), active=True, operated=False).order_by("stage", "sort", "id").last()
        self.assertIsNotNone(m)
        r = self.c.get("/stations/", {"line": m.name})
        self.assertContains(r, f'hx-get="/stations/?line={m.name.replace(" ", "%20")}"')
        # what the region asks for is the same page, still holding the region
        again = self.c.get("/stations/", {"line": m.name})
        self.assertContains(again, 'id="st-body"')


class PlantTimeZoneOnTheBoard(TestCase):
    """Bug 11: the board draws days, shift hours and due dates in plant time, so the page tells it the plant's zone."""

    def setUp(self):
        cache.clear()
        seed_demo(reset=True)

    def test_board_page_carries_the_plant_time_zone(self):
        r = Client().get("/scheduler/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, f'class="planner" data-tz="{settings.TIME_ZONE}"')


class LaterStageAfterStageOneFinished(TestCase):
    """Bug 15: a later stage of an order finished at the pleater goes on the board without a Stage 1 job. The board now
    leaves that rule to the server (a drop used to refuse it in the browser), so the server's answer is what counts."""

    def setUp(self):
        no_planned_time(self)
        cache.clear()
        seed_demo(reset=True)
        self.c = lead()
        self.eb = Machine.objects.filter(stage="eb", active=True).first()
        self.mo = MO.objects.filter(status="OPEN").first()
        self.mo.ops = {"s1": True, "eb": True}
        self.mo.save()
        Job.objects.filter(mo=self.mo).delete()

    def put(self):
        return self.c.post("/api/scheduler/job", json.dumps({"moId": self.mo.pk, "op": "eb", "part": 1, "machineId": self.eb.pk,
                                                             "reqStart": ms(now())}), content_type="application/json").json()

    def test_planned_before_stage_one_is_on_the_board(self):
        self.mo.produced = 0
        self.mo.save()
        r = self.put()
        self.assertTrue(r["ok"], r)
        from scheduler.engine import compute, load_world
        res = compute(load_world())["res"][f"{self.mo.pk}__eb"]
        self.assertFalse(res["waiting"])
        self.assertIn("Stage 1 for this order isn't on the board: planned as if its parts are ready", res["warn"])

    def test_accepted_once_stage_one_is_closed(self):
        self.mo.status = "CLOSE"
        self.mo.save()
        r = self.put()
        self.assertTrue(r["ok"], r)
        self.assertTrue(Job.objects.filter(mo=self.mo, op="eb").exists())

    def test_accepted_once_stage_one_made_the_quantity(self):
        self.mo.produced = self.mo.qty
        self.mo.save()
        r = self.put()
        self.assertTrue(r["ok"], r)
