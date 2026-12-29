"""End Band / Arts & Crafts / Glue Bead machines with operators run from the Operator Kiosk; Stations keeps the rest."""
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from hmi import engine, stagework
from hmi.models import ShiftRun
from plant.demo import seed_demo
from plant.models import MO, Machine, Person
from scheduler.models import Job


class StageMachineOnTheKiosk(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.lead = Person.objects.get(pin="9999")
        self.wil = Machine.objects.get(name="William")
        self.order = MO.objects.get(number="309215")   # running on Barbara, with an End Band job on William
        engine._planned_cache.clear()
        for p in (mock.patch.object(engine, "planned_for_tick", return_value=[]), mock.patch.object(engine, "roll_over", side_effect=lambda sh, t: sh)):
            p.start()
            self.addCleanup(p.stop)

    def cmd(self, c, p, line="William", t=None):
        return engine.execute(c, p, engine.Ctx(user=self.lead, line=line, t=t or timezone.now()))

    def operate(self):
        r = self.cmd("lineOperated", {"id": "William", "v": True})
        self.assertTrue(r["ok"], r)
        self.wil.refresh_from_db()
        self.lead.trained.add(self.wil)   # trained on it (Operator Kiosk › Team), like any machine

    def test_marked_in_admin_leaves_stations_and_joins_the_kiosk(self):
        c = Client()
        c.post("/api/hmi/login", '{"pin": "9999"}', content_type="application/json")
        self.assertContains(c.get("/stations/?line=William"), "William")
        self.assertIsNone(engine.line_of("William"))
        self.operate()
        self.assertEqual(engine.line_of("William"), self.wil)
        self.assertNotContains(c.get("/stations/"), ">William<")
        self.assertEqual(c.get("/station/William/").status_code, 200)   # its own screen address
        self.assertFalse(self.cmd("lineOperated", {"id": "Barbara", "v": True})["ok"])   # pleaters are always on the kiosk

    def test_counts_go_to_the_stage_not_the_pleated_count(self):
        self.operate()
        self.assertEqual([m.pk for m in stagework.queue(self.wil)], [self.order.pk])
        safety = [True] * len(engine.config()["safety"])
        r = self.cmd("startShift", {"line": "William", "mo": "309215", "safety": safety})
        self.assertTrue(r["ok"], r)   # Barbara (a pleater) runs the same order at the same time
        sh = ShiftRun.objects.get(line="William", active=True)
        self.assertEqual(sh.mo_id, self.order.pk)
        job = Job.objects.get(mo=self.order, op="eb")
        self.assertIsNotNone(job.wip_started)
        pleated = MO.objects.get(pk=self.order.pk).produced
        stagework.add_made(self.wil, self.order.pk, 40)
        self.assertEqual(MO.objects.get(pk=self.order.pk).produced, pleated)
        self.assertEqual(Job.objects.get(pk=job.pk).wip_qty, 40)
        # End order with the stage complete: the job is done, the order stays open for its other stages
        ShiftRun.objects.filter(pk=sh.pk).update(mo_count=40)
        self.assertTrue(self.cmd("coOpen", {})["ok"])
        from instructions.cmds import end_steps
        n = len(end_steps(self.wil))
        r = self.cmd("coEnd", {"checks": [True] * n, "qty": "55", "scrap": "0", "rolls": "1", "close": True})
        self.assertTrue(r["ok"], r)
        job.refresh_from_db()
        self.assertEqual(job.wip_qty, 55)
        self.assertIsNotNone(job.wip_done)
        o = MO.objects.get(pk=self.order.pk)
        self.assertEqual((o.status, o.produced), ("OPEN", pleated))
        self.assertEqual(list(stagework.queue(self.wil)), [])

    def test_a_finished_pleating_order_can_still_be_end_banded(self):
        self.operate()
        MO.objects.filter(pk=self.order.pk).update(status="CLOSE", line=None)   # Stage 1 done
        self.assertEqual(stagework.find(self.wil, "309215"), self.order)
        self.assertIsNone(engine.open_mo("309215"))   # a pleater can't pick it
        other = MO.objects.get(number="306785")       # no End Band on this one
        self.assertIsNone(stagework.find(self.wil, other.number))

    def test_no_run_by_filter_number_on_a_stage_machine(self):
        self.operate()
        safety = [True] * len(engine.config()["safety"])
        self.assertTrue(self.cmd("startShift", {"line": "William", "safety": safety})["ok"])
        self.assertTrue(self.cmd("coOpen", {})["ok"])
        self.assertTrue(self.cmd("coEnd", {"checks": [True] * 10})["ok"])
        r = self.cmd("coPickPart", {"part": "MG4062HP", "why": "test"})
        self.assertFalse(r["ok"])
        self.assertIn("pleaters", r["error"])

    def test_cannot_switch_while_started_at_stations(self):
        Job.objects.filter(mo=self.order, op="eb").update(wip_started=timezone.now() - timedelta(minutes=5), wip_lane=f"{self.wil.pk}:eb")
        r = self.cmd("lineOperated", {"id": "William", "v": True})
        self.assertFalse(r["ok"])
        self.assertIn("Stations", r["error"])

    def test_kiosk_pages_render_for_a_stage_machine(self):
        self.operate()
        safety = [True] * len(engine.config()["safety"])
        self.assertTrue(self.cmd("startShift", {"line": "William", "mo": "309215", "safety": safety})["ok"])
        stagework.add_made(self.wil, self.order.pk, 12)
        k = Client(HTTP_HX_REQUEST="true")
        k.post("/kiosk/do/station", {"line": "William"})
        k.post("/kiosk/do/login", {"pin": "9999"})
        h = k.get("/kiosk/v/controls").content.decode()
        self.assertIn("Stage 2 · End Bands done", h)
        self.assertIn("309215", h)
        for path in ("/kiosk/v/schedule", "/kiosk/v/part-info", "/kiosk/v/end-of-shift", "/kiosk/m/qc"):
            self.assertEqual(k.get(path).status_code, 200, path)
        self.assertTrue(self.cmd("coOpen", {})["ok"])
        self.assertIn("End Bands complete for this order", k.get("/kiosk/m/changeover").content.decode())
