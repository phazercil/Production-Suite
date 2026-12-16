"""Pulling for the next order (hmi/pull.py): a set time before the running MO's predicted finish the kiosk lists the next
MO's materials (Filter catalog) and tooling, until the operator taps Pulled. Each kind has its own lead time; 0 is off."""
import json
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from hmi import engine, pull
from plant.demo import seed_demo
from plant.models import MO, FilterModel3D, Person, PlantSettings
from plant.util import ms

from .test_filter_viewer import doc


class PullReminder(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        d = doc("AQ7")
        d["info"].update(cust="MG7001", media="M-100", sband="SB-20", eband="", foam="F-3", glue="Hot melt")
        FilterModel3D.objects.create(pid="AQ7", part="AQ7", data=d)
        self.next = MO.objects.create(number="888001", part="MG7001", qty=100, status="OPEN")
        self.t = timezone.now()
        self.rules(pullMaterials=30, pullTooling=0)

    def rules(self, **kw):
        st = PlantSettings.load()
        cfg = st.config
        cfg["rules"] = {**cfg["rules"], **kw}
        st.config = cfg
        st.save()

    def screen(self, mins_left, co=True):
        return SimpleNamespace(shift=object(), station="Barbara", t=self.t, eta=lambda: ms(self.t) + mins_left * 60000,
                               up_next=lambda: [{"m": self.next, "co": co}])

    def test_materials_from_the_catalog(self):
        self.assertEqual(pull.materials("MG7001"), [("Media", "M-100"), ("Side band", "SB-20"), ("Foam", "F-3"), ("Glue", "Hot melt")])
        self.assertEqual(pull.materials("NOPE"), [])

    def test_due_at_its_lead_time_until_pulled(self):
        self.assertIsNone(pull.due(self.screen(45)))   # not yet: 45 min left, 30 min lead
        d = pull.due(self.screen(25))
        self.assertEqual((d["m"], d["kinds"], d["mins"]), (self.next, ["materials"], 25))
        self.assertEqual(d["materials"][0], ("Media", "M-100"))
        self.assertIsNone(pull.due(self.screen(25, co=False)))   # the same filter next: nothing to pull
        op = engine.Ctx(user=Person.objects.get(pin="1111"), line="Barbara")
        r = engine.execute("pullDone", {"mo": self.next.pk, "kinds": "materials"}, op)
        self.assertTrue(r["ok"], r)
        self.assertIsNone(pull.due(self.screen(10)))   # pulled: no more reminder
        self.assertIn("materials", pull.pulled(self.next.pk))

    def test_tooling_has_its_own_time(self):
        self.rules(pullMaterials=0, pullTooling=60)
        with mock.patch("hmi.runinfo.tooling", return_value={"src": "db", "groups": [{"label": "Screws", "items": [{"name": "S-12"}]}]}):
            d = pull.due(self.screen(50))
        self.assertEqual((d["kinds"], d["tooling"][0]["items"][0]["name"]), (["tooling"], "S-12"))
        self.rules(pullMaterials=0, pullTooling=0)
        self.assertIsNone(pull.due(self.screen(1)))   # both off

    def test_on_the_kiosk(self):
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "1111"}), content_type="application/json")
        with mock.patch("hmi.pull.due", return_value={"m": self.next, "kinds": ["materials"], "mins": 20, "materials": [("Media", "M-100")],
                                                      "tooling": [], "toolSrc": "", "toolinfo": {}}):
            h = c.get("/kiosk/m/pull?line=Barbara").content.decode()
        self.assertIn("M-100", h)
        self.assertIn('"kinds": "materials"', h)
        self.assertIn("Pulled", h)

    def test_scheduler_preview_lists_them(self):
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        from plant.models import Machine
        m = Machine.objects.get(name="Barbara")
        j = c.post("/api/scheduler/preview", json.dumps({"moId": self.next.pk, "op": "s1", "machineId": m.pk, "reqStart": ms(self.t + timedelta(hours=1))}),
                   content_type="application/json").json()
        self.assertEqual(j["pull"]["materials"][0], ["Media", "M-100"])
