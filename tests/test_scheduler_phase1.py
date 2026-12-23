"""Scheduler Phase 1 (correctness and trust): the split-by-quantity count while Stage 1 runs, where pleats and speeds
come from and how a default is labelled, maintenance windows on the board, the conflict list with its three levels,
the record of schedule changes, and the board version check."""
from datetime import timedelta

from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from plant.demo import seed_demo
from plant.models import MO, Machine
from scheduler.engine import compute, load_world
from scheduler.models import Job

from .test_scheduler_split import post


class Base(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.c = Client()
        assert post(self.c, "/api/hmi/login", {"pin": "9999"})["ok"]
        self.j = Job.objects.filter(op="s1", machine=Machine.objects.get(name="Salvatore")).select_related("mo").order_by("req_start").first()
        self.mo, self.k = self.j.mo, self.j.key

    def res(self):
        cache.clear()
        return compute(load_world())["res"]

    def state(self):
        return self.c.get("/api/scheduler/state").json()

    def post(self, path, **body):
        return post(self.c, "/api/scheduler/" + path, {**body, "v": self.state()["v"]})


class SplitByQuantityWhileItRuns(Base):
    def test_part_1_counts_down_as_filters_are_made(self):
        left = self.mo.qty - max(0, self.mo.produced - self.mo.scrap)
        self.assertTrue(self.post("job/split", key=self.k, mode="qty", qty=1000)["ok"])
        self.assertEqual((self.res()[self.k]["qty"], self.res()[self.k + "__2"]["qty"]), (1000, left - 1000))
        MO.objects.filter(pk=self.mo.pk).update(produced=self.mo.produced + 300)      # part 1 makes 300
        r = self.res()
        self.assertEqual((r[self.k]["qty"], r[self.k + "__2"]["qty"]), (700, left - 1000))   # part 2's share doesn't shrink
        MO.objects.filter(pk=self.mo.pk).update(produced=self.mo.produced + 1000)     # part 1 is done
        r = self.res()
        self.assertNotIn(self.k, r)
        self.assertEqual(r[self.k + "__2"]["qty"], left - 1000)
        MO.objects.filter(pk=self.mo.pk).update(produced=self.mo.produced + 1200)     # and part 2 has made 200
        self.assertEqual(self.res()[self.k + "__2"]["qty"], left - 1200)

    def test_a_split_made_before_the_update_keeps_working_as_it_did(self):
        self.assertTrue(self.post("job/split", key=self.k, mode="qty", qty=1000)["ok"])
        Job.objects.filter(pk=self.j.pk).update(split_base=None)                      # as saved before the column existed
        MO.objects.filter(pk=self.mo.pk).update(produced=self.mo.produced + 300)
        self.assertEqual(self.res()[self.k]["qty"], 1000)

    def test_merging_clears_it(self):
        self.assertTrue(self.post("job/split", key=self.k, mode="qty", qty=1000)["ok"])
        self.assertIsNotNone(Job.objects.get(pk=self.j.pk).split_base)
        self.assertTrue(self.post("job/merge", key=self.k)["ok"])
        self.assertIsNone(Job.objects.get(pk=self.j.pk).split_base)
