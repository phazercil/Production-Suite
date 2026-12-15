"""A filter's own speed per line (Quality › Filter catalog): the line's value, else the all-lines one, else the
machine's rated speed, for the goal, the speed chart, reports and the Scheduler; kept through an asset-database import."""
import json

from django.core.cache import cache
from django.test import Client, TestCase

from hmi import engine
from plant.demo import seed_demo
from plant.models import PartSpec, Person
from plant.util import own_speed, part_spec


class LineSpeed(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.ps = PartSpec.objects.create(key="AQ6001", pleats=40, speed=250)
        self.admin = engine.Ctx(user=Person.objects.get(pin="9999"))

    def save(self, **row):
        return engine.execute("partsSave", {"rows": [{"k": "AQ6001", "pleats": "40", "speed": "250", **row}]}, self.admin)

    def test_line_value_then_all_lines(self):
        self.assertTrue(self.save(**{"speed@Barbara": "280", "speed@Salvatore": ""})["ok"])
        spec = part_spec("AQ6001")
        self.assertEqual((own_speed(spec, "Barbara"), own_speed(spec, "Salvatore")), (280, 250))
        self.assertEqual(own_speed({"speed": None}, "Barbara"), 0)
        self.assertFalse(self.save(**{"speed@Barbara": "-3"})["ok"])
        self.assertTrue(self.save(**{"speed@Barbara": ""})["ok"])
        self.assertEqual(PartSpec.objects.get(pk=self.ps.pk).extra.get("speedBy"), None)

    def test_scheduler_uses_the_line_value(self):
        from scheduler import engine as sched
        self.save(**{"speed@Barbara": "280"})
        sched._OWN["t"] = 0
        self.assertEqual(sched.own_speed("AQ6001", "Barbara"), 280)
        self.assertEqual(sched.own_speed("AQ6001", "Salvatore"), 250)

    def test_catalog_page_has_a_column_per_line(self):
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        self.save(**{"speed@Barbara": "280"})
        r = c.get("/quality/?tab=parts&q=AQ6001").content.decode()
        self.assertIn("Speed on Barbara", r)
        self.assertIn('name="speed@Barbara" value="280', r)
        r = c.post("/quality/", {"action": "partsSave", "k": ["AQ6001"], "pleats": ["40"], "speed": ["250"], "speed@Barbara": ["290"],
                                 "speed@Salvatore": [""], "rev": ["A"], "media": [""]})
        self.assertEqual(PartSpec.objects.get(pk=self.ps.pk).extra["speedBy"], {"Barbara": 290})
