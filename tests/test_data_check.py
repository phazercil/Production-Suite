"""Admin › Data check: where the filter and machine data disagree with itself (plant/datacheck.py)."""
import json

from django.core.cache import cache
from django.test import Client, TestCase

from plant import datacheck
from plant import specs
from plant.demo import seed_demo
from plant.models import MO, FilterModel3D

from .test_filter_viewer import doc


class DataCheck(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        a = doc("AQ7")
        a["info"]["cust"] = "MG7001, 2MG7002"
        b = doc("AQ9")
        b["info"]["cust"] = "MG7001"   # the same customer number on a second filter
        FilterModel3D.objects.create(pid="AQ7", part="AQ7", data=a)
        FilterModel3D.objects.create(pid="AQ9", part="AQ9", data=b)
        specs.put("MG7001", speed=30, speedBy={"Gone": 20}, conflicts=[{"key": "MG7002", "what": "speed", "value": 25}])
        specs.put("ZZ9", pleats=28)   # a part on file with no 3D design
        MO.objects.create(number="777001", part="XX1", qty=10, status="OPEN")

    def found(self):
        return {s["key"]: [r["what"] for r in s["rows"]] for s in datacheck.build()["sections"]}

    def test_each_check(self):
        f = self.found()
        self.assertIn("ZZ9", f["nodesign"])
        self.assertNotIn("AQ7", f["nodesign"])
        self.assertEqual(f["conflicts"], ["AQ7 · MG7002"])   # a value the move from Parts & specs couldn't place
        self.assertEqual(f["alias"], ["MG7001"])
        self.assertEqual(f["machines"], ["AQ7"])
        self.assertIn("MO 777001 · XX1", f["mos"])

    def test_the_admin_tab(self):
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        r = c.get("/kiosk/v/admin?tab=datacheck", HTTP_HX_REQUEST="true").content.decode()
        self.assertIn("Part numbers on more than one filter", r)
        self.assertIn("on AQ7, AQ9", r)
