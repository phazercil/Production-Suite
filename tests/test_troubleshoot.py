"""The troubleshooting guide (instructions/troubleshoot.py): built in Quality, walked on the kiosk down to a fix and its
work instruction, and sent on to Maintenance or Quality when the fix doesn't work."""
import json

from django.core.cache import cache
from django.test import Client, TestCase

from hmi import engine
from hmi.models import QualityIssue, Ticket
from instructions.models import Instruction, TsNode, TsRun
from plant.demo import seed_demo
from plant.models import Machine, Person

from .test_suite import no_planned_time


class Troubleshoot(TestCase):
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
        r = self.ex("wiCreate", title="Clean the glue nozzle", kind="maintenance", parts="", machines=[])
        self.x = Instruction.objects.get(pk=r["data"]["id"])
        self.ex("wiSave", id=self.x.pk, change_note="First", steps=[{"text": "Lock out"}])
        self.ex("wiApprove", self.admin, id=self.x.pk)
        self.glue = self.node(title="Glue problems", area="product")
        self.strings = self.node(title="Glue strings between pleats", parent=self.glue.pk, fix="Clean the nozzle.", instruction=self.x.pk)
        self.other_line = self.node(title="Only on Salvatore", parent=self.glue.pk, machines=[str(Machine.objects.get(name="Salvatore").pk)])
        self.jam = self.node(title="Media jams", area="machine", fix="Clear it.")

    def ex(self, command, user=None, **p):
        return engine.execute(command, p, engine.Ctx(user=user or self.lead))

    def node(self, **p):
        r = self.ex("tsSave", **p)
        self.assertTrue(r["ok"], r)
        return TsNode.objects.get(pk=r["data"]["node"])

    def test_who_it_goes_to(self):
        from instructions.troubleshoot import send_of
        self.assertEqual(send_of(self.strings), "qc")   # a product problem: Quality
        self.assertEqual(send_of(self.jam), "maint")
        self.strings.send = "maint"
        self.assertEqual(send_of(self.strings), "maint")   # the step's own wins

    def test_walk_the_guide_on_the_kiosk(self):
        page = self.c.get("/kiosk/m/trouble?area=product").content.decode()
        self.assertIn("Glue problems", page)
        self.assertNotIn("Media jams", page)
        page = self.c.get(f"/kiosk/m/trouble?node={self.glue.pk}").content.decode()
        self.assertIn("Glue strings between pleats", page)
        self.assertNotIn("Only on Salvatore", page)   # not on this machine
        page = self.c.get(f"/kiosk/m/trouble?node={self.strings.pk}").content.decode()
        self.assertIn("Clean the nozzle.", page)
        self.assertIn(f"/kiosk/m/wi?id={self.x.pk}&amp;ts={self.strings.pk}", page)
        self.assertIn("It's fixed", page)
        self.assertIn("Back to troubleshooting", self.c.get(f"/kiosk/m/wi?id={self.x.pk}&ts={self.strings.pk}").content.decode())
        self.assertTrue(self.cmd("tsFixed", {"node": self.strings.pk})["ok"])
        r = TsRun.objects.get()
        self.assertEqual((r.outcome, r.path, r.line), ("fixed", ["Glue problems", "Glue strings between pleats"], "Barbara"))

    def test_not_fixed_goes_on(self):
        r = self.cmd("tsSend", {"node": self.strings.pk, "notes": "Still stringing"})
        self.assertTrue(r["ok"], r)
        q = QualityIssue.objects.get()
        self.assertIn("Glue problems › Glue strings between pleats", q.notes)
        self.assertIn("Still stringing", q.notes)
        r = self.cmd("tsSend", {"node": self.jam.pk})
        self.assertTrue(r["ok"], r)
        t = Ticket.objects.order_by("-id").first()
        self.assertIn("Media jams", t.notes)
        self.assertEqual(list(TsRun.objects.order_by("id").values_list("outcome", "issue", "ticket")), [("qc", q.pk, None), ("maint", None, t.pk)])
        self.assertIn("Say what's wrong", self.cmd("tsSend", {"node": self.glue.pk})["error"])   # None of these: needs notes
        self.assertTrue(self.cmd("tsSend", {"area": "machine", "notes": "Smoke from the oven"})["ok"])
        self.assertEqual(TsRun.objects.order_by("-id").first().path, ["Machine problem not in the guide"])

    def test_editing(self):
        self.assertFalse(self.ex("tsRemove", id=self.glue.pk)["ok"])   # steps under it
        self.cmd("tsFixed", {"node": self.jam.pk})
        self.assertIn("switched off", self.ex("tsRemove", id=self.jam.pk)["msg"])   # used: kept
        self.assertTrue(TsNode.objects.filter(pk=self.jam.pk, active=False).exists())
        self.assertTrue(self.ex("tsRemove", id=self.other_line.pk)["ok"])
        self.assertFalse(TsNode.objects.filter(pk=self.other_line.pk).exists())
        self.assertFalse(engine.execute("tsSave", {"title": "x"}, engine.Ctx(user=Person.objects.get(pin="1111")))["ok"])   # operators can't edit
        c = Client()
        c.get("/quality/")
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        page = c.get("/instructions/troubleshoot/").content.decode()
        self.assertIn("Glue strings between pleats", page)
        self.assertIn(self.x.doc_no, page)
        r = c.post("/instructions/do/tsSave", {"title": "Bands crooked", "area": "product", "back": "#ts-top"})
        self.assertTrue(r["Location"].startswith("/instructions/troubleshoot/?msg="))
        self.assertTrue(r["Location"].endswith("#ts-top"))
        self.assertTrue(TsNode.objects.filter(title="Bands crooked").exists())
