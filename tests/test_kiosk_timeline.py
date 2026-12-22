"""The kiosk's Schedule timeline lays out a line's planned runs the way the Scheduler works them out now, not from
the times stored on the MOs at the last queue write (which go stale while the running MO is slower or faster)."""
from datetime import timedelta

from django.core.cache import cache
from django.test import TestCase

from hmi.kscreen import line_blocks
from hmi.models import ShiftRun
from plant.demo import seed_demo
from plant.models import MO, Machine
from plant.util import ms, now
from scheduler.engine import compute, load_world

from .test_suite import no_planned_time


class KioskTimeline(TestCase):
    def setUp(self):
        no_planned_time(self)
        cache.clear()
        seed_demo(reset=True)
        self.m = Machine.objects.get(name="Barbara")

    def blocks(self):
        sh = ShiftRun.objects.filter(machine=self.m, active=True).first()
        return line_blocks(_S(), self.m, sh, ms(now()))

    def test_planned_runs_follow_the_scheduler_not_stale_stored_times(self):
        # stored plan times from long ago: they mustn't be what the timeline draws
        MO.objects.filter(line=self.m, status="OPEN").update(plan_start=now() - timedelta(days=3), plan_end=now() - timedelta(days=3))
        sch = compute(load_world())
        want = {sch["res"][k]["moId"]: sch["res"][k] for k in sch["byM"].get(self.m.pk, []) if not sch["res"][k].get("running")}
        runs = [b for b in self.blocks() if b["kind"] == "mo" and not b["running"]]
        self.assertTrue(runs)
        for b in runs:
            self.assertAlmostEqual(b["start"], want[b["m"].pk]["runStart"], delta=60000)   # (worked out a moment apart)
            self.assertAlmostEqual(b["end"], want[b["m"].pk]["end"], delta=60000)
        allb = sorted(self.blocks(), key=lambda b: b["start"])
        for a, b in zip(allb, allb[1:]):
            self.assertLessEqual(a["end"], b["start"] + 60000)   # nothing drawn on top of anything else


    def test_a_queued_mo_with_no_run_on_the_board_uses_its_stored_times(self):
        t = now() + timedelta(days=2)
        mo = MO.objects.create(number="950009", part="MG4062HP", qty=100, status="OPEN", line=self.m, seq=90,
                               plan_start=t, plan_end=t + timedelta(hours=2))
        b = next(b for b in self.blocks() if b["kind"] == "mo" and b["m"].pk == mo.pk)
        self.assertEqual((b["start"], b["end"]), (ms(t), ms(t + timedelta(hours=2))))


class _S:
    rules = {}
