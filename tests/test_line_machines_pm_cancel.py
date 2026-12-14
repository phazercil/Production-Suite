"""Machines on a line in the machine pickers (Barbara › P7 Pleater), Cancelled requests (entered by mistake) left out
of everything, and PM tasks the operator does at shift start."""
import json
from datetime import timedelta

from django.test import Client, TestCase
from django.utils import timezone

from hmi import engine, pm
from hmi.models import PMTask, Person, ShiftRun, Ticket
from maintenance import reliability
from maintenance.models import Asset
from plant.demo import seed_demo
from plant.models import Machine, Shift


class Base(TestCase):
    def setUp(self):
        seed_demo(reset=True)
        self.p7 = Asset.objects.create(name="P7 Pleater", machine="Barbara", kind="machine")
        self.bander = Asset.objects.create(name="Bander", machine="Barbara", kind="machine")
        Asset.objects.create(name="Pleater head", machine="Barbara", kind="assembly", parent=self.p7)
        self.admin = Person.objects.get(pin="9999")
        self.c = Client()
        self.c.get("/maintenance/")
        self.c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")


class LineMachines(Base):
    def test_pickers_and_what_is_saved(self):
        ch = engine.machine_choices(["Barbara", "Salvatore"])
        self.assertEqual([c["label"] for c in ch], ["Barbara", "Barbara › Bander", "Barbara › P7 Pleater", "Barbara › P7 Pleater › Pleater head",
                                                    "Salvatore"])   # everything on the line, as its path
        self.p7.active = False
        self.p7.save()
        self.assertEqual([c["label"] for c in engine.machine_choices(["Barbara"])], ["Barbara", "Barbara › Bander"])   # out of service: it and what's under it
        self.p7.active = True
        self.p7.save()
        self.assertEqual(engine.split_machine(f"Barbara|{self.p7.pk}"), ("Barbara", self.p7))
        self.assertEqual(engine.split_machine(f"Salvatore|{self.p7.pk}"), ("Salvatore", None))   # not that line's
        h = self.c.get("/maintenance/?tab=requests").content.decode()
        self.assertIn(f'value="Barbara|{self.p7.pk}"', h)
        self.assertIn("Barbara › P7 Pleater", h)
        self.c.post("/maintenance/do/ticketAdd", {"machine": f"Barbara|{self.p7.pk}", "type": "Other", "notes": "x", "back": "/maintenance/"})
        t = Ticket.objects.order_by("-id").first()
        self.assertEqual((t.machine, t.asset), ("Barbara", self.p7))
        r = engine.execute("pmSave", {"machine": f"Barbara|{self.bander.pk}", "title": "Grease bander", "every": "7", "unit": "days"}, engine.Ctx(user=self.admin))
        self.assertTrue(r["ok"], r)
        task = PMTask.objects.get(pk=r["data"]["id"])
        self.assertEqual((task.machine, task.asset, task.machine_choice), ("Barbara", self.bander, f"Barbara|{self.bander.pk}"))
        self.assertIn(f'value="Barbara|{self.bander.pk}" selected', self.c.get(f"/maintenance/?tab=pm&edit={task.pk}").content.decode())


class Cancelled(Base):
    def test_left_out_everywhere_and_can_be_put_back(self):
        now = timezone.now()
        t = Ticket.objects.create(t=now - timedelta(days=2), machine="Barbara", by="Test", type="Test request", priority="High")
        n = Ticket.objects.count()

        def fails():
            return sum(r["failures"] for r in reliability.build(now, 30, "Barbara")["rows"])
        before = fails()
        self.c.post("/maintenance/do/ticketSet", {"id": t.pk, "status": "Cancelled", "note": "a test", "back": "/maintenance/"})
        t = Ticket.all_objects.get(pk=t.pk)
        self.assertEqual(t.status, "Cancelled")
        self.assertEqual(Ticket.objects.count(), n - 1)   # every list, count and report
        self.assertEqual(fails(), before - 1)   # reliability (failures, MTBF) leaves it out
        self.assertNotIn("Test request", self.c.get("/maintenance/?tab=requests").content.decode())
        h = self.c.get("/maintenance/?tab=done&show=cancelled").content.decode()
        self.assertIn("Test request", h)
        self.assertIn("Cancelled, entered by mistake (1)", h)
        self.c.post("/maintenance/do/ticketSet", {"id": t.pk, "status": "Open", "back": "/maintenance/"})   # put back
        self.assertTrue(Ticket.objects.filter(pk=t.pk, status="Open").exists())

    def test_a_cancelled_pm_request_lets_a_new_one_open(self):
        task = PMTask.objects.create(machine="Barbara", title="Oil", every=1, unit="days", created=timezone.now() - timedelta(days=5))
        t = pm.open_request(task, timezone.now())
        self.assertEqual(t.open_pm, task.pk)
        engine.execute("ticketSet", {"id": t.pk, "status": "Cancelled"}, engine.Ctx(user=self.admin))
        self.assertIsNone(Ticket.all_objects.get(pk=t.pk).open_pm)
        self.assertEqual([x.pm_id for x in pm.check(timezone.now()) if x.pm_id == task.pk], [task.pk])


