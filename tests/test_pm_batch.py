"""PM tasks: whole days count by calendar day; a task tied to a scheduled break shows on the kiosk from that break's
start; a task copied to other machines or onto another asset; an asset deleted with what came with it unused; and
parts listed for a machine error code, shown on the kiosk while the machine shows it."""
import datetime
import json
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from hmi import engine, pm
from hmi.models import MachineError, PMTask, ShiftRun, Ticket
from maintenance import errorlog
from maintenance.models import Asset, ErrorPart, InventoryItem, Meter, PMPart
from plant.demo import seed_demo
from plant.models import Person, Shift, ShiftBreak
from plant.util import local

from .test_suite import no_planned_time


class Base(TestCase):
    def setUp(self):
        no_planned_time(self)
        cache.clear()
        seed_demo(reset=True)
        self.lead = Person.objects.get(pin="9999")
        self.now = timezone.now()

    def ex(self, command, user=None, **p):
        return engine.execute(command, p, engine.Ctx(user=user or self.lead))


class CalendarDays(Base):
    def test_a_daily_task_is_due_the_next_day_whatever_the_time(self):
        today = local(self.now).replace(hour=23, minute=50, second=0, microsecond=0)
        t = PMTask.objects.create(machine="Barbara", title="Sweep", every=1, unit="days", created=today - timedelta(days=5),
                                  last_done=today - timedelta(days=1, minutes=-5))   # 11:55 pm yesterday: under 24 hours ago
        self.assertEqual(pm.used(t, today), 1.0)
        t.every = 2
        self.assertEqual(pm.used(t, today), 1.0)   # not due till the day after
        t.every, t.last_done = 0.5, today - timedelta(hours=6)
        self.assertEqual(pm.used(t, today), 0.25)   # part days: by the clock

    def test_an_operator_task_counts_the_shift_day(self):
        t = PMTask(machine="Barbara", operator_at="end", every=1, unit="days")
        mon_shift = timezone.make_aware(datetime.datetime(2026, 12, 14, 16))
        with mock.patch("hmi.engine.machine_window", return_value={"s": mon_shift, "e": mon_shift + timedelta(hours=8), "noShift": False}):
            self.assertEqual(pm.day_of(t, mon_shift + timedelta(hours=8, minutes=10)), datetime.date(2026, 12, 14))   # just after midnight


class BreakTasks(Base):
    def setUp(self):
        super().setUp()
        sh = Shift.objects.first()
        ShiftBreak.objects.create(shift=sh, label="Shut-down", start="23:45", end="00:00")
        self.c = Client()
        self.c.post("/api/hmi/login", json.dumps({"pin": "1111"}), content_type="application/json")
        self.cmd = lambda n, p: self.c.post("/api/hmi/cmd", json.dumps({"name": n, "p": p, "line": "Barbara"}), content_type="application/json").json()   # noqa: E731
        assert self.cmd("coOpen", {})["ok"]
        assert self.cmd("coEnd", {"rolls": 1, "checks": [True] * 10, "qty": 100, "scrap": 0})["ok"]
        self.sh = ShiftRun.objects.get(line="Barbara", active=True)

    def test_save_needs_a_break_on_the_schedule(self):
        r = self.ex("pmSave", machine="Barbara", title="Remove debris", every="1", unit="days", operator_at="break", at_break="Coffee")
        self.assertIn("No shift has a break called Coffee", r["error"])
        r = self.ex("pmSave", machine="Barbara", title="Remove debris", every="1", unit="days", operator_at="break", at_break="shut-down")
        self.assertTrue(r["ok"], r)
        self.assertEqual(PMTask.objects.get(title="Remove debris").at_break, "shut-down")

    def test_shows_from_the_break_and_ticks_off(self):
        t = PMTask.objects.create(machine="Barbara", title="Remove debris", every=1, unit="days", operator_at="break", at_break="Shut-down",
                                  created=self.now - timedelta(days=3))
        self.assertEqual(pm.due_in_break(self.sh, self.now), [])   # no shut-down yet
        win = [(self.now - timedelta(minutes=5), self.now + timedelta(minutes=10), "Shut-down")]
        with mock.patch("hmi.engine.planned_windows", side_effect=lambda sh, kinds=False, worked=False: win if kinds else [w[:2] for w in win]):
            self.assertEqual(pm.due_in_break(self.sh, self.now), [t])
            page = self.c.get("/kiosk/m/pmbreak").content.decode()
            self.assertIn("Remove debris", page)
            t.shifts = ["Nope"]
            t.save()
            self.assertEqual(pm.due_in_break(self.sh, self.now), [])   # another shift's
            t.shifts = []
            t.save()
            r = self.cmd("pmBreakDone", {"tasks": [str(t.pk)]})
            self.assertTrue(r["ok"], r)
            self.assertEqual(pm.due_in_break(self.sh, self.now), [])
        self.assertTrue(Ticket.objects.filter(pm=t, status="Closed").exists())


