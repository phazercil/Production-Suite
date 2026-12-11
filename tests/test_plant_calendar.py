"""The Plant Calendar (/schedule/) is the one place shifts are edited: times, days and breaks, authorized downtime
(start-up, shut-down) and seasonal variants. Admin › Machine schedule and Scheduler › Lines & Shifts show them."""
import json
from datetime import date

from django.test import Client, TestCase

from plant.demo import seed_demo
from plant.models import Shift, ShiftVariant


class PlantCalendarTests(TestCase):
    def setUp(self):
        seed_demo(reset=True)
        self.c = Client()
        self.c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        self.s = Shift.objects.get(name="2nd shift")

    def shift_form(self, **kw):
        s = self.s
        d = {"id": s.id, "name": s.name, "start": s.start, "end": s.end, "days": [str(x) for x in s.days],
             "bLabel": [b.label for b in s.breaks.all()], "bStart": [b.start for b in s.breaks.all()], "bEnd": [b.end for b in s.breaks.all()]}
        d.update(kw)
        return d

    def test_authorized_downtime_keeps_what_was_typed(self):
        r = self.c.post("/schedule/do/breakAdd", self.shift_form(end="00:00", kind="shutdown"))   # the end changed in the same form
        self.assertIn("msg=", r["Location"])
        s = Shift.objects.get(pk=self.s.pk)
        self.assertEqual(s.end, "00:00")
        self.assertTrue(s.breaks.filter(label="Shut-down", start="23:45", end="00:00").exists())
        self.c.post("/schedule/do/breakAdd", self.shift_form(end="00:00", kind="startup"))
        self.assertTrue(Shift.objects.get(pk=self.s.pk).breaks.filter(label="Start-up").exists())

    def test_the_x_removes_a_break(self):
        """Each break row has a ✕: a phone's time list has no blank to clear the times with."""
        self.c.post("/schedule/do/breakAdd", self.shift_form(kind="startup"))
        self.s.refresh_from_db()
        labels = [b.label for b in self.s.breaks.all()]
        page = self.c.get("/schedule/").content.decode()
        self.assertIn('aria-label="Remove Start-up"', page)
        r = self.c.post("/schedule/do/shift", self.shift_form(drop=str(labels.index("Start-up"))))
        self.assertIn("msg=", r["Location"])
        self.assertEqual([b.label for b in Shift.objects.get(pk=self.s.pk).breaks.all()], [x for x in labels if x != "Start-up"])

    def test_seasonal_variant_added_saved_and_removed(self):
        self.c.post("/schedule/do/varAdd", self.shift_form())
        v = ShiftVariant.objects.get(shift=self.s)
        r = self.c.post("/schedule/do/var", {"v_id": v.id, "name": "July hours", "from": "2027-07-01", "to": "2027-07-31", "start": "15:00",
                                             "end": "00:30", "days": ["1", "2", "3"], "bLabel": ["Lunch", ""], "bStart": ["19:00", ""], "bEnd": ["19:30", ""]})
        self.assertIn("msg=", r["Location"])
        v.refresh_from_db()
        self.assertEqual((v.name, v.date_from, v.end, v.days, v.breaks), ("July hours", date(2027, 7, 1), "00:30", [1, 2, 3],
                                                                         [{"label": "Lunch", "start": "19:00", "end": "19:30"}]))
        bad = self.c.post("/schedule/do/var", {"v_id": v.id, "name": "x", "from": "2027-08-01", "to": "2027-07-01", "start": "15:00", "end": "23:00"})
        self.assertIn("err=", bad["Location"])
        self.c.post("/schedule/do/varDel", {"v_id": v.id})
        self.assertFalse(ShiftVariant.objects.filter(pk=v.pk).exists())

    def test_needs_change_the_schedule(self):
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "1111"}), content_type="application/json")   # an operator
        r = c.post("/schedule/do/breakAdd", self.shift_form(kind="shutdown"))
        self.assertIn("err=", r["Location"])
        self.assertFalse(Shift.objects.get(pk=self.s.pk).breaks.filter(label="Shut-down").exists())
