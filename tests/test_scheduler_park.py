"""Scheduler: parking the rest of a split (part 2 off the board, in Orders › On hold) and putting it back."""
from django.core.cache import cache
from django.test import Client, TestCase

from plant.demo import seed_demo
from plant.models import Machine
from scheduler.engine import compute, load_world
from scheduler.models import Job

from .test_scheduler_split import post


class ParkTheRest(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.c = Client()
        assert post(self.c, "/api/hmi/login", {"pin": "9999"})["ok"]
        self.j = Job.objects.filter(op="s1", machine=Machine.objects.get(name="Salvatore")).select_related("mo").order_by("req_start").first()
        self.mo, self.k = self.j.mo, self.j.key
        self.total = self.mo.qty - self.mo.produced

    def state(self):
        return self.c.get("/api/scheduler/state").json()

    def test_park_and_put_back(self):
        self.assertFalse(post(self.c, "/api/scheduler/job/park", {"key": self.k})["ok"])   # not split yet
        self.assertTrue(post(self.c, "/api/scheduler/job/split", {"key": self.k, "mode": "qty", "qty": 1000})["ok"])
        self.assertTrue(post(self.c, "/api/scheduler/job/park", {"key": self.k + "__2"})["ok"])
        res = compute(load_world())["res"]
        self.assertNotIn(self.k + "__2", res)
        self.assertEqual(res[self.k]["qty"], 1000)                    # part 1 still stops at its split
        hold = self.state()["onHold"]
        self.assertEqual([(h["key"], h["left"]) for h in hold], [(self.k, self.total - 1000)])
        r = post(self.c, "/api/scheduler/job/unpark", {"key": self.k})
        self.assertTrue(r["ok"], r)
        res = compute(load_world())["res"]
        self.assertEqual(res[self.k + "__2"]["qty"], self.total - 1000)
        self.assertGreaterEqual(res[self.k + "__2"]["start"], res[self.k]["end"])
        self.assertEqual(self.state()["onHold"], [])
        self.assertFalse(post(self.c, "/api/scheduler/job/unpark", {"key": self.k})["ok"])   # already back

    def test_an_operator_split_is_not_parked(self):
        self.assertTrue(post(self.c, "/api/scheduler/job/split", {"key": self.k, "mode": "operator"})["ok"])
        r = post(self.c, "/api/scheduler/job/park", {"key": self.k})
        self.assertFalse(r["ok"])
        self.assertTrue(Job.objects.filter(mo=self.mo, op="s1", part=2).exists())
