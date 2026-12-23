"""A filter's own speed per line (Quality › Filter catalog): the line's value, else the all-lines one, else the
machine's rated speed, for the goal, the speed chart, reports and the Scheduler; kept through an asset-database import."""
import json

from django.core.cache import cache
from django.test import Client, TestCase

from hmi import engine
from plant.demo import seed_demo
from plant import specs
from plant.models import Person
from plant.util import own_speed, part_spec


class LineSpeed(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.x = specs.put("AQ6001", pleats=40, speed=250)
        self.admin = engine.Ctx(user=Person.objects.get(pin="9999"))

    def save(self, **by):
        return engine.execute("partSpeeds", {"id": self.x.pid, "speed": "250", "by": by}, self.admin)

    def test_line_value_then_all_lines(self):
        self.assertTrue(self.save(Barbara="280", Salvatore="")["ok"])
        spec = part_spec("AQ6001")
        self.assertEqual((own_speed(spec, "Barbara"), own_speed(spec, "Salvatore")), (280, 250))
        self.assertEqual(own_speed({"speed": None}, "Barbara"), 0)
        self.assertFalse(self.save(Barbara="-3")["ok"])
        self.assertTrue(self.save(Barbara="")["ok"])
        self.assertEqual(specs.get("AQ6001").speed_by, {})

    def test_scheduler_uses_the_line_value(self):
        from scheduler import engine as sched
        self.save(Barbara="280")
        sched._OWN["t"] = 0
        self.assertEqual(sched.own_speed("AQ6001", "Barbara"), 280)
        self.assertEqual(sched.own_speed("AQ6001", "Salvatore"), 250)

    def test_the_typed_values_list_leaves_speeds_alone(self):
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        self.save(Barbara="280")
        r = c.get("/quality/?tab=parts&q=AQ6001").content.decode()
        self.assertIn("Parts with no 3D design yet", r)
        self.assertNotIn('name="speed', r)   # one editor: the filter's Speed goal
        c.post("/quality/", {"action": "partsSave", "k": ["AQ6001"], "pleats": ["41"], "speed": ["999"], "speed@Barbara": ["290"],
                             "rev": ["A"], "media": [""]})
        ps = specs.get("AQ6001")
        self.assertEqual((ps.pleats, ps.speed, ps.speed_by), (41, 250, {"Barbara": 280}))
        self.assertIn("Filter catalog", engine.execute("partSet", {"k": "AQ6001", "f": "speed", "v": "1"}, self.admin)["error"])
