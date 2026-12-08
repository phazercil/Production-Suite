"""In-house numbers (assets BAR-M01, spare parts SP-00042), asset Information, and each asset's own issue list (on the
kiosk's Call maintenance and pushed by equipment types)."""
import json

from django.core.cache import cache
from django.test import Client, TestCase

from hmi import engine
from maintenance import numbers
from maintenance.cmms import issues_for
from maintenance.models import Asset, InventoryItem
from plant.demo import seed_demo
from plant.models import Person


class NumberTests(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.ctx = engine.Ctx(user=Person.objects.get(pin="9999"))

    def save(self, **p):
        r = engine.execute("assetSave", p, self.ctx)
        self.assertTrue(r["ok"], r)
        return Asset.objects.get(pk=r["data"]["id"])

    def test_assets_numbered(self):
        codes = numbers.line_codes()
        self.assertEqual((codes["Barbara"], codes["Salvatore"]), ("BAR", "SAL"))
        self.assertEqual(len(set(codes.values())), len(codes))   # unique per line
        m = self.save(name="Bander", kind="machine", machine="Barbara")
        a = self.save(name="Glue head", kind="assembly", parent=m.pk)
        a2 = self.save(name="Glue pot", kind="assembly", parent=m.pk)
        g = self.save(name="Air gauge", kind="instrument", parent=m.pk)
        kept = self.save(name="Old pleater", kind="machine", machine="Barbara", tag="EQ-0007")
        self.assertEqual([x.tag for x in (m, a, a2, g, kept)], ["BAR-M01", "BAR-A01", "BAR-A02", "BAR-G01", "EQ-0007"])
        Asset.objects.create(name="No tag", machine="Salvatore", kind="component")
        r = engine.execute("assetNumbers", {}, self.ctx)
        self.assertIn("1 asset given a number", r["msg"])
        self.assertEqual(Asset.objects.get(name="No tag").tag, "SAL-C01")

    def test_parts_numbered(self):
        before = InventoryItem.objects.count()
        r = engine.execute("itemSave", {"name": "Drive belt", "unit": "each"}, self.ctx)
        self.assertTrue(r["ok"], r)
        self.assertRegex(InventoryItem.objects.get(name="Drive belt").code, r"^SP-\d{5}$")
        self.assertEqual(InventoryItem.objects.exclude(code="").count(), InventoryItem.objects.filter(code__startswith="SP-").count())
        self.assertGreater(InventoryItem.objects.count(), before)

    def test_information_and_issues(self):
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        m = self.save(name="Bander", kind="machine", machine="Barbara")
        r = c.post(f"/maintenance/asset-form", {"id": m.pk, "name": "Bander", "kind": "machine", "machine": "Barbara", "status": "in", "tag": m.tag,
                                                "spec_1": "80", "spec_7": "480 V 3-phase", "xlabel": ["Belt size", ""], "xvalue": ["B52", ""],
                                                "issues": "Air / pneumatics\nBand not sealing\nAir / pneumatics"}, HTTP_HX_REQUEST="true")
        self.assertEqual(r.status_code, 204, r.content[:300])
        m.refresh_from_db()
        self.assertEqual(m.specs, {"Air pressure (psi)": "80", "Power supply": "480 V 3-phase", "Belt size": "B52"})
        self.assertEqual(m.issues, ["Air / pneumatics", "Band not sealing"])
        head = Asset.objects.create(name="Head", machine="Barbara", kind="assembly", parent=m)
        self.assertEqual(issues_for(head, ["Pleater jam"]), ["Air / pneumatics", "Band not sealing", "Other"])   # from the one it's under
        self.assertEqual(issues_for(None, ["Pleater jam"]), ["Pleater jam"])
        h = c.get(f"/maintenance/?tab=assets&a={m.pk}").content.decode()
        self.assertIn("480 V 3-phase", h)
        self.assertIn("Band not sealing", h)
        # the kiosk: picking the bander gives its issues
        k = Client(HTTP_HX_REQUEST="true")
        k.post("/kiosk/do/station", {"line": "Barbara"})
        k.post("/kiosk/do/login", {"pin": "1111"})
        h = k.get(f"/kiosk/r/ticketIssues?machine=Barbara|{m.pk}").content.decode()
        self.assertIn("Band not sealing", h)
        self.assertNotIn("Pleater jam", h)
        h = k.get("/kiosk/r/ticketIssues?machine=Barbara").content.decode()
        self.assertIn("Pleater jam", h)
        h = k.get("/kiosk/m/ticket").content.decode()
        self.assertIn(f"Barbara › Bander ({m.tag})", h)
        self.assertIn('hx-get="/kiosk/r/ticketIssues"', h)

    def test_types_push_information_and_issues(self):
        m = self.save(name="Bander", kind="machine", machine="Barbara")
        t = Asset.objects.get(pk=engine.execute("typeFrom", {"id": m.pk, "name": "Mec-Vil Bander"}, self.ctx)["data"]["id"])
        t.specs, t.issues = {"Air pressure (psi)": "80"}, ["Air / pneumatics"]
        t.save()
        engine.execute("typePush", {"id": t.pk}, self.ctx)
        m.refresh_from_db()
        self.assertEqual((m.specs, m.issues), ({"Air pressure (psi)": "80"}, ["Air / pneumatics"]))
        self.assertEqual(t.tag, "")   # a type's pieces get no number
