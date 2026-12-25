"""Maintenance › Error log: error codes grouped, replies with what was found and how it was fixed, and the latest
reply shown as the suggestion when the code comes back."""
import json
from datetime import timedelta

from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from hmi import engine
from hmi.models import ErrorFix, MachineError
from maintenance import errorlog
from plant.demo import seed_demo
from plant.models import Person


class ErrorLogTests(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        MachineError.objects.all().delete()
        now = self.now = timezone.now()
        self.e1 = MachineError.objects.create(line="Barbara", start=now - timedelta(days=3), end=now - timedelta(days=3) + timedelta(minutes=12), code="E-204", text="Glue pressure low")
        MachineError.objects.create(line="Salvatore", start=now - timedelta(days=1), end=now - timedelta(days=1) + timedelta(minutes=5), code="E-204", text="Glue pressure low")
        MachineError.objects.create(line="Salvatore", start=now - timedelta(minutes=3), code="E-204", text="Glue pressure low")   # showing now
        MachineError.objects.create(line="Barbara", start=now - timedelta(days=2), end=now - timedelta(days=2), code="", text="Door open")
        self.ctx = engine.Ctx(user=Person.objects.get(pin="9999"))

    def test_codes_grouped(self):
        rows = {(r["line"], r["code"]): r for r in errorlog.codes(self.now, 30)}
        self.assertEqual(set(rows), {("Barbara", "E-204"), ("Salvatore", "E-204"), ("Barbara", "Door open")})   # by line; no code: by its text
        r = rows["Salvatore", "E-204"]
        self.assertEqual((r["n"], r["lines"], r["now"], r["fixes"]), (2, ["Salvatore"], ["Salvatore"], 0))
        self.assertEqual(rows["Barbara", "E-204"]["n"], 1)
        self.assertEqual(errorlog.codes(self.now, 30)[0]["code"], "E-204")   # showing now: first
        self.assertEqual([r["code"] for r in errorlog.codes(self.now, 30, "Barbara", "door")], ["Door open"])

    def test_reply_and_suggestion(self):
        self.assertFalse(engine.execute("errorFix", {"code": "E-204"}, self.ctx)["ok"])   # nothing written
        r = engine.execute("errorFix", {"code": "E-204", "error": self.e1.pk, "found": "Hose kinked behind the guard",
                                        "fix": "Re-routed the hose, added a clip"}, self.ctx)
        self.assertTrue(r["ok"], r)
        x = ErrorFix.objects.get()
        self.assertEqual((x.line, x.error_id, x.by), ("Barbara", self.e1.pk, "Plant Admin"))
        self.assertEqual(errorlog.suggestion("E-204").fix, "Re-routed the hose, added a clip")
        d = errorlog.detail("E-204", self.now, 30)
        self.assertEqual((len(d["seen"]), len(d["fixes"])), (3, 1))
        self.assertTrue(engine.execute("errorFixDelete", {"id": x.pk}, self.ctx)["ok"])
        self.assertIsNone(errorlog.suggestion("E-204"))

    def test_page(self):
        ErrorFix.objects.create(code="E-204", line="Barbara", found="Hose kinked", fix="Re-routed the hose", by="Sam", t=self.now)
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        h = c.get("/maintenance/?tab=errors").content.decode()
        self.assertIn("Error log", h)
        self.assertIn("E-204", h)
        h = c.get("/maintenance/?tab=errors&code=E-204").content.decode()
        self.assertIn("Suggested fix", h)
        self.assertIn("Re-routed the hose", h)
        self.assertIn("Reply about this one", h)
        r = c.post("/maintenance/do/errorFix", {"code": "Door open", "line": "Barbara", "fix": "Interlock adjusted", "back": "/maintenance/?tab=errors&code=Door+open"})
        self.assertEqual(r.status_code, 302)
        self.assertIn("Reply+saved", r["Location"])
        self.assertTrue(ErrorFix.objects.filter(code="Door open", line="Barbara").exists())
