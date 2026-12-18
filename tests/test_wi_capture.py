"""Data capture in work instruction steps (instructions/capture.py): a step asks for a value, the kiosk records it with
the line, shift, MO, part, person and time, and a changeover step can't be ticked until it's recorded."""
import json

from django.core.cache import cache
from django.test import Client, TestCase

from hmi import engine
from hmi.engine import Need
from hmi.models import ShiftRun
from instructions import capture
from instructions.models import Capture, Instruction
from plant.demo import seed_demo
from plant.models import Machine, Person

from .test_suite import no_planned_time


class CaptureRules(TestCase):
    def test_clean(self):
        self.assertIsNone(capture.clean({"kind": ""}))
        self.assertEqual(capture.clean({"kind": "number", "label": "Glue temp", "unit": "°F", "min": "175", "max": "185"}),
                         {"kind": "number", "label": "Glue temp", "unit": "°F", "min": "175", "max": "185"})
        self.assertEqual(capture.clean({"kind": "signoff"})["label"], "Sign-off")   # named by its kind when left blank
        with self.assertRaises(Need):
            capture.clean({"kind": "number", "min": "190", "max": "180"})
        with self.assertRaises(Need):
            capture.clean({"kind": "number", "min": "hot"})

    def test_judge(self):
        cap = {"kind": "number", "label": "Glue temp", "min": "175", "max": "185"}
        self.assertEqual(capture.judge(cap, "180", "Ann")[4], True)
        self.assertEqual(capture.judge(cap, "185.5", "Ann")[4], False)   # nothing rounded
        self.assertEqual(capture.judge({"kind": "number", "label": "Gap", "min": "", "max": "2"}, "-1", "Ann")[4], True)
        self.assertIsNone(capture.judge({"kind": "number", "label": "Gap"}, "4", "Ann")[4])   # no limits: not judged
        with self.assertRaises(Need):
            capture.judge(cap, "", "Ann")
        with self.assertRaises(Need):
            capture.judge(cap, "warm", "Ann")
        self.assertEqual(capture.judge({"kind": "yesno", "label": "Guard on", "expect": "yes"}, "no", "Ann")[4], False)
        self.assertEqual(capture.judge({"kind": "signoff", "label": "Sign-off"}, "", "Ann")[0], "Ann")
        with self.assertRaises(Need):
            capture.judge({"kind": "signoff", "label": "Sign-off"}, "", "system")
        self.assertEqual(capture.limits({"min": "175", "max": "185", "unit": "°F"}), "175–185 °F")


class CaptureOnTheKiosk(TestCase):
    def setUp(self):
        no_planned_time(self)
        cache.clear()
        seed_demo(reset=True)
        self.admin = Person.objects.get(pin="9999")
        self.lead = Person.objects.filter(role="lead").first()
        self.bar = Machine.objects.get(name="Barbara")
        self.c = Client()
        self.c.post("/api/hmi/login", json.dumps({"pin": "1111"}), content_type="application/json")
        self.cmd = lambda n, p: self.c.post("/api/hmi/cmd", json.dumps({"name": n, "p": p, "line": "Barbara"}), content_type="application/json").json()   # noqa: E731
        assert self.cmd("coOpen", {})["ok"]
        assert self.cmd("coEnd", {"rolls": 1, "checks": [True] * 10, "qty": 100, "scrap": 0})["ok"]

    def ex(self, name, user, **p):
        return engine.execute(name, p, engine.Ctx(user=user))

    def test_recorded_in_a_changeover(self):
        r = self.ex("wiCreate", self.lead, title="Glue change", kind="changeover", parts="", machines=[str(self.bar.pk)])
        x = Instruction.objects.get(pk=r["data"]["id"])
        self.assertTrue(self.ex("wiSave", self.lead, id=x.pk, change_note="First", steps=[
            {"id": "glue", "text": "Check the glue temperature", "cap": {"kind": "number", "label": "Glue temperature", "unit": "°F", "min": "175", "max": "185"}},
            {"text": "Close the guard"}])["ok"])
        self.assertTrue(self.ex("wiApprove", self.admin, id=x.pk)["ok"])
        self.assertTrue(self.cmd("coPick", {"mo": "306785"})["ok"])
        co = ShiftRun.objects.get(machine=self.bar, active=True).co
        self.assertEqual((co["steps"][0]["wi"], co["steps"][0]["sid"]), (x.pk, "glue"))
        r = self.cmd("coStep", {"i": 0, "checked": True})
        self.assertIn("Record the glue temperature first", r["error"])
        self.assertTrue(self.cmd("coStep", {"i": 1, "checked": True})["ok"])   # a step with nothing to record ticks as before
        r = self.cmd("wiCapture", {"id": x.pk, "step": "glue", "value": "190"})
        self.assertTrue(r["ok"])
        self.assertTrue(r["bad"])
        self.assertIn("out of limits (175–185 °F)", r["msg"])
        c = Capture.objects.get()
        sh = ShiftRun.objects.get(machine=self.bar, active=True)
        self.assertEqual((c.value, c.number, c.lo, c.hi, c.ok, c.machine, c.shift_id, c.mo), ("190", 190.0, 175.0, 185.0, False, "Barbara", sh.pk, sh.mo.number if sh.mo else ""))
        self.assertTrue(self.cmd("coStep", {"i": 0, "checked": True})["ok"])
        page = self.c.get("/kiosk/m/changeover").content.decode()
        self.assertIn("Out of limits: 190 °F", page)
        self.assertIn('"step": "glue"', page)
        self.assertIn('name="cap_glue" form="wicap-none"', page)   # not part of the dialog's own form
        self.assertFalse(self.cmd("wiCapture", {"id": x.pk, "step": "nope", "value": "1"})["ok"])
