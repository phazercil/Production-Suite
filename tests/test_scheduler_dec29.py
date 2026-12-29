"""Scheduler, December 29 afternoon: an unscheduled MO stays off, a slow start hardly moves the finish, S2K's smaller quantity comes off what's on
hold, and a filter goes by its part number."""
import json
from datetime import timedelta

from django.core.cache import cache
from django.test import TestCase

from hmi import autolink, engine, recipes
from hmi.models import MoRun, PpmReading, ShiftRun
from plant.models import MO, FilterModel3D, Machine
from plant.util import now
from scheduler.engine import compute, load_world
from scheduler.models import Job
from scheduler.views import on_hold, part_names

from .test_scheduler_ran_without import Base


class Unscheduled(Base):
    """JSR: MG4107HP was on the machine with AQ1251 loaded, and came back on the board after it was taken off."""
    def setUp(self):
        super().setUp()
        self.m = Machine.objects.filter(stage="eb", active=True).first()
        ShiftRun.objects.filter(machine=self.m).delete()
        PpmReading.objects.filter(line=self.m.name).delete()
        for i, (part, base, cust) in enumerate((("AQ1251-Particulate", "AQ1251", "MG8001"), ("AQ1251-HEPA", "AQ1251", "MG8001HP"), ("AQ1261-HEPA", "AQ1261", "MG4107HP"))):
            FilterModel3D.objects.create(pid=f"u{i}", part=part, data={"info": {"base": base, "cust": cust}})
        self.wrong = MO.objects.create(number="315965", part="MG4107HP", qty=12000, ops={"eb": True})
        self.right = MO.objects.create(number="322068", part="AQ1251-PARTICULATE", ordered_part="AQ1251", qty=3364, ops={"eb": True})
        self.job = Job.objects.create(mo=self.wrong, op="eb", machine=self.m, req_start=now())
        self.sh = ShiftRun.objects.create(machine=self.m, line=self.m.name, start=now() - timedelta(minutes=30), active=True, mo=self.wrong,
                                          mo_start=now() - timedelta(minutes=30), mo_count=100)
        for i in range(20):
            PpmReading.objects.create(machine=self.m, line=self.m.name, shift=self.sh, t=now() - timedelta(minutes=20 - i), ppm=9, units=5, recipe="AQ1251")
        Job.objects.filter(pk=self.job.pk).update(wip_qty=100)

    def drop(self):
        return self.c.post("/api/scheduler/job/delete", json.dumps({"key": self.job.key}), content_type="application/json").json()

    def test_a_shared_base_number_is_another_filters(self):
        self.assertTrue(recipes.names_another("MG4107HP", self.m.name, "AQ1251"))
        self.assertFalse(recipes.names_another("AQ1251-PARTICULATE", self.m.name, "AQ1251"))
        self.assertFalse(recipes.names_another("MG8001HP", self.m.name, "AQ1251"))

    def test_taken_off_the_board_the_machine_lets_go_too(self):
        r = self.drop()
        self.assertTrue(r["ok"], r)
        self.sh.refresh_from_db()
        self.assertIsNone(self.sh.mo_id)
        self.assertFalse(Job.objects.filter(mo=self.wrong).exists())
        self.assertFalse(MoRun.objects.filter(mo="315965").exists())   # the 100 were made on another filter's recipe

    def test_with_an_operator_on_it_it_says_so(self):
        ShiftRun.objects.filter(pk=self.sh.pk).update(person=self.lead, user_name=self.lead.name)
        r = self.drop()
        self.assertFalse(r["ok"])
        self.assertIn("ended at the kiosk", r["error"])
        self.assertTrue(Job.objects.filter(mo=self.wrong).exists())

    def test_the_scheduled_mo_on_that_recipe_takes_over_by_itself(self):
        """Even when the wrong MO's own last run taught the suite that recipe."""
        MoRun.objects.create(line=self.m.name, mo="315965", item="MG4107HP", qty=50, start_time=now() - timedelta(minutes=18), end_time=now() - timedelta(minutes=5))
        Job.objects.create(mo=self.right, op="eb", machine=self.m, req_start=now())
        sh = ShiftRun.objects.select_related("mo", "machine").get(pk=self.sh.pk)
        self.assertTrue(autolink.link(sh, "AQ1251", now(), 5))
        self.assertIsNone(sh.mo_id)
        autolink.link(sh, "AQ1251", now(), 5)
        self.assertEqual(sh.mo_id, self.right.pk)


