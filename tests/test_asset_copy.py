"""Maintenance › Assets › Copy to…: an asset and everything under it copied to another line, with its meters, PM tasks
and spare parts, but not what belongs to the one physical piece (tag, serial, install date, calibrations, history)."""
import datetime
import json

from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from hmi import engine
from hmi.models import PMTask
from maintenance.models import Asset, InventoryItem, Meter, PMPart
from plant.demo import seed_demo
from plant.models import Person


class AssetCopyTests(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.lead = Person.objects.get(pin="9999")
        self.top = Asset.objects.create(name="P7 Pleater", machine="Barbara", kind="machine", tag="BAR-P7", serial="SN1",
                                        make="Mec-Vil", model="P7", installed=datetime.date(2020, 1, 1), cal_every=90)
        self.chain = Asset.objects.create(name="Chain drive", machine="Barbara", kind="assembly", parent=self.top)
        self.bearing = Asset.objects.create(name="Bearing", machine="Barbara", kind="component", parent=self.chain, tag="BRG-1")
        Asset.objects.create(name="Old guard", machine="Barbara", kind="component", parent=self.top, retired=datetime.date(2024, 1, 1))
        self.meter = Meter.objects.create(name="Cycles", machine="Barbara", asset=self.top, value=12345)
        now = timezone.now()
        self.task = PMTask.objects.create(machine="Barbara", asset=self.chain, title="Grease the chain", every=500, unit="meter",
                                          meter=self.meter, meter_at=12000, created=now, last_done=now, operator_at="end", shifts=["1st shift"])
        self.item = InventoryItem.objects.create(name="6204 bearing")
        PMPart.objects.create(task=self.task, item=self.item, qty=2)
        self.item.fit_assets.add(self.bearing)

    def copy(self, **p):
        return engine.execute("assetCopy", {"id": self.top.pk, "meters": True, "pm": True, "spares": True, **p}, engine.Ctx(user=self.lead))

    def test_copies_the_tree_and_what_goes_with_it(self):
        r = self.copy(to="m:Salvatore")
        self.assertTrue(r["ok"], r)
        top = Asset.objects.get(pk=r["data"]["id"])
        self.assertEqual((top.machine, top.name, top.make, top.model, top.cal_every, top.parent_id), ("Salvatore", "P7 Pleater", "Mec-Vil", "P7", 90, None))
        self.assertEqual((top.tag, top.serial, top.installed), ("SAL-M01", "", None))   # its own number; not the original's tag or serial
        new = {a.name: a for a in Asset.objects.filter(machine="Salvatore")}
        self.assertEqual(set(new), {"P7 Pleater", "Chain drive", "Bearing"})   # not the retired guard
        self.assertEqual((new["Chain drive"].parent_id, new["Bearing"].parent_id, new["Bearing"].tag), (top.pk, new["Chain drive"].pk, "SAL-C01"))
        m = Meter.objects.get(asset=top)
        self.assertEqual((m.machine, m.value, m.name), ("Salvatore", 0, "Cycles"))
        t = PMTask.objects.get(asset=new["Chain drive"])
        self.assertEqual((t.machine, t.meter_id, t.meter_at, t.last_done, t.operator_at, t.shifts), ("Salvatore", m.pk, 0, None, "end", ["1st shift"]))
        self.assertEqual(list(t.parts.values_list("item_id", "qty")), [(self.item.pk, 2)])
        self.assertIn(new["Bearing"], self.item.fit_assets.all())
        self.assertIn("2 assets under it", r["msg"])
        self.assertEqual(Asset.objects.filter(machine="Barbara").count(), 4)   # the original is untouched

    def test_only_what_is_ticked(self):
        r = self.copy(to="m:Salvatore", meters=False, pm=False, spares=False)
        self.assertTrue(r["ok"], r)
        self.assertFalse(Meter.objects.filter(asset__machine="Salvatore").exists())
        self.assertFalse(PMTask.objects.filter(asset__machine="Salvatore").exists())
        self.assertEqual(self.item.fit_assets.count(), 1)

    def test_under_an_asset_and_not_under_itself(self):
        frame = Asset.objects.create(name="Frame", machine="William", kind="assembly")
        r = self.copy(to=f"a:{frame.pk}")
        self.assertTrue(r["ok"], r)
        self.assertEqual(Asset.objects.get(pk=r["data"]["id"]).parent_id, frame.pk)
        self.assertEqual(Asset.objects.get(pk=r["data"]["id"]).machine, "William")
        self.assertFalse(self.copy(to=f"a:{self.chain.pk}")["ok"])
        self.assertFalse(self.copy(to="m:Nowhere")["ok"])

    def test_side_panel(self):
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        h = c.get(f"/maintenance/asset-copy?id={self.top.pk}")
        body = h.content.decode()
        self.assertIn("Copy P7 Pleater", body)
        self.assertIn("Meters (1)", body)
        self.assertIn("PM tasks (1)", body)
        r = c.post("/maintenance/asset-copy", {"id": self.top.pk, "to": "m:Salvatore", "meters": "1", "pm": "1"}, HTTP_HX_REQUEST="true")
        self.assertEqual(r.status_code, 204)
        self.assertTrue(Asset.objects.filter(machine="Salvatore", name="P7 Pleater").exists())