class CopyTasks(Base):
    def test_also_on_other_machines(self):
        top = Asset.objects.create(name="P7 Pleater", machine="Salvatore", kind="machine")
        item = InventoryItem.objects.create(name="Grease")
        r = self.ex("pmSave", machine="Barbara", title="Grease chain", every="7", unit="days", also=["Salvatore", "William", "Barbara"])
        self.assertTrue(r["ok"], r)
        self.assertIn("Also added on Salvatore, William", r["msg"])
        t = PMTask.objects.get(machine="Barbara", title="Grease chain")
        PMPart.objects.create(task=t, item=item, qty=1)
        a = Asset.objects.create(name="P7 Pleater", machine="Barbara", kind="machine")
        t.asset = a
        t.save()
        r = self.ex("pmSave", id=t.pk, machine="Barbara", asset=a.pk, title="Grease chain", every="7", unit="days", also=["Salvatore", "William"])
        self.assertIn("Already on William: left as it was", r["msg"])   # same title there (no asset)
        c = PMTask.objects.get(machine="Salvatore", asset=top)
        self.assertEqual(c.parts.count(), 1)   # the asset of the same name there, with its parts
        self.assertIsNone(c.last_done)

    def test_copy_only_pm_tasks_onto_an_asset(self):
        p7 = Asset.objects.create(name="P7 Pleater", machine="Salvatore", kind="machine")
        p3 = Asset.objects.create(name="P3 Pleater", machine="Salvatore", kind="machine")
        PMTask.objects.create(machine="Salvatore", asset=p7, title="Clean rollers", every=7, created=self.now, last_done=self.now)
        r = self.ex("assetCopyPm", id=p7.pk, to=f"a:{p3.pk}")
        self.assertTrue(r["ok"], r)
        c = PMTask.objects.get(asset=p3)
        self.assertEqual((c.title, c.machine, c.last_done), ("Clean rollers", "Salvatore", None))
        self.assertEqual(Asset.objects.filter(machine="Salvatore").count(), 2)   # no new asset
        self.assertIn("Already there: Clean rollers", self.ex("assetCopyPm", id=p7.pk, to=f"a:{p3.pk}")["msg"])

    def test_delete_with_what_came_with_it(self):
        a = Asset.objects.create(name="P7 Pleater", machine="Salvatore", kind="machine")
        PMTask.objects.create(machine="Salvatore", asset=a, title="Clean rollers", every=7, created=self.now)
        Meter.objects.create(name="Cycles", machine="Salvatore", asset=a)
        r = self.ex("assetDelete", id=a.pk)
        self.assertTrue(r["ok"], r)
        self.assertIn("1 PM task never done", r["msg"])
        self.assertFalse(PMTask.objects.filter(title="Clean rollers").exists())
        b = Asset.objects.create(name="P3 Pleater", machine="Salvatore", kind="machine")
        PMTask.objects.create(machine="Salvatore", asset=b, title="Done once", every=7, created=self.now, last_done=self.now)
        self.assertIn("1 PM task that has been done", self.ex("assetDelete", id=b.pk)["error"])


class ErrorParts(Base):
    def test_parts_for_a_code(self):
        belt = InventoryItem.objects.create(name="Belt", qty=1, location="Bin A4")
        fuse = InventoryItem.objects.create(name="Fuse", qty=10)
        self.assertTrue(self.ex("errorPartSet", code="E-204", item=belt.pk, qty="2", note="LH side")["ok"])
        self.assertTrue(self.ex("errorPartSet", code="E-204", item=fuse.pk, line="Salvatore")["ok"])
        self.assertTrue(self.ex("errorPartSet", code="E-204", item=belt.pk, qty="1", line="Barbara")["ok"])
        self.assertFalse(self.ex("errorPartSet", code="E-204", item=belt.pk, qty="0")["ok"])
        got = errorlog.parts_for("E-204", "Barbara")
        self.assertEqual([(x["item"].name, x["p"].qty, x["enough"]) for x in got], [("Belt", 1.0, True)])   # Barbara's own wins; not Salvatore's fuse
        self.assertEqual({x["item"].name for x in errorlog.parts_for("E-204", "Salvatore")}, {"Belt", "Fuse"})
        self.assertFalse(errorlog.parts_for("E-204", "William")[0]["enough"])   # 2 needed, 1 in stock
        x = ErrorPart.objects.get(line="Salvatore")
        self.assertTrue(self.ex("errorPartRemove", id=x.pk)["ok"])
        self.assertEqual(errorlog.parts_now("William", ["E-204", "E-999"])[0]["code"], "E-204")

    def test_on_the_kiosk(self):
        belt = InventoryItem.objects.create(name="Belt", qty=4, location="Bin A4")
        self.ex("errorPartSet", code="E-204", item=belt.pk)
        from hmi.kscreen import _error_parts
        s = mock.Mock(station="Barbara", current_errors=lambda: [mock.Mock(code="E-204")])
        self.assertEqual(_error_parts(s)[0]["parts"][0]["item"], belt)


class Pages(Base):
    def test_pages(self):
        c = Client()
        c.get("/quality/")
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        belt = InventoryItem.objects.create(name="Belt", qty=4, location="Bin A4")
        MachineError.objects.create(line="Barbara", start=self.now - timedelta(hours=1), code="E-204", source="feed")
        self.ex("errorPartSet", code="E-204", item=belt.pk)
        page = c.get("/maintenance/?tab=errors&code=E-204").content.decode()
        self.assertIn("Parts that fix it", page)
        self.assertIn("Bin A4", page)
        p7 = Asset.objects.create(name="P7 Pleater", machine="Salvatore", kind="machine")
        PMTask.objects.create(machine="Salvatore", asset=p7, title="Clean rollers", every=7, created=self.now)
        page = c.get(f"/maintenance/asset-copy?id={p7.pk}&what=pm").content.decode()
        self.assertIn("Copy PM tasks", page)
        page = c.get("/maintenance/?tab=pm").content.decode()
        self.assertIn('name="at_break"', page)
        self.assertIn('name="also" value="Salvatore"', page)
