"""Lines & Shifts: changing a line's stage (a pleater moved to a later stage keeps its Operator Kiosk; a line with a
shift running says why its stage is locked), and removing a line after the pleater that is a station."""
import json

from django.core.cache import cache
from django.test import Client, TestCase

from hmi import engine
from hmi.models import ShiftRun
from plant.demo import seed_demo
from plant.models import MO, Machine, Person
from scheduler.models import Job, ScheduleChange

from .test_scheduler_split import post


class LineStage(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.c = Client()
        assert post(self.c, "/api/hmi/login", {"pin": "9999"})["ok"]
        self.m = Machine.objects.filter(stage="s1").order_by("-id").first()

    def save_stage(self, stage):
        st = self.c.get("/api/scheduler/state").json()
        cfg = st["cfg"]
        for m in cfg["machines"]:
            if m["id"] == self.m.pk:
                m.update(stage=stage, mode="fixed", rate=300)
        return self.c.post("/api/scheduler/config", json.dumps({**cfg, "cfgSig": st["cfgSig"]}), content_type="application/json").json()

    def shift(self, **kw):
        sh = ShiftRun.objects.filter(machine=self.m).order_by("-start").first()
        ShiftRun.objects.filter(pk=sh.pk).update(active=True, **kw)
        ShiftRun.objects.filter(machine=self.m).exclude(pk=sh.pk).update(active=False)
        return sh

    def test_a_line_with_someone_logged_in_or_an_mo_running_is_named_and_refused(self):
        for kw in ({"person": Person.objects.get(pin="1111"), "mo": None}, {"person": None, "user_name": "", "mo": MO.objects.filter(status="OPEN").first()}):
            self.shift(**kw)
            self.assertIn(self.m.pk, self.c.get("/api/scheduler/state").json()["shiftOn"])   # the page locks its Stage box and says why
            r = self.save_stage("eb")
            self.assertFalse(r["ok"])
            self.assertIn(f"Someone is logged in on {self.m.name} or an MO is running there, so its stage can't change", r["error"])
            self.assertEqual(Machine.objects.get(pk=self.m.pk).stage, "s1")

    def test_the_log_that_always_runs_does_not_lock_the_stage(self):
        """A machine that sends data has a run being recorded all shift, with nobody logged in and no MO: that isn't
        a shift anyone can end, and it doesn't stop the stage from being set."""
        self.shift(person=None, user_name="", mo=None)
        self.assertNotIn(self.m.pk, self.c.get("/api/scheduler/state").json()["shiftOn"])
        r = self.save_stage("eb")
        self.assertTrue(r["ok"], r)
        self.assertEqual((Machine.objects.get(pk=self.m.pk).stage, Machine.objects.get(pk=self.m.pk).operated), ("eb", True))

    def test_a_pleater_moved_to_a_later_stage_keeps_its_operator_kiosk(self):
        ShiftRun.objects.filter(machine=self.m).update(active=False)
        self.assertNotIn(self.m.pk, self.c.get("/api/scheduler/state").json()["shiftOn"])
        r = self.save_stage("eb")
        self.assertTrue(r["ok"], r)
        m = Machine.objects.get(pk=self.m.pk)
        self.assertEqual((m.stage, m.operated), ("eb", True))
        self.assertEqual(engine.line_of(self.m.name), m)                               # still a kiosk machine, with its screen address


class RemoveAStation(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.ctx = engine.Ctx(user=Person.objects.get(pin="9999"))
        self.m = Machine.objects.filter(stage="eb", operated=False).first()

    def test_a_station_line_can_be_removed_and_its_runs_leave_the_board_on_record(self):
        on_board = Job.objects.filter(machine=self.m).count()
        r = engine.execute("lineDel", {"id": self.m.name}, self.ctx)
        self.assertTrue(r["ok"], r)
        self.assertFalse(Machine.objects.filter(pk=self.m.pk).exists())
        gone = ScheduleChange.objects.filter(action="removed", via="lineDel")
        self.assertEqual((gone.count(), {c.by for c in gone} <= {"Plant Admin"}), (on_board, True))

    def test_not_while_an_mo_is_started_on_it_at_stations(self):
        from django.utils import timezone
        j = Job.objects.filter(machine=self.m).first() or Job.objects.create(
            mo=Job.objects.first().mo, op="eb", machine=self.m, req_start=timezone.now())
        Job.objects.filter(pk=j.pk).update(wip_started=timezone.now(), wip_done=None)
        r = engine.execute("lineDel", {"id": self.m.name}, self.ctx)
        self.assertFalse(r["ok"])
        self.assertIn("An MO is started on", r["error"])
        self.assertTrue(Machine.objects.filter(pk=self.m.pk).exists())

    def test_the_machines_page_offers_remove_for_a_station(self):
        c = Client(HTTP_HX_REQUEST="true")
        c.post("/kiosk/do/login", {"pin": "9999"})
        html = c.get("/kiosk/v/admin?tab=machines").content.decode()
        self.assertTrue(f"c=lineDel&id={self.m.name}" in html)