class SlowStart(Base):
    def test_the_real_pace_counts_by_how_much_of_the_run_it_was_seen_over(self):
        mo = MO.objects.get(number="306855")
        MO.objects.filter(pk=mo.pk).update(qty=20000, produced=0, scrap=0)
        Job.objects.filter(machine=self.m).delete()
        Job.objects.create(mo=mo, op="s1", machine=self.m, req_start=now())
        sh = self.log(0, 0, mo=mo, active=True)
        from .test_schedule_actual import all_work
        with all_work():
            ShiftRun.objects.filter(pk=sh.pk).update(mo_start=now() - timedelta(minutes=5), mo_count=0)
            plan = compute(load_world())["res"][f"{mo.pk}__s1"]
            ShiftRun.objects.filter(pk=sh.pk).update(mo_start=now() - timedelta(hours=1), mo_count=int(plan["eff"] / 3))   # a third of the plan's speed
            r = compute(load_world())["res"][f"{mo.pk}__s1"]
        self.assertLess(r["pace"]["share"], 10)
        self.assertLess(r["runMin"], plan["runMin"] * 1.1)
        self.assertGreater(r["runMin"], plan["runMin"])


class OnHold(Base):
    def setUp(self):
        super().setUp()
        self.mo = MO.objects.create(number="319440", base="319440", part="MG3686", qty=40000, remaining=40000, stage="s1", ops={"s1": True}, source="s2k",
                                    stage_qty={"s1": 40000}, produced=5000)
        self.job = Job.objects.create(mo=self.mo, op="s1", machine=self.m, req_start=now(), split_mode="qty", split_qty=20000, split_base=0)

    def hold(self):
        w = load_world()
        return {h["moId"]: h["left"] for h in on_hold(w, compute(w))}.get(self.mo.pk)

    def pull(self, left, rev="001"):
        engine.import_mos(engine.Ctx(), [{"mo": f"319440-{rev}", "item": "MG3686", "qty": left}])
        self.mo.refresh_from_db()
        self.job.refresh_from_db()

    def test_a_smaller_quantity_comes_off_whats_on_hold(self):
        self.assertEqual(self.hold(), 20000)   # 35,000 left: 15,000 of part 1's, 20,000 on hold
        self.pull(30000)
        self.assertEqual((self.hold(), self.mo.qty), (15000, 35000))
        self.assertEqual(self.job.split_mode, "qty")
        self.pull(30000)
        self.assertEqual(self.hold(), 15000)   # the same again changes nothing

    def test_smaller_than_part_one_ends_the_split(self):
        self.pull(12000)
        self.assertEqual((self.job.split_mode, self.hold()), ("", None))
        self.assertEqual(self.mo.qty - self.mo.produced, 12000)
        self.assertEqual(compute(load_world())["res"][self.job.key]["qty"], 12000)

    def test_a_bigger_one_or_one_that_lags_the_machine_changes_nothing(self):
        self.pull(39000)
        self.assertEqual((self.hold(), self.mo.qty), (20000, 40000))

    def test_an_order_with_nothing_on_hold_keeps_its_quantity(self):
        Job.objects.filter(pk=self.job.pk).update(split_mode="", split_qty=None)
        self.pull(1000)
        self.assertEqual(self.mo.qty, 40000)


class Names(TestCase):
    def test_part_number_first_with_its_aq_number(self):
        cache.clear()
        FilterModel3D.objects.create(pid="a", part="AQ1290-Particulate", data={"info": {"base": "AQ1290", "cust": "MG4128"}})
        self.assertEqual(part_names("1MG4128"), {"no": "MG4128", "aq": "AQ1290"})
        self.assertEqual(part_names("1AQ1290-PARTICULATE"), {"no": "AQ1290", "aq": "Particulate"})
        self.assertEqual(part_names("MG9999"), {"no": "MG9999", "aq": ""})
