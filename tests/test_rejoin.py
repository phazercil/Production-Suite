"""Rejoining a shift that the calendar cut short (supervisor/rejoin.py): the log after it is cut at the shift's real
end, the piece before the cut joins on with its records, stops nobody logged are made from the machine data, and
everything is kept in the history."""
import json
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from hmi import engine
from hmi.models import Downtime, MoRun, PpmReading, ShiftRun
from instructions.models import Capture, Instruction
from plant.demo import seed_demo
from plant.models import Machine, Person
from supervisor import build, rejoin
from supervisor.models import HistoryEdit

from .test_suite import no_planned_time


class Rejoin(TestCase):
    def setUp(self):
        no_planned_time(self)
        cache.clear()
        seed_demo(reset=True)
        self.admin = Person.objects.get(pin="9999")
        self.m = Machine.objects.get(name="Barbara")
        ShiftRun.objects.filter(machine=self.m).delete()
        day = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)
        self.t = lambda h, mi=0: day + timedelta(hours=h, minutes=mi)   # noqa: E731  (yesterday, local)
        self.a = ShiftRun.objects.create(machine=self.m, line="Barbara", shift_name="2nd Shift", user_name="Ann", start=self.t(16), end=self.t(20),
                                         active=False, count=240)
        self.b = ShiftRun.objects.create(machine=self.m, line="Barbara", shift_name=engine.NO_SHIFT, start=self.t(20), end=self.t(31),
                                         active=False, count=0)
        for sh, h0, h1 in ((self.a, 16, 20), (self.b, 20, 31)):
            for i in range(1, (h1 - h0) * 60 + 1):
                t = self.t(h0, i)
                stopped = sh is self.b and (self.t(21) < t <= self.t(21, 10) or t > self.t(24))   # a 10-minute stop at 9, off after midnight
                PpmReading.objects.create(machine=self.m, line="Barbara", shift=sh, t=t, ppm=0 if stopped else 20, units=0 if stopped else 1,
                                          run=not stopped, planned=False)
        self.b.count = PpmReading.objects.filter(shift=self.b).count() - PpmReading.objects.filter(shift=self.b, run=False).count()
        self.b.save()
        MoRun.objects.create(shift=self.b, line="Barbara", mo="306785", item="AQ1042", qty=100, start_time=self.t(20, 30), end_time=self.t(23))
        x = Instruction.objects.create(doc_no="WI-900", title="t", kind="operation", created=timezone.now())
        Capture.objects.create(instruction=x, step="s", label="Glue", kind="number", value="180", machine="Barbara", shift=self.b, who="Ann", t=self.t(26))
        self.after_midnight_capture = Capture.objects.get()

    def ex(self, **p):
        return engine.execute("logRejoin", p, engine.Ctx(user=self.admin))

    def test_offer_uses_the_calendar_now(self):
        with mock.patch("supervisor.rejoin.scheduled_end", return_value=self.t(24)):
            o = rejoin.offer(self.a)
        self.assertEqual((o["next"], o["end"], o["whole"]), (self.b, self.t(24), False))
        with mock.patch("supervisor.rejoin.scheduled_end", return_value=self.t(20)):   # calendar not changed: the whole next log
            self.assertTrue(rejoin.offer(self.a)["whole"])
        self.assertIsNone(rejoin.offer(self.b))   # nothing right after it

    def test_rejoin_to_midnight(self):
        r = self.ex(id=self.a.pk, end=timezone.localtime(self.t(24)).strftime("%Y-%m-%dT%H:%M"), why="2nd shift ran to midnight")
        self.assertTrue(r["ok"], r)
        self.a.refresh_from_db()
        self.assertEqual((self.a.start, self.a.end, self.a.shift_name, self.a.user_name), (self.t(16), self.t(24), "2nd Shift", "Ann"))
        self.assertFalse(ShiftRun.objects.filter(pk=self.b.pk).exists())   # the 8 pm – midnight piece joined on
        rest = ShiftRun.objects.get(machine=self.m, start=self.t(24))
        self.assertEqual((rest.end, rest.shift_name), (self.t(31), engine.NO_SHIFT))
        self.assertEqual(PpmReading.objects.filter(shift=self.a).count(), 8 * 60)
        self.assertEqual(self.a.count, 8 * 60 - 10)   # counted from the minute readings
        self.assertEqual(rest.count, 0)
        self.assertEqual(MoRun.objects.get(line="Barbara", start_time=self.t(20, 30)).shift_id, self.a.pk)
        self.assertEqual(Capture.objects.get().shift_id, rest.pk)   # after midnight: stays with the night log
        d = Downtime.objects.get(shift=self.a)
        self.assertEqual((d.start_time, d.end_time, d.reason), (self.t(21), self.t(21, 10), None))   # made from the machine data
        self.assertIn("1 stop in the joined time was added", r["msg"])
        self.assertTrue(HistoryEdit.objects.filter(kind="log", obj_id=self.a.pk, field="Rejoined", why="2nd shift ran to midnight").exists())
        self.assertTrue(HistoryEdit.objects.filter(kind="log", obj_id=self.b.pk, field="Joined into").exists())
        self.assertIsNotNone(self.a.uptime)

    def test_guards(self):
        self.b.user_name = "Bob"
        self.b.save()
        r = self.ex(id=self.a.pk, end="")
        self.assertIn("Bob was logged in", r.get("error", ""))
        self.assertEqual(ShiftRun.objects.filter(machine=self.m).count(), 2)   # nothing was cut
        self.b.user_name = ""
        self.b.save()
        self.assertFalse(self.ex(id=self.a.pk, end=timezone.localtime(self.t(19)).strftime("%Y-%m-%dT%H:%M"))["ok"])   # before it ends
        self.assertFalse(self.ex(id=self.b.pk)["ok"])   # nothing after it
        self.assertFalse(engine.execute("logRejoin", {"id": self.a.pk}, engine.Ctx(user=Person.objects.get(pin="1111")))["ok"])   # operators can't

    def test_split_moves_every_kind_of_record(self):
        from hmi.models import PlannedTime
        moved = {m for m, _, _ in build.MOVE} | {Downtime, PlannedTime}
        self.assertEqual({r.related_model for r in ShiftRun._meta.related_objects} - moved, set())

    def test_page(self):
        c = Client()
        c.get("/quality/")
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        with mock.patch("supervisor.rejoin.scheduled_end", return_value=self.t(24)):
            page = c.get(f"/supervisor/build/{self.a.pk}/").content.decode()
        self.assertIn("Rejoin the shift", page)
        self.assertIn(timezone.localtime(self.t(24)).strftime("%Y-%m-%dT%H:%M"), page)
        r = c.post(f"/supervisor/build/{self.a.pk}/rejoin", {"end": timezone.localtime(self.t(24)).strftime("%Y-%m-%dT%H:%M"), "why": "ran late"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(ShiftRun.objects.get(pk=self.a.pk).end, self.t(24))
