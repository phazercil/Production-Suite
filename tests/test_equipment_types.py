"""Maintenance › Assets › equipment types: a type made from one asset, copies that follow it, a change pushed to all of
them, and a field changed by hand kept as the asset's own."""
import json

from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from hmi import engine
from hmi.models import PMTask
from maintenance import types
from maintenance.cmms import calibration_rows
from maintenance.models import Asset, InventoryItem, Meter
from maintenance.views import schedule
from plant.demo import seed_demo
from plant.models import Person


class EquipmentTypeTests(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.ctx = engine.Ctx(user=Person.objects.get(pin="9999"))
        self.bander = Asset.objects.create(name="Bander", machine="Barbara", kind="machine", make="Mec-Vil", model="B2", tag="BAR-B")
        self.head = Asset.objects.create(name="Glue Head RH", machine="Barbara", kind="assembly", parent=self.bander)
        Meter.objects.create(name="Cycles", machine="Barbara", asset=self.bander, value=900)
        PMTask.objects.create(machine="Barbara", asset=self.head, title="Clean the nozzle", every=7, unit="days", created=timezone.now())

    def run_(self, cmd_name, **p):
        r = engine.execute(cmd_name, p, self.ctx)
        self.assertTrue(r["ok"], r)
        return r

    def test_make_copy_push(self):
        t = Asset.objects.get(pk=self.run_("typeFrom", id=self.bander.pk, name="Mec-Vil Bander")["data"]["id"])
        self.assertTrue(t.template)
        self.assertEqual((t.machine, t.name), (types.TYPES, "Mec-Vil Bander"))
        self.bander.refresh_from_db()
        self.assertEqual(self.bander.follows_id, t.pk)
        t_head = Asset.objects.get(parent=t)
        self.assertEqual(Asset.objects.get(pk=self.head.pk).follows_id, t_head.pk)
        self.assertFalse(PMTask.objects.get(asset=t_head).active)   # the type's own PM never comes due
        # a new line from the type
        s = Asset.objects.get(pk=self.run_("assetCopy", id=t.pk, to="m:Salvatore", meters=True, pm=True, spares=True)["data"]["id"])
        s_head = Asset.objects.get(parent=s)
        self.assertEqual((s.follows_id, s_head.follows_id, s.template), (t.pk, t_head.pk, False))
        self.assertTrue(PMTask.objects.get(asset=s_head).active)
        # Barbara's head gets its own notes by hand
        self.run_("assetSave", id=self.head.pk, name="Glue Head RH", kind="assembly", parent=self.bander.pk, notes="Older head, leaks")
        self.assertEqual(Asset.objects.get(pk=self.head.pk).own, ["notes"])
        # change the type: calibration, notes, a new PM task, a spare part and a new piece under it
        self.run_("assetSave", id=t_head.pk, name="Glue Head RH", kind="assembly", parent=t.pk, cal_every="90", cal_spec="40 psi ± 2", notes="Type notes")
        PMTask.objects.create(machine=types.TYPES, asset=t_head, title="Replace the seal", every=90, unit="days", created=timezone.now(), active=False)
        InventoryItem.objects.create(name="Glue seal").fit_assets.add(t_head)
        self.run_("assetSave", name="Heater", kind="component", parent=t_head.pk)
        self.assertTrue(Asset.objects.get(name="Heater", parent=t_head).template)
        r = self.run_("typePush", id=t.pk)
        self.assertIn("added", r["msg"])
        for h in (Asset.objects.get(pk=self.head.pk), Asset.objects.get(pk=s_head.pk)):
            self.assertEqual((h.cal_every, h.cal_spec), (90, "40 psi ± 2"))
            self.assertTrue(PMTask.objects.filter(asset=h, title="Replace the seal", active=True).exists())
            self.assertTrue(InventoryItem.objects.filter(name="Glue seal", fit_assets=h).exists())
            self.assertTrue(Asset.objects.filter(parent=h, name="Heater", follows__parent=t_head).exists())
        self.assertEqual(Asset.objects.get(pk=self.head.pk).notes, "Older head, leaks")   # kept as its own
        self.assertEqual(Asset.objects.get(pk=s_head.pk).notes, "Type notes")
        self.assertEqual(Asset.objects.get(pk=self.bander.pk).tag, "BAR-B")   # the physical piece's own: never pushed
        self.run_("typeFollow", id=self.head.pk)
        self.assertEqual(Asset.objects.get(pk=self.head.pk).notes, "Type notes")
        # the type stays off the lists
        self.assertFalse(any(r["a"].template for r in calibration_rows(timezone.localdate())))
        self.assertFalse(any(r["task"].asset_id and r["task"].asset.template for r in schedule(timezone.now()) if r.get("task")))

    def test_link_an_existing_one(self):
        t = Asset.objects.get(pk=self.run_("typeFrom", id=self.bander.pk, name="Mec-Vil Bander")["data"]["id"])
        other = Asset.objects.create(name="Bander", machine="JohnSR", kind="machine", make="Mec-Vil", model="B3")
        head = Asset.objects.create(name="glue head rh", machine="JohnSR", kind="assembly", parent=other)
        Asset.objects.create(name="Extra guard", machine="JohnSR", kind="component", parent=other)
        r = self.run_("typeLink", id=other.pk, type=t.pk)
        self.assertIn("Extra guard", r["msg"])
        other.refresh_from_db()
        self.assertEqual((other.follows_id, other.own), (t.pk, ["name", "model"]))   # differences kept, nothing changed
        self.assertEqual(Asset.objects.get(pk=head.pk).follows.parent_id, t.pk)
        self.run_("typeUnlink", id=other.pk)
        self.assertIsNone(Asset.objects.get(pk=head.pk).follows_id)

    def test_panel(self):
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        h = c.get(f"/maintenance/?tab=assets&a={self.bander.pk}").content.decode()
        self.assertIn("Make a type from this", h)
        r = c.post("/maintenance/do/typeFrom", {"id": self.bander.pk, "name": "Mec-Vil Bander", "back": f"/maintenance/?tab=assets&a={self.bander.pk}"})
        self.assertEqual(r.status_code, 302)
        h = c.get(f"/maintenance/?tab=assets&a={self.bander.pk}").content.decode()
        self.assertIn("FOLLOWS", h)
        t = Asset.objects.get(template=True, parent__isnull=True)
        h = c.get(f"/maintenance/?tab=assets&a={t.pk}").content.decode()
        self.assertIn("Push to everything that follows it", h)