class OperatorPm(Base):
    def test_on_start_shift_and_logged_done(self):
        long_ago = timezone.now() - timedelta(days=10)
        task = PMTask.objects.create(machine="Barbara", title="Wipe the knife", every=1, unit="days", operator_at="start", steps="Lock out\nWipe",
                                     created=long_ago, last_done=long_ago)
        self.assertEqual([x for x in pm.check(timezone.now()) if x.pm_id == task.pk], [])   # no request: the operator does it
        self.assertEqual(pm.due_at_start("Barbara", timezone.now()), [task])
        ShiftRun.objects.filter(machine__name="Barbara").update(active=False)
        op = Person.objects.get(pin="1111")
        oc = Client()
        oc.post("/api/hmi/login", json.dumps({"pin": "1111"}), content_type="application/json")
        h = oc.get("/kiosk/m/start?line=Barbara").content.decode()
        self.assertIn("PM due on Barbara", h)
        self.assertIn("Wipe the knife", h)
        r = engine.execute("startShift", {"line": "Barbara", "safety": [True] * len(engine.config()["safety"]), "pmTasks": [str(task.pk)]},
                           engine.Ctx(user=op, line="Barbara"))
        self.assertTrue(r["ok"], r)
        task.refresh_from_db()
        self.assertEqual(task.last_by, op.name)
        self.assertEqual(pm.due_at_start("Barbara", timezone.now()), [])
        done = Ticket.objects.get(pm=task)
        self.assertEqual((done.status, done.by), ("Closed", op.name))   # in PM history
        # the PM form saves who does it, and the shifts
        shift = Shift.objects.first().name
        r = engine.execute("pmSave", {"id": task.pk, "machine": "Barbara", "title": "Wipe the knife", "every": "1", "unit": "days",
                                      "operator_at": "end", "shifts": [shift, "Not a shift"]}, engine.Ctx(user=self.admin))
        self.assertTrue(r["ok"], r)
        task.refresh_from_db()
        self.assertEqual((task.operator_at, task.shifts), ("end", [shift]))
        engine.execute("pmSave", {"id": task.pk, "machine": "Barbara", "title": "Wipe the knife", "every": "1", "unit": "days",
                                  "operator_at": "", "shifts": [shift]}, engine.Ctx(user=self.admin))
        task.refresh_from_db()
        self.assertEqual((task.operator_at, task.shifts), ("", []))   # a maintenance request: no shifts

    def test_only_on_its_shifts(self):
        long_ago = timezone.now() - timedelta(days=10)
        task = PMTask.objects.create(machine="Barbara", title="Check the guard", every=1, unit="days", operator_at="start",
                                     shifts=["2nd shift"], created=long_ago, last_done=long_ago)
        self.assertEqual(pm.due_on("Barbara", timezone.now(), "start", "1st shift"), [])
        self.assertEqual(pm.due_on("Barbara", timezone.now(), "start", "2nd shift"), [task])
        task.shifts = []
        task.save()
        self.assertEqual(pm.due_on("Barbara", timezone.now(), "start", "1st shift"), [task])   # none ticked: any shift

    def test_on_end_shift_and_logged_done(self):
        long_ago = timezone.now() - timedelta(days=10)
        sh = ShiftRun.objects.get(line="Barbara", active=True)
        task = PMTask.objects.create(machine="Barbara", title="Blow out the pleater", every=1, unit="days", operator_at="end",
                                     shifts=[sh.shift_name] if sh.shift_name else [], created=long_ago, last_done=long_ago)
        self.assertEqual(pm.due_at_start("Barbara", timezone.now()), [])   # not on Start shift
        op = sh.person or Person.objects.get(pin="1111")
        r = engine.execute("endShift", {"line": "Barbara", "rolls": "0", "endRoll": "R1", "pmTasks": [str(task.pk)]}, engine.Ctx(user=op, line="Barbara"))
        self.assertTrue(r["ok"], r)
        self.assertIn("Blow out the pleater", r["msg"])
        task.refresh_from_db()
        self.assertEqual(task.last_by, op.name)
        self.assertEqual(Ticket.objects.get(pm=task).status, "Closed")
