"""Tap In: someone covers a line (the operator's lunch or break) while it keeps running, then the operator taps back."""
from django.core.cache import cache
from django.test import Client, TestCase

from hmi import engine
from hmi.models import ShiftRun
from plant.demo import seed_demo
from plant.models import Person

PINS = {"J. Ortiz": "1111", "M. Lee": "2222", "K. Patel": "3333"}


class TapIn(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.c = Client(HTTP_HX_REQUEST="true")
        self.c.post("/kiosk/do/station", {"line": "Barbara"})
        self.sh = ShiftRun.objects.get(line="Barbara", active=True)
        self.main = self.sh.person
        self.relief, self.other = [Person.objects.get(name=n) for n in PINS if n != self.main.name][:2]

    def tap(self, action, who):
        return self.c.post(f"/kiosk/do/{action}", {"user": who.pk, "pin": PINS[who.name]})

    def live(self):
        return ShiftRun.objects.get(line="Barbara", active=True)

    def test_cover_then_tap_back(self):
        self.assertContains(self.c.get("/kiosk/r/banner"), "Tap In")
        self.tap("tapIn", self.relief)
        cover = self.live()
        self.assertEqual((cover.person, cover.relief_for, cover.mo), (self.relief, self.main, self.sh.mo))   # same MO, their own log
        self.sh.refresh_from_db()
        self.assertFalse(self.sh.active)                               # the operator keeps everything up to now
        self.assertContains(self.c.get("/kiosk/r/banner"), f"Covering for {self.main.name}")
        r = self.tap("tapBack", self.other)                            # only the operator being covered taps back
        self.assertContains(r, f"only {self.main.name} can tap back in")
        self.assertEqual(self.live().pk, cover.pk)
        self.tap("tapBack", self.main)
        back = self.live()
        self.assertEqual((back.person, back.relief_for), (self.main, None))
        cover.refresh_from_db()
        self.assertFalse(cover.active)

    def test_a_second_relief_still_covers_the_operator(self):
        self.tap("tapIn", self.relief)
        self.tap("tapIn", self.other)
        self.assertEqual((self.live().person, self.live().relief_for), (self.other, self.main))

    def test_no_training_check_and_not_yourself(self):
        self.relief.trained.clear()
        r = engine.execute("tapIn", {"line": "Barbara"}, engine.Ctx(user=self.relief))
        self.assertTrue(r["ok"], r)
        r = engine.execute("tapIn", {"line": "Barbara"}, engine.Ctx(user=self.main))
        self.assertFalse(r["ok"])
        self.assertIn("tap back in", r["error"])

    def test_nobody_to_cover(self):
        ShiftRun.objects.filter(line="Barbara").update(active=False, active_machine=None)
        r = engine.execute("tapIn", {"line": "Barbara"}, engine.Ctx(user=self.relief))
        self.assertFalse(r["ok"])
