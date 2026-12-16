"""Assets in work instructions: a step names the machine's asset ({Asset · Glue Head LH}, with its number) or shows
its setting for the filter being run ({Asset · Glue pressure dial}, from Maintenance › Assets › Settings by filter)."""
import json

from django.core.cache import cache
from django.test import Client, TestCase

from hmi import engine
from instructions.formula import Filled, fill_text, on_machine, variables
from maintenance.models import Asset
from plant.demo import seed_demo
from plant.models import Person


class AssetsInSteps(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.admin = engine.Ctx(user=Person.objects.get(pin="9999"))
        self.head = Asset.objects.create(name="Glue Head LH", machine="Barbara", kind="assembly", tag="BAR-M07")
        self.dial = Asset.objects.create(name="Glue pressure dial", machine="Barbara", kind="instrument", parent=self.head)
        Asset.objects.create(name="Glue pressure dial", machine="Salvatore", kind="instrument")

    def text(self, t, machine="Barbara", part="AQ1042"):
        with on_machine(machine):
            return fill_text(t, None, now=Filled([], part))

    def test_named_with_its_number(self):
        self.assertEqual(self.text("Clean {Asset · Glue Head LH}."), "Clean Glue Head LH (BAR-M07).")
        self.assertEqual(self.text("Clean {Asset · Glue Head LH}.", "Salvatore"), "Clean (Glue Head LH: no asset of that name on Salvatore).")
        self.assertIn("Asset · Glue pressure dial", [v["name"] for v in variables()])   # offered in the step editor

    def test_setting_for_the_filter(self):
        r = engine.execute("assetSettings", {"asset": self.dial.pk, "unit": "bar", "default": "4", "rows": "AQ1042 = 4.5\n2MG3961: 5"}, self.admin)
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.text("Set {Asset · Glue pressure dial}."), "Set 4.5 bar.")
        self.assertEqual(self.text("Set {Asset · Glue pressure dial}.", part="MG3961"), "Set 5 bar.")   # stage prefix: the same filter
        self.assertEqual(self.text("Set {Asset · Glue pressure dial}.", part="AQ9999"), "Set 4 bar.")   # any other filter
        self.assertEqual(self.text("{Asset · Glue pressure dial:name}"), "Glue pressure dial")
        self.assertEqual(self.text("Set {Asset · Glue pressure dial}.", "Salvatore"), "Set Glue pressure dial.")   # its own: no settings
        self.assertIn("filter number, =", engine.execute("assetSettings", {"asset": self.dial.pk, "rows": "AQ1042 4.5"}, self.admin)["error"])
        self.assertFalse(engine.execute("assetSettings", {"asset": self.dial.pk, "rows": "AQ1 = 1"},
                                        engine.Ctx(user=Person.objects.get(pin="1111")))["ok"])   # an operator

    def test_on_the_asset_page(self):
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        r = c.post("/maintenance/do/assetSettings", {"asset": self.dial.pk, "unit": "bar", "rows": "AQ1042 = 4.5", "back": "/maintenance/?tab=assets"})
        self.assertEqual(r.status_code, 302)
        page = c.get(f"/maintenance/?tab=assets&a={self.dial.pk}").content.decode()
        self.assertIn("Settings by filter", page)
        self.assertIn("AQ1042 = 4.5", page)
