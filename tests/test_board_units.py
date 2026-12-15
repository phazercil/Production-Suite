"""The data kiosk board: "Production lines", each line's own speed unit, and a slow line's chart scaled so its speed
sits about three-quarters of the way up."""
from django.core.cache import cache
from django.test import Client, TestCase

from plant.demo import seed_demo
from plant.models import Machine
from suite.svg import _nice_top


class BoardUnits(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)

    def test_heading_and_units(self):
        Machine.objects.filter(name="Salvatore").update(speed_unit="mms", ppm=30)
        r = Client().get("/data/").content.decode()
        self.assertIn("Production lines", r)
        self.assertNotIn("Pleating lines", r)
        self.assertIn("linear mm per second · rated 30", r)
        self.assertIn("pleats per minute · rated", r)

    def test_chart_top(self):
        self.assertEqual(_nice_top(32), 44)        # 32 of 44: about three-quarters up
        self.assertEqual(_nice_top(300), 400)      # pleaters as before
        self.assertEqual(_nice_top(180), 200)
        self.assertEqual(_nice_top(0), 100)
