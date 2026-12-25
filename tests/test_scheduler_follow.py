"""Runs move up when their line gets ahead, unless they hold their start; and a later stage's running order starts now."""
from datetime import timedelta

from django.utils import timezone

from hmi import stagework
from hmi.models import ShiftRun
from plant.models import MO, Machine, Shift
from scheduler import engine
from scheduler.models import Job

from .test_scheduler_end_split import Base
from .test_scheduler_split import post

H = 3_600_000


class Follow(Base):
    def setUp(self):
        super().setUp()
        Job.objects.filter(machine=self.m).delete()
        ShiftRun.objects.filter(machine=self.m).delete()
        # crewed round the clock with no breaks, so the time of day doesn't matter
        s = Shift.objects.create(name="Always", start="00:00", end="24:00", days=[0, 1, 2, 3, 4, 5, 6])
        self.m.shifts.set([s])
        self.t = engine.ms(timezone.now().replace(second=0, microsecond=0)) + 24 * H
        self.mos = [MO.objects.create(number=f"F{i}", part=self.mo.part, qty=3000, ops={"s1": True}, item_uid=self.mo.item_uid, pleats=self.mo.pleats) for i in range(3)]

    def put(self, i, at, **kw):
        r = post(self.c, "/api/scheduler/job", {"moId": self.mos[i].pk, "op": "s1", "machineId": self.m.pk, "reqStart": at, **kw})
        self.assertTrue(r["ok"], r)

    def run_(self, i):
        w = engine.load_world()
        return engine.compute(w)["res"].get(f"{self.mos[i].pk}__s1")

    def follow(self, i):
        return Job.objects.get(mo=self.mos[i]).follow

    def three(self):
        """One tomorrow, the next dropped right after it, the third a day later."""
        self.put(0, self.t)
        self.put(1, self.t, near=f"{self.mos[0].pk}__s1", side="after")
        self.put(2, self.run_(1)["end"] + 24 * H)

    def finish(self, i):
        MO.objects.filter(pk=self.mos[i].pk).update(status="CLOSE")

    def test_dropped_against_a_run_follows_it_and_one_with_a_gap_holds(self):
        self.three()
        self.assertEqual([self.follow(i) for i in range(3)], [False, True, False])

    def test_it_moves_up_when_the_run_before_it_finishes_early(self):
        self.three()
        held = self.run_(2)["start"]
        self.finish(0)
        now = engine.ms(timezone.now())
        self.assertLess(abs(self.run_(1)["start"] - now), 5 * 60_000)
        self.assertAlmostEqual(self.run_(2)["start"], held, delta=1000)        # put at a time of its own: it stays there

    def test_the_ones_after_it_move_up_too(self):
        self.put(0, self.t)
        self.put(1, self.t, near=f"{self.mos[0].pk}__s1", side="after")
        self.put(2, self.t, near=f"{self.mos[1].pk}__s1", side="after")
        self.finish(0)
        self.assertAlmostEqual(self.run_(2)["start"], self.run_(1)["end"], delta=60_000)
        self.assertLess(self.run_(2)["start"], self.t)

    def test_held_by_hand_and_let_go(self):
        self.three()
        at = self.run_(1)["start"]
        self.put(1, at, hold=True)
        self.assertIs(self.follow(1), False)
        self.finish(0)
        self.assertAlmostEqual(self.run_(1)["start"], at, delta=1000)
        self.put(1, at, hold=False)
        self.assertIs(self.follow(1), True)
        self.assertLess(self.run_(1)["start"], at)

    def test_taking_a_run_away_leaves_its_time_free(self):
        self.three()
        at = self.run_(1)["start"]
        self.assertTrue(post(self.c, "/api/scheduler/job/delete", {"key": f"{self.mos[0].pk}__s1"})["ok"])
        self.assertAlmostEqual(self.run_(1)["start"], at, delta=1000)

    def test_a_run_dropped_after_one_that_moved_up_goes_after_it(self):
        self.three()
        self.finish(0)
        self.put(2, self.t, near=f"{self.mos[1].pk}__s1", side="after")
        a, b = self.run_(1), self.run_(2)
        self.assertAlmostEqual(b["start"], a["end"], delta=60_000)
        self.assertLess(a["start"], b["start"])

    def test_a_run_already_on_the_board_is_worked_out_from_where_it_is(self):
        self.three()
        Job.objects.update(follow=None)          # as an update from an older version leaves it
        before = [self.run_(i)["start"] for i in range(3)]
        engine.refresh_plan_times()
        self.assertEqual([self.follow(i) for i in range(3)], [False, True, False])
        for i in range(3):
            self.assertAlmostEqual(self.run_(i)["start"], before[i], delta=1000)
        self.assertFalse(Job.objects.filter(follow__isnull=True).exists())


class LaterStage(Base):
    def setUp(self):
        super().setUp()
        self.eb = Machine.objects.filter(stage="eb").first()
        Machine.objects.filter(pk=self.eb.pk).update(operated=True)
        self.eb.refresh_from_db()
        Job.objects.filter(machine=self.eb).delete()
        now = timezone.now()
        self.a, self.b = (MO.objects.create(number=f"E{i}", part=self.mo.part, qty=2000, ops={"s1": False, "eb": True}) for i in range(2))
        for i, mo in enumerate((self.a, self.b)):
            Job.objects.create(mo=mo, op="eb", machine=self.eb, req_start=now + timedelta(days=2 + i), follow=False)

    def res(self, mo):
        return engine.compute(engine.load_world())["res"][f"{mo.pk}__eb"]

    def test_the_order_running_goes_first_from_now_with_what_is_left(self):
        stagework.start_job(self.eb, self.b, "J")
        stagework.add_made(self.eb, self.b.pk, 500)
        r = self.res(self.b)
        self.assertTrue(r["running"])
        self.assertEqual(r["qty"], 1500)
        self.assertLess(r["start"], self.res(self.a)["start"])
        stagework.end_job(self.eb, self.b, complete=False)      # put aside: back at its own time, with what is left
        r = self.res(self.b)
        self.assertEqual((r["running"], r["qty"]), (False, 1500))
        self.assertGreater(r["start"], engine.ms(timezone.now() + timedelta(days=1)))

    def test_it_does_not_take_the_order_out_of_its_pleaters_queue(self):
        """An order can be on End Bands while its pleating is still to do elsewhere."""
        MO.objects.filter(pk=self.b.pk).update(ops={"s1": True, "eb": True})
        self.b.refresh_from_db()
        Job.objects.create(mo=self.b, op="s1", machine=self.m, req_start=timezone.now(), follow=False)
        stagework.start_job(self.eb, self.b, "J")
        ShiftRun.objects.create(machine=self.eb, line=self.eb.name, user_name="J", shift_name="1st shift", start=timezone.now(), mo=self.b, active=True, state="running")
        engine.refresh_floor_queue()
        self.b.refresh_from_db()
        self.assertEqual(self.b.line_id, self.m.pk)
