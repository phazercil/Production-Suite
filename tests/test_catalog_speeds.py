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
        from scheduler import engine as se
        se._OWN["t"] = 0   # the board's speed goals, read again (it keeps them 30 seconds)

    def save(self, p, ctx=None):
        return engine.execute("partSpeeds", {"id": "AQ7", **p}, ctx or self.admin)

    def test_saved_under_every_number(self):
        line = qviews.speed_lines() and list(qviews.speed_lines())[0]
        r = self.save({"speed": "30", "by": {line: "24", "Other": ""}})
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["speeds"], {"all": 30.0, "by": {line: 24.0}, "plan": {}})
        for k in ("MG7001", "MG7002", "AQ7"):   # MG7002 and AQ7 added to Parts & specs from the library
            ps = PartSpec.objects.get(key=k)
            self.assertEqual((ps.speed, ps.extra.get("speedBy")), (30.0, {line: 24.0}))
        self.assertEqual(PartSpec.objects.get(key="MG7001").pleats, 40)   # what was on file stays
        self.assertEqual(own_speed(part_spec("2MG7002"), line), 24.0)   # what the goal and Reports read
        self.assertEqual(own_speed(part_spec("MG7001"), "Elsewhere"), 30.0)
        row = [x for x in qviews.catalog()["cat"] if x["id"] == "AQ7"][0]
        self.assertEqual(row["speeds"], {"all": 30.0, "by": {line: 24.0}, "plan": {}})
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


class SchedulerFromCatalog(CatalogSpeeds):
    """With filters in the 3D library, the scheduler's parts come from it (one row per customer number), with the
    pieces, Stage 2 and 3 rates and mask quantity entered on the filter; Stage 1 runs at the machine's rated speed
    unless the filter has its own speed goal. With no filters, the cost sheet as before."""
    def test_parts_from_the_catalog(self):
        from plant.util import Catalog
        r = self.save({"plan": {"pieces": "2", "s2": "450", "mask": "", "s3": "300"}})
        self.assertEqual(r["speeds"]["plan"], {"pieces": 2.0, "s2": 450.0, "s3": 300.0})
        cat = Catalog()
        self.assertTrue(cat.library)
        rows = [i for i in cat.items if i["aq"] == "AQ7"]
        self.assertEqual(sorted(i["cust"] for i in rows), ["2MG7002", "MG7001"])
        it = cat.matches("MG7002")[0]   # a stage prefix matches its finished part, as with the cost sheet
        self.assertEqual((it["aq"], it["pieces"], it["s2"], it["s3"], it["mask"], it["ppm"]), ("AQ7", 2.0, 450.0, 300.0, None, None))
        self.assertEqual(it["pleats"], FilterModel3D.objects.get(pid="AQ7").data["config"]["P"]["pc"])
        self.assertIn("(pieces)", self.save({"plan": {"pieces": "x"}})["error"])

    def test_stage1_rate(self):
        from plant.util import Catalog
        from scheduler.engine import rate_for
        it = Catalog().matches("MG7001")[0]
        m = {"stage": "s1", "mode": "old", "ppm": 180, "name": "Barbara", "unit": "ppm"}
        self.assertEqual(rate_for(m, it, {"part": "MG7001"})[0], 180 * 60 / 40)   # the machine's rated speed (40 pleats on file)
        self.save({"by": {"Barbara": "240"}})
        from scheduler import engine as se
        se._OWN["t"] = 0
        rate, basis = rate_for(m, it, {"part": "MG7001"})
        self.assertEqual(rate, 240 * 60 / 40)   # its own speed goal on that line
        self.assertIn("own speed", basis)
        eb = {"stage": "eb", "mode": "sheet", "rate": 100}
        self.assertEqual(rate_for(eb, it, {})[1], "No rate for this part · line default 100/hr")

    def test_same_pleats_as_the_kiosk(self):
        """The scheduler plans with the pleat count the kiosk's goal and Reports use (Parts & specs)."""
        from plant.util import Catalog, part_spec
        from scheduler.engine import rate_for
        it = Catalog().matches("MG7001")[0]
        m = {"stage": "s1", "mode": "fixed", "ppm": 180, "name": "Barbara", "unit": "ppm"}
        self.assertEqual(part_spec("MG7001")["pleats"], 40)   # on file in Parts & specs (the library says otherwise)
        self.assertNotEqual(it["pleats"], 40)
        self.assertEqual(rate_for(m, it, {"part": "MG7001"})[0], 180 * 60 / 40)
        self.assertEqual(rate_for(m, it, {"part": "AQ7"})[0], 180 * 60 / it["pleats"])   # not in Parts & specs: the catalog's

    def test_no_library_uses_the_cost_sheet(self):
        from plant.util import Catalog
        FilterModel3D.objects.all().delete()
        cat = Catalog()
        self.assertFalse(cat.library)
        self.assertTrue(cat.items and cat.items[0]["uid"].count("|") == 2 and not cat.items[0]["uid"].startswith("3d|"))

    def test_parts_page(self):
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        j = c.get("/api/scheduler/catalog?q=AQ7").json()
        self.assertTrue(j["source"]["library"])
        self.assertEqual({i["cust"] for i in j["items"]}, {"MG7001", "2MG7002"})
        line = j["lines"][0]
        self.save({"by": {line: "1000"}})
        from scheduler import engine as se
        se._OWN["t"] = 0
        j2 = c.get("/api/scheduler/catalog?q=AQ7").json()
        self.assertGreater(j2["items"][0]["rates"][0], j["items"][0]["rates"][0])   # its own speed goal on that line
