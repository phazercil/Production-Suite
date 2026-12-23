"""The run dialog: a requested end (the start is worked back from it), split and park in one step, and Lines & Shifts
saves that follow each other; and a budget line that takes over a renamed machine by name."""
from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from plant.demo import seed_demo
from plant.models import MO, Machine
from scheduler.engine import MIN, compute, load_world
from scheduler.models import Job

from .test_scheduler_split import post


class Base(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.c = Client()
        post(self.c, "/api/hmi/login", {"pin": "9999"})
        self.m = Machine.objects.get(name="Salvatore")
        Job.objects.filter(machine=self.m).delete()
        self.mo = MO.objects.create(number="860001", part="MG3045", qty=1500, pleats=30, status="OPEN")
        self.body = {"moId": self.mo.pk, "op": "s1", "machineId": self.m.pk}
        self.now = int(timezone.now().timestamp() * 1000)
        self.key = f"{self.mo.pk}__s1"

    def res(self):
        return compute(load_world())["res"]


class RequestedEnd(Base):
    def end_on(self, days):
        """A working moment `days` ahead: where a run started then would end."""
        return post(self.c, "/api/scheduler/preview", {**self.body, "reqStart": self.now + days * 86_400_000})["res"]["end"]

    def test_the_start_is_worked_back_through_shift_time(self):
        end = self.end_on(8)
        pv = post(self.c, "/api/scheduler/preview", {**self.body, "reqStart": self.now, "reqEnd": end})
        self.assertLessEqual(abs(pv["res"]["end"] - end), 2 * MIN)
        self.assertIn("to finish by", pv["endNote"])
        r = post(self.c, "/api/scheduler/job", {**self.body, "reqStart": self.now, "reqEnd": end})
        self.assertTrue(r["ok"], r)
        self.assertLessEqual(abs(self.res()[self.key]["end"] - end), 2 * MIN)                    # saved as previewed

    def test_an_end_it_can_not_make_says_when_it_would_finish(self):
        pv = post(self.c, "/api/scheduler/preview", {**self.body, "reqStart": self.now, "reqEnd": self.now + 5 * MIN})
        self.assertIn("It can't finish by", pv["endNote"])
        self.assertGreaterEqual(pv["reqStart"], self.now - 2 * MIN)                               # not a start in the past

    def test_a_run_that_can_not_be_timed_is_refused(self):
        MO.objects.filter(pk=self.mo.pk).update(part="ZZNOPE", pleats=None)
        r = post(self.c, "/api/scheduler/job", {**self.body, "reqStart": self.now, "reqEnd": self.now + 9 * 86_400_000})
        self.assertFalse(r["ok"])
        self.assertIn("can't be timed", r["error"])


class SplitAndPark(Base):
    def test_in_one_step(self):
        self.assertTrue(post(self.c, "/api/scheduler/job", {**self.body, "reqStart": self.now})["ok"])
        self.assertFalse(post(self.c, "/api/scheduler/job/split", {"key": self.key, "mode": "operator", "park": True})["ok"])
        self.assertTrue(post(self.c, "/api/scheduler/job/split", {"key": self.key, "mode": "qty", "qty": 400, "park": True})["ok"])
        res = self.res()
        self.assertEqual((res[self.key]["qty"], self.key + "__2" in res), (400, False))
        hold = self.c.get("/api/scheduler/state").json()["onHold"]
        self.assertEqual([(h["key"], h["left"]) for h in hold], [(self.key, 1100)])


class LinesAndBudget(Base):
    def test_a_save_returns_the_fingerprint_the_next_one_needs(self):
        st = self.c.get("/api/scheduler/state").json()
        cfg = st["cfg"]
        cfg["machines"][0]["scrap"] = 2
        r = post(self.c, "/api/scheduler/config", {**cfg, "cfgSig": st["cfgSig"]})
        cfg["machines"][1]["scrap"] = 3
        r2 = post(self.c, "/api/scheduler/config", {**cfg, "cfgSig": r["cfgSig"]})
        self.assertTrue(r["ok"] and r2["ok"], (r, r2))
        self.assertEqual([m["scrap"] for m in self.c.get("/api/scheduler/state").json()["cfg"]["machines"][:2]], [2, 3])

    def test_a_budget_line_goes_to_the_machine_that_has_its_name_now(self):
        from labor.models import LaborPlan
        from labor.sync import budget_diff
        LaborPlan.objects.create(pk=1, version=1, data={"suiteRemoved": [self.m.pk], "lines": [
            {"id": "L1", "name": "salvatore", "machineId": 99999, "stage": "Stage 1", "activeShifts": {"1": True, "2": True}}]})
        self.assertNotIn("Not in the Labor Budget (deleted there)", budget_diff().get(self.m.pk, []))
        LaborPlan.objects.filter(pk=1).update(data={"suiteRemoved": [self.m.pk], "lines": []})
        self.assertIn("Not in the Labor Budget (deleted there)", budget_diff()[self.m.pk])
