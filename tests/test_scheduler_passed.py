"""A run the line went past stays where it was planned until the planner moves it forward or gives it what ran (December 29)."""
from datetime import timedelta

from django.utils import timezone

from hmi.models import MoRun, ShiftRun
from plant.models import MO, Shift
from plant.util import from_ms
from scheduler import engine
from scheduler.models import Job

from .test_scheduler_end_split import Base
from .test_scheduler_split import post

H = 3_600_000


class Passed(Base):
    def setUp(self):
        super().setUp()
        Job.objects.filter(machine=self.m).delete()
        ShiftRun.objects.filter(machine=self.m).delete()
        MoRun.objects.filter(line=self.m.name).delete()
        s = Shift.objects.create(name="Always", start="00:00", end="24:00", days=[0, 1, 2, 3, 4, 5, 6])   # round the clock: the time of day doesn't matter
        self.m.shifts.set([s])
        self.now = timezone.now().replace(second=0, microsecond=0)
        self.a, self.b, self.c_ = [MO.objects.create(number=f"P{i}", part=self.mo.part, qty=3000, ops={"s1": True}, item_uid=self.mo.item_uid,
                                                     pleats=self.mo.pleats) for i in "ABC"]

    def ago(self, h):
        return self.now - timedelta(hours=h)

    def job(self, mo, at, follow=False):
        return Job.objects.create(mo=mo, op="s1", machine=self.m, req_start=at, follow=follow)

    def on(self, mo, since):
        return ShiftRun.objects.create(machine=self.m, line=self.m.name, start=since, mo=mo, mo_start=since, active=True)

    def sch(self):
        s = engine.compute(engine.load_world())
        return s, {k: s["res"].get(f"{mo.pk}__s1") for k, mo in (("a", self.a), ("b", self.b), ("c", self.c_))}

    def test_it_stays_where_it_was_planned_and_the_rest_goes_on_without_it(self):
        self.job(self.a, self.ago(80))
        self.job(self.b, self.ago(2))
        self.job(self.c_, self.now + timedelta(hours=1), follow=True)
        self.on(self.b, self.ago(2))
        s, r = self.sch()
        self.assertTrue(r["a"]["passed"])
        self.assertEqual(r["a"]["start"], engine.ms(self.ago(80)))
        self.assertLessEqual(r["a"]["end"], engine.ms(self.ago(2)))     # never drawn over the MO running now
        self.assertEqual(r["a"]["qty"], 3000)
        self.assertIn("passed", [x["code"] for x in r["a"]["issues"]])
        self.assertAlmostEqual(r["c"]["start"], r["b"]["end"], delta=60_000)
        self.assertFalse(r["c"]["passed"])
        self.assertEqual(s["byM"][self.m.pk], [f"{x.pk}__s1" for x in (self.b, self.c_, self.a)])

    def test_one_that_waits_for_a_late_line_isnt_passed(self):
        """Planned after the MO running now, which started late: it's next, not left behind."""
        self.job(self.b, self.ago(10))
        self.job(self.c_, self.ago(5), follow=True)
        self.on(self.b, self.ago(2))
        r = self.sch()[1]
        self.assertFalse(r["c"]["passed"])
        self.assertAlmostEqual(r["c"]["start"], r["b"]["end"], delta=60_000)

    def test_an_mo_taken_up_again_doesnt_push_the_one_planned_between(self):
        """B was planned (and ran) before A, then again after A's whole time: A had its turn."""
        self.job(self.b, self.ago(300))
        self.job(self.a, self.ago(200))
        MoRun.objects.create(line=self.m.name, mo=self.b.number, item=self.b.part, qty=5, start_time=self.ago(300), end_time=self.ago(290))
        self.on(self.b, self.ago(2))
        r = self.sch()[1]
        self.assertTrue(r["a"]["passed"])
        self.assertEqual(r["a"]["start"], engine.ms(self.ago(200)))

    def test_a_shift_change_isnt_a_new_start(self):
        """B has run since 20 hours ago over two shifts: what was planned after it still waits."""
        self.job(self.b, self.ago(20))
        self.job(self.c_, self.ago(12))
        MoRun.objects.create(line=self.m.name, mo=self.b.number, item=self.b.part, qty=5, start_time=self.ago(20), end_time=self.ago(3))
        self.on(self.b, self.ago(3))
        self.assertFalse(self.sch()[1]["c"]["passed"])

    def test_moved_forward_it_goes_after_the_one_running(self):
        self.job(self.a, self.ago(80))
        self.job(self.b, self.ago(2))
        self.on(self.b, self.ago(2))
        r = post(self.c, "/api/scheduler/job", {"moId": self.a.pk, "op": "s1", "machineId": self.m.pk, "reqStart": engine.ms(self.now), "hold": False,
                                               "near": f"{self.b.pk}__s1", "side": "after"})
        self.assertTrue(r["ok"], r)
        r = self.sch()[1]
        self.assertFalse(r["a"]["passed"])
        self.assertAlmostEqual(r["a"]["start"], r["b"]["end"], delta=60_000)

    def test_dragged_back_before_the_one_running_it_stays_there(self):
        self.job(self.a, self.now + timedelta(hours=1))
        self.job(self.b, self.ago(2))
        self.on(self.b, self.ago(2))
        at = engine.ms(self.ago(80))
        r = post(self.c, "/api/scheduler/job", {"moId": self.a.pk, "op": "s1", "machineId": self.m.pk, "reqStart": at})
        self.assertTrue(r["ok"], r)
        self.assertIn("stays at", r["note"])
        self.assertEqual(self.sch()[1]["a"]["start"], at)
        self.assertIs(Job.objects.get(mo=self.a).follow, False)

    def test_what_ran_comes_off_it_and_a_finished_one_leaves_the_board(self):
        self.job(self.a, self.ago(80))
        self.job(self.b, self.ago(2))
        self.on(self.b, self.ago(2))
        MO.objects.filter(pk=self.a.pk).update(produced=1000)
        self.assertEqual(self.sch()[1]["a"]["qty"], 2000)
        MO.objects.filter(pk=self.a.pk).update(produced=3000)
        self.assertIsNone(self.sch()[1]["a"])

    def test_the_kiosk_doesnt_plan_it_next_but_can_still_pick_it(self):
        from hmi import stagework
        self.job(self.a, self.ago(80))
        self.job(self.b, self.ago(2))
        self.job(self.c_, self.now + timedelta(hours=1), follow=True)
        self.on(self.b, self.ago(2))
        engine.refresh_floor_queue()
        self.assertEqual([m.pk for m in stagework.queue(self.m, self.b.pk)], [self.c_.pk, self.a.pk])

    def test_nothing_running_its_time_over(self):
        self.job(self.a, from_ms(engine.ms(self.ago(200))))
        r = self.sch()[1]["a"]
        self.assertTrue(r["passed"])
        self.assertEqual(r["start"], engine.ms(self.ago(200)))

    def ran(self, mo, a, b):
        MoRun.objects.create(line=self.m.name, mo=mo.number, item=mo.part, qty=5, start_time=self.ago(a), end_time=self.ago(b))

    def test_never_on_top_of_what_really_ran(self):
        """B really ran 60 to 40 hours ago. A, planned 61 hours ago, has the hour before it and no more."""
        self.job(self.a, self.ago(61))
        self.job(self.c_, self.ago(1))
        self.ran(self.b, 60, 40)
        self.on(self.c_, self.ago(2))
        r = self.sch()[1]["a"]
        self.assertTrue(r["passed"])
        self.assertEqual((r["start"], r["end"]), (engine.ms(self.ago(61)), engine.ms(self.ago(60))))

    def test_when_others_ran_through_all_its_time_it_goes_forward(self):
        self.job(self.a, self.ago(55))
        self.job(self.c_, self.ago(1))
        self.ran(self.b, 60, 3)
        self.on(self.c_, self.ago(2))
        r = self.sch()[1]
        self.assertFalse(r["a"]["passed"])
        self.assertAlmostEqual(r["a"]["start"], r["c"]["end"], delta=60_000)

    def test_with_nothing_running_the_next_one_isnt_drawn_over_the_last(self):
        self.job(self.c_, self.ago(5), follow=True)
        self.ran(self.b, 10, 1)
        self.assertGreaterEqual(self.sch()[1]["c"]["start"], engine.ms(self.ago(1)))

    def test_two_left_behind_dont_overlap(self):
        self.job(self.a, self.ago(80))
        self.job(self.b, self.ago(80))
        self.on(self.c_, self.ago(2))
        r = self.sch()[1]
        first, second = sorted((r["a"], r["b"]), key=lambda x: x["start"])
        self.assertLessEqual(first["end"], second["start"])
