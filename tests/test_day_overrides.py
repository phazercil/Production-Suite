"""Schedule › a day: a shift's own breaks and lunch that day, planned downtime, and which machines run it."""
import json
from datetime import timedelta

from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from hmi import engine
from plant.demo import seed_demo
from plant.models import Machine, PlantDay, Shift
from plant.schedule import book, forget


class DayOverrides(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.d = timezone.localdate() + timedelta(days=7)
        while (self.d.weekday() + 1) % 7 not in (1, 2, 3, 4, 5):
            self.d += timedelta(days=1)
        self.s = Shift.objects.order_by("sort", "id").first()
        self.bar, self.sal = Machine.objects.get(name="Barbara"), Machine.objects.get(name="Salvatore")
        self.c = Client()
        self.c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")

    def save(self, **extra):
        s = self.s
        data = {"day": self.d.isoformat(), "kind": "", "note": "", f"mx{s.id}": "1",
                f"m{s.id}": [str(m.id) for m in Machine.objects.filter(active=True)]}
        data.update(extra)
        r = self.c.post("/schedule/do/day", data)
        self.assertEqual(r.status_code, 302, r)
        forget()
        return PlantDay.objects.filter(day=self.d).first()

    def test_nothing_changed_keeps_the_day_normal(self):
        usual = [b for b in self.s.breaks.all()]
        pd = self.save(**{f"brk{self.s.id}": "1", f"kl{self.s.id}": [b.label for b in usual], f"ka{self.s.id}": [b.start for b in usual],
                          f"kb{self.s.id}": [b.end for b in usual]})
        self.assertIsNone(pd)

    def test_own_breaks_and_planned_downtime(self):
        sid = self.s.id
        pd = self.save(**{f"brk{sid}": "1", f"kl{sid}": ["Lunch", ""], f"ka{sid}": ["12:30", ""], f"kb{sid}": ["13:00", ""],
                          f"dl{sid}": ["Safety meeting"], f"da{sid}": ["08:00"], f"db{sid}": ["08:30"]})
        o = pd.shifts[str(sid)]
        self.assertEqual(o["breaks"], [{"label": "Lunch", "start": "12:30", "end": "13:00"}])
        self.assertEqual(o["down"], [{"label": "Safety meeting", "start": "08:00", "end": "08:30"}])
        x = book().on(sid, self.d)
        labels = [(b["label"], b["start"]) for b in x["breaks"]]
        self.assertEqual(labels, [("Lunch", "12:30"), ("Planned downtime: Safety meeting", "08:00")])
        # the kiosk's planned time for a machine on that shift follows it
        shifts = engine._machine_day_shifts(self.bar, self.d)
        self.assertIn("Planned downtime: Safety meeting", [b["label"] for x in shifts for b in x["breaks"]])

    def test_machines_running_that_day(self):
        sid = self.s.id
        pd = self.save(**{f"m{sid}": [str(self.bar.id)]})
        self.assertNotIn(self.sal.id, pd.shifts[str(sid)]["machines"])
        self.assertIsNotNone(book().on(sid, self.d, self.bar.id))
        self.assertIsNone(book().on(sid, self.d, self.sal.id))
        self.assertIsNotNone(book().on(sid, self.d))           # the plant-wide view still has the shift
        self.assertNotIn(sid, [x["id"] for x in engine._machine_day_shifts(self.sal, self.d)])
        self.assertIn(sid, [x["id"] for x in engine._machine_day_shifts(self.bar, self.d)])

    def test_bad_time_is_refused(self):
        sid = self.s.id
        r = self.c.post("/schedule/do/day", {"day": self.d.isoformat(), "kind": "", f"dl{sid}": ["x"], f"da{sid}": ["25:00"], f"db{sid}": ["08:00"]})
        self.assertIn("err=", r["Location"])
        self.assertFalse(PlantDay.objects.filter(day=self.d).exists())

    def test_day_page_shows_the_choices(self):
        h = self.c.get(f"/schedule/?month={self.d:%Y-%m}&day={self.d.isoformat()}").content.decode()
        self.assertIn("Planned downtime", h)
        self.assertIn("Machines running", h)
        self.assertIn('name="m%d"' % self.s.id, h)
