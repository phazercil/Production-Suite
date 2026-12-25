"""Dragging a block on the board: its size on every line in one answer, and dropping it against another run with no gap
and no overlap (snap)."""
from django.core.cache import cache
from django.test import Client, TestCase

from plant.demo import seed_demo
from plant.models import MO, Machine
from plant.util import from_ms
from scheduler.engine import MIN, compute, load_world
from scheduler.models import Job

from .test_scheduler_split import post


class Drag(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.c = Client()
        post(self.c, "/api/hmi/login", {"pin": "9999"})
        self.m = Machine.objects.get(name="Salvatore")
        Job.objects.filter(machine=self.m).delete()
        world = load_world()   # an hour into the longest stretch of work a week ahead, clear of breaks and shift ends
        cal, m = compute(world)["cal"], next(x for x in world["cfg"]["machines"] if x["id"] == self.m.pk)
        s, _ = max(cal.between(m, world["now"] + 6 * 86_400_000, world["now"] + 10 * 86_400_000), key=lambda x: x[1] - x[0])
        self.t0 = int(s) + 60 * MIN
        self.a, self.b, self.new = (self.mo(n, p) for n, p in (("870001", "ZA"), ("870002", "ZB"), ("870003", "ZC")))
        self.ka, self.kb, self.kn = (f"{x.pk}__s1" for x in (self.a, self.b, self.new))

    def mo(self, number, part, qty=1500):
        return MO.objects.create(number=number, part=part, qty=qty, pleats=30, status="OPEN")

    def put(self, mo, at):
        Job.objects.create(mo=mo, op="s1", machine=self.m, req_start=from_ms(at), follow=False)

    def drop(self, near, side, **kw):
        return post(self.c, "/api/scheduler/job", {"moId": self.new.pk, "op": "s1", "machineId": self.m.pk, "reqStart": self.t0,
                                                    "near": near, "side": side, **kw})

    def res(self):
        return compute(load_world())["res"]

    def test_sizes_for_every_line_match_the_run_as_planned(self):
        r = self.c.get(f"/api/scheduler/sizes?moId={self.new.pk}&op=s1").json()
        self.assertEqual(set(r["sizes"]), {str(x) for x in Machine.objects.filter(stage="s1").values_list("pk", flat=True)})
        self.put(self.new, self.t0)
        self.assertAlmostEqual(r["sizes"][str(self.m.pk)]["run"], self.res()[self.kn]["runMin"], places=3)
        half = self.c.get(f"/api/scheduler/sizes?moId={self.b.pk}&op=s1&splitQty=750").json()["sizes"][str(self.m.pk)]["run"]
        self.assertLess(half, r["sizes"][str(self.m.pk)]["run"] * .52)

    def test_before_a_run_it_ends_where_that_one_starts(self):
        self.put(self.b, self.t0)
        b0 = self.res()[self.kb]["start"]
        self.assertTrue(self.drop(self.kb, "before")["ok"])
        r = self.res()
        self.assertTrue(0 <= r[self.kb]["start"] - r[self.kn]["end"] < 2 * MIN, (r[self.kn]["end"], r[self.kb]["start"]))
        self.assertEqual(r[self.kb]["start"], b0)                                  # the one it was dropped against didn't move

    def test_after_a_run_it_starts_where_that_one_ends(self):
        self.put(self.a, self.t0)
        self.assertTrue(self.drop(self.ka, "after")["ok"])
        r = self.res()
        self.assertEqual(Job.objects.get(mo=self.new).req_start, from_ms(r[self.ka]["end"]))
        self.assertGreaterEqual(r[self.kn]["start"], r[self.ka]["end"])

    def test_between_two_runs_with_no_room_the_second_moves_later(self):
        self.put(self.a, self.t0)
        self.put(self.b, self.t0 + MIN)                                            # asked for early, so it waits for the first
        for near, side in ((self.ka, "after"), (self.kb, "before")):
            r = self.drop(near, side)
            self.assertTrue(r["ok"], r)
            self.assertEqual([k for k in compute(load_world())["byM"][self.m.pk] if k in (self.ka, self.kb, self.kn)], [self.ka, self.kn, self.kb], side)
        self.assertIn("isn't room", r["note"])
        res = self.res()
        self.assertGreaterEqual(res[self.kb]["start"], res[self.kn]["end"])

    def test_split_first_is_sized_as_the_part_made_now(self):
        self.put(self.b, self.t0)
        self.assertTrue(self.drop(self.kb, "before", splitQty=500, rest="hold")["ok"])
        r = self.res()
        self.assertEqual(r[self.kn]["qty"], 500)
        self.assertTrue(0 <= r[self.kb]["start"] - r[self.kn]["end"] < 2 * MIN)

    def test_a_run_that_has_moved_away_is_refused(self):
        self.put(self.b, self.t0)
        Job.objects.filter(mo=self.b).update(machine=Machine.objects.get(name="Barbara"))
        r = self.drop(self.kb, "before")
        self.assertFalse(r["ok"])
        self.assertIn("has moved", r["error"])
