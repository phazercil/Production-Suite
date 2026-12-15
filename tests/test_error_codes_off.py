"""Maintenance › Error log › Every code: each machine's codes as they come in (how often, first and last seen), and a
code switched off: still recorded, but never attached to downtime or shown, until it's switched back on."""
import json
from datetime import timedelta
from types import SimpleNamespace

from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from hmi import engine, machineerrors
from hmi.models import MachineError
from maintenance import errorlog
from plant.demo import seed_demo
from plant.models import Machine, Person


class CodesOff(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.bar = Machine.objects.get(name="Barbara")
        self.t = timezone.now() - timedelta(hours=1)
        for i in range(3):
            MachineError.objects.create(machine=self.bar, line="Barbara", start=self.t + timedelta(minutes=i), end=self.t + timedelta(minutes=i),
                                        code="1005", text="REPAIR OPEN", source="log")
        MachineError.objects.create(machine=self.bar, line="Barbara", start=self.t, end=self.t, code="2001", text="AIR LOW", source="log")
        self.admin = engine.Ctx(user=Person.objects.get(pin="9999"))
        self.down = SimpleNamespace(id=1, pk=1, line="Barbara", start_time=self.t - timedelta(minutes=1), end_time=self.t + timedelta(minutes=10))

    def codes_on_downtime(self):
        return sorted({e["code"] if isinstance(e, dict) else e.code for e in machineerrors.for_downtime([self.down]).get(1, [])})

    def test_master_list_and_switching_off(self):
        rows = {r["code"]: r for r in errorlog.master()["Barbara"]}
        self.assertEqual((rows["1005"]["n"], rows["1005"]["text"], rows["2001"]["n"]), (3, "REPAIR OPEN", 1))
        self.assertTrue({"1005", "2001"} <= set(self.codes_on_downtime()))
        r = engine.execute("errorCodeOnOff", {"line": "Barbara", "code": "1005", "off": "1"}, self.admin)
        self.assertTrue(r["ok"], r)
        self.assertNotIn("1005", self.codes_on_downtime())
        self.assertIn("2001", self.codes_on_downtime())
        self.assertTrue({r["code"]: r for r in errorlog.master()["Barbara"]}["1005"]["off"])
        self.assertEqual(MachineError.objects.filter(code="1005").count(), 3)          # still recorded
        self.assertNotIn("1005", [c["code"] for c in errorlog.codes(timezone.now(), 30)])
        self.assertTrue(engine.execute("errorCodeOnOff", {"line": "Barbara", "code": "1005", "off": "0"}, self.admin)["ok"])
        self.assertIn("1005", self.codes_on_downtime())
        op = engine.Ctx(user=Person.objects.get(pin="1111"))
        self.assertFalse(engine.execute("errorCodeOnOff", {"line": "Barbara", "code": "1005", "off": "1"}, op)["ok"])

    def test_page(self):
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        r = c.get("/maintenance/?tab=errors&view=master").content.decode()
        self.assertIn("Every code, by machine", r)
        self.assertIn("REPAIR OPEN", r)
        self.assertIn('action="/maintenance/do/errorCodeOnOff"', r)
