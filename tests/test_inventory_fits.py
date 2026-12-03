"""Maintenance › Inventory › Goes on: the machines and assemblies (Assets) a part fits."""
import json

from django.test import Client, TestCase

from maintenance.models import Asset, InventoryItem
from plant.demo import seed_demo


class GoesOn(TestCase):
    def setUp(self):
        seed_demo(reset=True)
        self.head = Asset.objects.create(name="Pleater head", machine="Barbara", kind="assembly")
        self.knife = Asset.objects.create(name="Knife holder", machine="Barbara", kind="component", parent=self.head)
        self.gauge = Asset.objects.create(name="Depth gauge", machine="Barbara", kind="instrument")
        self.p7 = Asset.objects.create(name="P7 Pleater", machine="Barbara", kind="machine")
        self.c = Client()
        self.c.get("/maintenance/")
        self.c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")

    def test_checklist_saved_shown_and_searched(self):
        r = self.c.post("/maintenance/do/itemSave", {"name": "Drive belt", "part_no": "BT-1", "unit": "each", "qty": "2", "fits": "1",
                                                     "fit_machine": ["Salvatore", "Not a machine"], "fit_asset": [str(self.knife.pk)],
                                                     "back": "/maintenance/?tab=inventory"})
        self.assertIn("msg=", r["Location"])
        it = InventoryItem.objects.get(name="Drive belt")
        self.assertEqual(it.fit_machines, ["Salvatore"])   # only machines on file
        self.assertEqual(it.fits(), ["Salvatore", "Barbara › Pleater head › Knife holder"])
        self.assertTrue(it.fits_machine("Barbara") and it.fits_machine("Salvatore") and not it.fits_machine("Tone"))
        h = self.c.get("/maintenance/?tab=inventory").content.decode()
        self.assertIn("Goes on", h)
        self.assertIn("Barbara › Pleater head › Knife holder", h)
        self.assertIn('name="fit_asset" value="%d"' % self.knife.pk, h)   # the checklist in Add an item
        self.assertIn('name="fit_asset" value="%d"' % self.p7.pk, h)      # equipment under a machine too
        self.assertNotIn('name="fit_asset" value="%d"' % self.gauge.pk, h)   # not gauges
        self.assertIn("✓ goes on it", h)
        self.assertIn("Drive belt", self.c.get("/maintenance/?tab=inventory&q=knife").content.decode())
        self.assertIn("No items match", self.c.get("/maintenance/?tab=inventory&q=tone").content.decode())
        self.c.post("/maintenance/do/itemSave", {"id": it.pk, "name": "Drive belt", "fits": "1", "fit_machine": ["Compressor"], "back": "/maintenance/?tab=inventory"})
        it.refresh_from_db()
        self.assertEqual(it.fit_machines, ["Compressor"])   # equipment Maintenance lists, not only production lines
        # edit: the ticks come back; unticking all clears it
        h = self.c.get(f"/maintenance/?tab=inventory&edit={it.pk}").content.decode()
        self.assertRegex(h, r'value="Compressor" checked')
        self.c.post("/maintenance/do/itemSave", {"id": it.pk, "name": "Drive belt", "fits": "1", "back": "/maintenance/?tab=inventory"})
        it.refresh_from_db()
        self.assertEqual(it.fits(), [])
        # a save without the checklist (another screen) leaves it alone
        it.fit_machines = ["Tone"]
        it.save()
        self.c.post("/maintenance/do/itemSave", {"id": it.pk, "name": "Drive belt", "back": "/maintenance/?tab=inventory"})
        it.refresh_from_db()
        self.assertEqual(it.fit_machines, ["Tone"])


class NewRequestHere(TestCase):
    """Maintenance › Pending requests › New request: the same request the kiosk sends."""
    def test_add(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        from hmi.models import Ticket
        seed_demo(reset=True)
        c = Client()
        c.get("/maintenance/")
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        h = c.get("/maintenance/?tab=requests").content.decode()
        self.assertIn("+ New request", h)
        self.assertIn('action="/maintenance/do/ticketAdd"', h)
        n = Ticket.objects.count()
        r = c.post("/maintenance/do/ticketAdd", {"machine": "Salvatore", "type": "Other", "priority": "High", "notes": "Knife chipped",
                                                 "photo": SimpleUploadedFile("x.txt", b"not a picture", content_type="image/png"),
                                                 "back": "/maintenance/?tab=requests"})
        self.assertIn("msg=", r["Location"])
        self.assertIn("couldn", r["Location"].replace("%27", "'"))   # the bad picture is said, the request kept
        t = Ticket.objects.order_by("-id").first()
        self.assertEqual((Ticket.objects.count(), t.machine, t.priority, t.notes, t.by), (n + 1, "Salvatore", "High", "Knife chipped", "Plant Admin"))
        r = c.post("/maintenance/do/ticketAdd", {"machine": "", "back": "/maintenance/?tab=requests"})
        self.assertIn("err=", r["Location"])
