"""Admin › Network › Plant network: every allowed range is listed and editable, on the panel after an edit and on the
page itself (saving reloads the page: the ranges must still be there)."""
import json

from django.core.cache import cache
from django.test import Client, TestCase

from plant import netsafety
from plant.demo import seed_demo
from plant.models import PlantSettings


class NetworkPanelTests(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        PlantSettings.objects.filter(pk=1).update(network={"allowed": ["192.168.100.0/24", "192.168.98.0/24"]})
        netsafety.invalidate()
        self.addCleanup(netsafety.invalidate)
        self.c = Client(HTTP_HX_REQUEST="true", REMOTE_ADDR="192.168.100.5")
        self.c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")

    def test_page_lists_every_range_editable(self):
        r = self.c.get("/kiosk/v/admin?tab=network").content.decode()
        for net in ("192.168.100.0/24", "192.168.98.0/24"):
            self.assertIn(f'name="range" value="{net}"', r)

    def test_after_adding_one(self):
        r = self.c.post("/kiosk/do/netEdit", {"op": "add", "add": "192.168.101.0/24",
                                               "range": ["192.168.100.0/24", "192.168.98.0/24"]}).content.decode()
        for net in ("192.168.100.0/24", "192.168.98.0/24", "192.168.101.0/24"):
            self.assertIn(f'name="range" value="{net}"', r)
        self.assertIn("NOT SAVED", r)
