"""Quality › Filter catalog › a filter's Speed goal: its own speed for every line and on each line, saved in Parts &
specs under each number the filter goes by (its customer numbers and its own), so an MO on any of them uses it."""
import json

from django.core.cache import cache
from django.test import Client, TestCase

from hmi import engine
from plant.demo import seed_demo
from plant.models import FilterModel3D, PartSpec, Person
from plant.util import own_speed, part_spec
from quality import views as qviews

from .test_filter_viewer import doc


class CatalogSpeeds(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        d = doc("AQ7")
        d.setdefault("info", {})["cust"] = "MG7001, 2MG7002"
        self.x = FilterModel3D.objects.create(pid="AQ7", part="AQ7", data=d)
        PartSpec.objects.filter(key__in=["MG7001", "MG7002", "AQ7"]).delete()
        PartSpec.objects.create(key="MG7001", pleats=40)
        self.admin = engine.Ctx(user=Person.objects.get(pin="9999"))

    def save(self, p, ctx=None):
        return engine.execute("partSpeeds", {"id": "AQ7", **p}, ctx or self.admin)

    def test_saved_under_every_number(self):
        line = qviews.speed_lines() and list(qviews.speed_lines())[0]
        r = self.save({"speed": "30", "by": {line: "24", "Other": ""}})
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["speeds"], {"all": 30.0, "by": {line: 24.0}})
        for k in ("MG7001", "MG7002", "AQ7"):   # MG7002 and AQ7 added to Parts & specs from the library
            ps = PartSpec.objects.get(key=k)
            self.assertEqual((ps.speed, ps.extra.get("speedBy")), (30.0, {line: 24.0}))
        self.assertEqual(PartSpec.objects.get(key="MG7001").pleats, 40)   # what was on file stays
        self.assertEqual(own_speed(part_spec("2MG7002"), line), 24.0)   # what the goal and Reports read
        self.assertEqual(own_speed(part_spec("MG7001"), "Elsewhere"), 30.0)
        row = [x for x in qviews.catalog()["cat"] if x["id"] == "AQ7"][0]
        self.assertEqual(row["speeds"], {"all": 30.0, "by": {line: 24.0}})
        self.assertTrue(self.save({"speed": "", "by": {}})["ok"])   # blank: the machine's rated speed again
        self.assertEqual(own_speed(part_spec("MG7001"), line), 0)

    def test_refusals(self):
        self.assertIn("as a number above 0", self.save({"speed": "-3"})["error"])
        self.assertFalse(self.save({"speed": "30"}, engine.Ctx(user=Person.objects.get(pin="1111")))["ok"])   # an operator
        self.assertIn("no longer in the library", engine.execute("partSpeeds", {"id": "NOPE"}, self.admin)["error"])

    def test_on_the_page(self):
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        h = c.get("/quality/?tab=parts").content.decode()
        self.assertIn('id="fc-lines"', h)
