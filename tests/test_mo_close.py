"""A supervisor closes (cancels) an order without starting a shift, from the Scheduler or the kiosk; Reopen undoes it."""
import json

from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from hmi import engine
from hmi.models import AuditLog, MoRun, ShiftRun
from plant.demo import seed_demo
from plant.models import MO, Machine, Person
from scheduler.models import Job


class MoCloseTests(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.sh = ShiftRun.objects.get(line="Barbara", active=True)
        self.mo = self.sh.mo
        self.lead = Person.objects.get(pin="9999")

    def cmd(self, c, p, who=None):
        return engine.execute(c, p, engine.Ctx(user=who or self.lead, line="Barbara", t=timezone.now()))

    def test_close_a_running_order_ends_its_run(self):
        ShiftRun.objects.filter(pk=self.sh.pk).update(mo_count=40)
        before = MO.objects.get(pk=self.mo.pk).produced
        self.assertFalse(self.cmd("moClose", {"id": self.mo.pk})["ok"])   # needs a reason
        r = self.cmd("moClose", {"id": self.mo.pk, "why": "Cancelled by the customer", "qty": "45", "scrap": "", "rolls": "2"})
        self.assertTrue(r["ok"], r)
        mo = MO.objects.get(pk=self.mo.pk)
        self.assertEqual((mo.status, mo.line_id, mo.produced, mo.rolls_used), ("CLOSE", None, before + 5, 2))
        sh = ShiftRun.objects.get(pk=self.sh.pk)
        self.assertTrue(sh.active)
        self.assertIsNone(sh.mo_id)
        run = MoRun.objects.filter(mo=mo.number).latest("id")
        self.assertEqual((run.qty, run.rolls), (45, 2))
        self.assertFalse(Job.objects.filter(mo=mo).exists())
        self.assertIn("Cancelled by the customer", AuditLog.objects.latest("id").what)
        self.assertFalse(self.cmd("moClose", {"id": self.mo.pk, "why": "again"})["ok"])   # already closed

    def test_two_runs_each_keep_their_own_count(self):
        """The close window shows one run: its typed numbers are that run's, the other run ends with what it counted."""
        other = ShiftRun.objects.get(pk=self.sh.pk)
        other.pk, other.line, other.co = None, "William", None
        other.machine = Machine.objects.get(name="William")
        other.save()
        ShiftRun.objects.filter(pk=self.sh.pk).update(mo_count=3200)
        ShiftRun.objects.filter(pk=other.pk).update(mo_count=1450)
        before = MO.objects.get(pk=self.mo.pk).produced
        r = self.cmd("moClose", {"id": self.mo.pk, "why": "Cancelled", "line": other.line, "qty": "1500", "scrap": "3", "rolls": "1"})
        self.assertTrue(r["ok"], r)
        runs = {m.line: m for m in MoRun.objects.filter(mo=self.mo.number).order_by("id")}
        self.assertEqual((runs[other.line].qty, runs[other.line].scrap, runs[other.line].rolls), (1500, 3, 1))
        self.assertEqual((runs["Barbara"].qty, runs["Barbara"].rolls), (3200, None))
        mo = MO.objects.get(pk=self.mo.pk)
        self.assertEqual((mo.produced, mo.rolls_used), (before, 1))   # Barbara kept its 3,200 (William is Stage 2: its stage gets the 1,500)

    def test_reopen(self):
        self.assertTrue(self.cmd("moClose", {"id": self.mo.pk, "why": "test"})["ok"])
        self.assertTrue(self.cmd("moReopen", {"id": self.mo.pk})["ok"])
        mo = MO.objects.get(pk=self.mo.pk)
        self.assertEqual((mo.status, mo.line_id), ("OPEN", None))

    def test_changeover_heading_to_it_goes_back(self):
        other = MO.objects.filter(status="OPEN").exclude(pk=self.mo.pk).first()
        self.sh.co = {"step": 3, "oldMo": self.mo.pk, "newMo": other.pk, "steps": [{"text": "x"}], "done": [0]}
        self.sh.save()
        self.assertTrue(self.cmd("moClose", {"id": other.pk, "why": "short-closed"})["ok"])
        co = ShiftRun.objects.get(pk=self.sh.pk).co
        self.assertEqual((co["step"], co["newMo"], co["steps"]), (2, None, None))

    def test_operators_cannot_close(self):
        op = Person.objects.filter(role="operator", active=True).first()
        r = self.cmd("moClose", {"id": self.mo.pk, "why": "x"}, op)
        self.assertFalse(r["ok"])
        self.assertEqual(MO.objects.get(pk=self.mo.pk).status, "OPEN")

    def test_scheduler_endpoints(self):
        c = Client()
        r = c.get(f"/api/scheduler/mo/close-info?id={self.mo.pk}").json()
        self.assertTrue(r["ok"])
        self.assertFalse(r["can"])
        self.assertEqual(r["run"]["line"], "Barbara")
        self.assertEqual(c.post("/api/scheduler/mo/close", json.dumps({"id": self.mo.pk, "why": "x"}), content_type="application/json").status_code, 403)
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        r = c.post("/api/scheduler/mo/close", json.dumps({"id": self.mo.pk, "why": "Customer cancelled"}), content_type="application/json").json()
        self.assertTrue(r["ok"], r)
        st = c.get("/api/scheduler/state?from=0&to=0").json()
        self.assertIn(self.mo.pk, [x["id"] for x in st["closed"]])
        self.assertTrue(c.post("/api/scheduler/mo/close", json.dumps({"id": self.mo.pk, "reopen": 1}), content_type="application/json").json()["ok"])

    def test_kiosk_close_without_a_shift(self):
        c = Client(HTTP_HX_REQUEST="true")
        c.post("/kiosk/do/station", {"line": "Barbara"})
        h = c.get(f"/kiosk/m/moclose?id={self.mo.pk}").content.decode()
        self.assertIn("pin", h.lower())   # asks a supervisor to log in
        c.post("/kiosk/do/login", {"pin": "9999"})
        h = c.get(f"/kiosk/m/moclose?id={self.mo.pk}").content.decode()
        self.assertIn("Running on Barbara", h)
        c.post("/kiosk/do/moClose", {"id": self.mo.pk, "why": "Cancelled", "qty": "10", "scrap": "0"}, HTTP_X_IN_MODAL="1")
        self.assertEqual(MO.objects.get(pk=self.mo.pk).status, "CLOSE")
