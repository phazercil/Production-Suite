"""Changeovers: every filter counted goes to an MO, and two trackers decide where the count switches, the operator's
tap and the machine's recipe change.
- Full changeover: the recipe decides. Filters on the old recipe after End order are the old MO's (running out), on
  the new recipe the new MO's; with no recipe reported, End order decides. Short runs count (no test pieces).
- Inkjet changeover: the tap decides. The old MO gets the operator's count; what the machine counted beyond it, and
  everything since, is the new MO's, whose time starts at the tap.
- The right recipe: a filter's Recipe from the 3D filter builder (or its last run) is checked against the machine's."""
import json
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from hmi import engine
from hmi.models import ChangeoverPiece, MoRun, Notice, ShiftRun
from plant.demo import seed_demo
from plant.models import MO, FilterModel3D, Machine

from .test_suite import no_planned_time


class ChangeoverCountTests(TestCase):
    def setUp(self):
        no_planned_time(self)
        cache.clear()
        seed_demo(reset=True)
        self.bar = Machine.objects.get(name="Barbara")
        self.c = Client()
        self.c.post("/api/hmi/login", json.dumps({"pin": "1111"}), content_type="application/json")
        self.t = timezone.now().replace(second=0, microsecond=0) - timedelta(minutes=40)
        sh = self.sh()
        sh.last_count, sh.mo_count, sh.mo_start, sh.rx = 1000, 0, self.t - timedelta(minutes=1), None
        sh.save()
        self.old = sh.mo
        self.count, self.i = 1000, 0

    def cmd(self, n, p=None):
        return self.c.post("/api/hmi/cmd", json.dumps({"name": n, "p": p or {}, "line": "Barbara"}), content_type="application/json").json()

    def sh(self):
        return ShiftRun.objects.get(machine=self.bar, active=True)

    def make(self, minutes, per_min, recipe="", run=True):
        for _ in range(minutes):
            self.count += per_min
            engine.tick(self.bar, {"ppm": 300 if run else 0, "run": run, "count": self.count, "recipe": recipe}, self.t + timedelta(minutes=self.i))
            self.i += 1

    def end_order(self, qty):
        assert self.cmd("coOpen")["ok"]
        r = self.cmd("coEnd", {"rolls": 1, "checks": [True] * 10, "qty": qty, "scrap": 0})
        assert r["ok"], r
        sh = self.sh()   # on the test's clock (its minutes are ticked in the past)
        at = engine.ms(self.t + timedelta(minutes=self.i))
        sh.co = {**sh.co, "start": at, "first": at, "endAt": at}
        sh.save()

    def finish(self, mo):
        r = self.cmd("coPick", {"mo": mo})
        assert r["ok"], r
        for i in range(20):
            self.cmd("coStep", {"i": i, "checked": True})
        sh = self.sh()   # the counter was cleared at the start of the changeover (Finish checks it)
        sh.co = {**sh.co, "cleared": engine.ms(self.t)}
        sh.save()
        r = self.cmd("coFinish")
        assert r["ok"], r
        return r

    def produced(self, mo):
        return MO.objects.get(pk=mo.pk if hasattr(mo, "pk") else MO.objects.get(number=mo).pk).produced

    def test_full_changeover_the_recipe_decides(self):
        self.make(3, 10, "R12")                     # the old MO on R12: 30
        old_before = self.produced(self.old)
        self.end_order(30)
        self.make(2, 10, "R12")                     # still R12 after End order: running out the old filter
        self.make(3, 0, "R12", run=False)           # stopped for the changeover
        self.make(1, 10, "R15")                     # a short run on the new recipe: counts (no test pieces)
        self.make(1, 0, "R15", run=False)
        self.make(4, 10, "R15")                     # running on the new filter
        new = MO.objects.get(number="306785")
        new_before = new.produced
        self.finish("306785")
        self.assertEqual(self.produced(self.old) - old_before, 20)     # the run-out on R12
        self.assertEqual(self.produced(new) - new_before, 50)          # everything on R15
        run = MoRun.objects.filter(mo=self.old.number).order_by("-id").first()
        self.assertEqual(run.qty, 50)                                  # 30 counted + 20 run-out
        piece = ChangeoverPiece.objects.filter(line="Barbara").order_by("-id").first()
        self.assertIn("R12 → R15", piece.note)
        self.assertIn(f"MO {self.old.number} 50", piece.note)
        sh = self.sh()
        self.assertEqual(sh.mo_count, 50)
        self.assertEqual(sh.mo_start, self.t + timedelta(minutes=7))   # the new MO's time: when the recipe changed

    def test_no_recipe_reported_the_tap_decides(self):
        self.make(3, 10)
        self.end_order(30)
        self.make(2, 10)                            # no recipe: after End order it's the new MO's
        new_before = self.produced("306785")
        self.finish("306785")
        self.assertEqual(self.produced("306785") - new_before, 20)
        self.assertIn("didn't report a recipe change", ChangeoverPiece.objects.filter(line="Barbara").order_by("-id").first().note)

    def test_inkjet_changeover_the_tap_decides_and_the_operators_count(self):
        old_before = self.produced(self.old)
        self.make(3, 10, "R12")                     # the machine counted 30
        self.end_order(25)                         # the operator counted 25: the 5 beyond are the new MO's
        tap = self.t + timedelta(minutes=self.i)
        self.make(2, 10, "R12")                     # the line keeps running on the same recipe
        new_before = self.produced("306785")
        with mock.patch("hmi.commands.changeover.inkjet_change", return_value=True):
            r = self.cmd("coPick", {"mo": "306785"})
            self.assertTrue(r["ok"], r)
            self.make(1, 10, "R12")                 # after the pick: straight to the new MO
            for i in range(20):
                self.cmd("coStep", {"i": i, "checked": True})
            sh = self.sh()
            sh.co = {**sh.co, "cleared": engine.ms(self.t)}
            sh.save()
            self.assertTrue(self.cmd("coFinish")["ok"])
        self.assertEqual(self.produced(self.old) - old_before, 25)     # the operator's count
        self.assertEqual(self.produced("306785") - new_before, 35)     # 5 beyond the count + 20 + 10
        sh = self.sh()
        self.assertEqual((sh.mo_count, sh.mo_start.replace(second=0, microsecond=0)), (35, tap.replace(second=0, microsecond=0)))
        self.assertIn("tap on changeover", ChangeoverPiece.objects.filter(line="Barbara").order_by("-id").first().note)

    def test_the_right_recipe_is_checked(self):
        FilterModel3D.objects.create(pid="MG3045", part="MG3045", data={"info": {"recipe": "R20"}})
        self.make(3, 10, "R12")
        self.end_order(30)
        self.make(3, 10, "R15")
        self.assertTrue(self.cmd("coPick", {"mo": "306785"})["ok"])
        from hmi.commands.changeover import count_view
        sh = self.sh()
        v = count_view(sh, sh.co, MO.objects.get(number="306785"))
        self.assertEqual((v["rxNow"], v["expected"], v["expectedHow"], v["wrong"]), ("R15", "R20", "3D filter builder", True))
        for i in range(20):
            self.cmd("coStep", {"i": i, "checked": True})
        sh.co = {**self.sh().co, "cleared": engine.ms(self.t)}
        sh.save()
        self.assertTrue(self.cmd("coFinish")["ok"])
        self.assertIn("MG3045 runs on R20, the machine is on R15", ChangeoverPiece.objects.filter(line="Barbara").order_by("-id").first().note)
        self.assertTrue(Notice.objects.filter(text__contains="runs on R20").exists())

    def test_a_recipe_is_learned_from_the_last_run(self):
        from hmi.recipes import recipe_for
        self.make(5, 10, "R12")
        MoRun.objects.create(shift=self.sh(), line="Barbara", mo="1", item="MG3045", qty=50,
                             start_time=self.t - timedelta(minutes=1), end_time=self.t + timedelta(minutes=5))
        self.assertEqual(recipe_for("MG3045", "Barbara"), ("R12", "learned"))
        self.assertEqual(recipe_for("NOPE1", "Barbara"), ("", ""))
