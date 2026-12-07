"""Fixes from the design review (docs/design-review.md): Reports' as-of time and planned time worked out once per day
span (same figures), the Filter Catalog's CSV button and its empty-library wording."""
import json

from django.test import Client, TestCase
from django.utils import timezone

from plant.demo import seed_demo
from reports import engine


class Fixes(TestCase):
    def setUp(self):
        seed_demo(reset=True)
        self.c = Client()
        self.c.get("/quality/")
        self.c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")

    def test_report_as_of_and_planned_time(self):
        t = timezone.localtime()
        r = self.c.get("/api/report", {"scope": "plant", "period": f"month:{t:%Y-%m}"}).json()
        self.assertTrue(r["asOf"].endswith(("am", "pm")))
        a, b = t.replace(hour=0, minute=0, second=0, microsecond=0), t.replace(hour=0, minute=0, second=0, microsecond=0) + timezone.timedelta(days=1)
        engine._windows_cache.clear()
        whole = engine.planned_minutes("Barbara", a, b)
        halves = engine.planned_minutes("Barbara", a, a + timezone.timedelta(hours=12)) + engine.planned_minutes("Barbara", a + timezone.timedelta(hours=12), b)
        self.assertAlmostEqual(whole, halves)   # the day's windows, clipped by each bucket
        self.assertTrue(engine._windows_cache)

    def test_catalog_csv_and_empty_library(self):
        h = self.c.get("/quality/parts/").content.decode()
        self.assertIn('id="fc-csv"', h)
        js = open("static/quality/catalog.js").read()
        self.assertIn("No filters in the library yet.", js)
        self.assertIn("No filter matches.", js)
