"""Kiosk › Wrong MO? Change it (moChange): the line runs another MO with no changeover, and the count follows."""
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import Client, TestCase

from hmi import engine
from hmi.models import AuditLog, Downtime, MoRun, PpmReading, QCCheck, ShiftRun
from plant.demo import seed_demo
from plant.models import MO, Machine, Person
from supervisor.models import HistoryEdit


class ChangeMO(TestCase):
    def setUp(self):
        p = mock.patch.object(engine, "roll_over", side_effect=lambda sh, t: sh)
        p.start()
        self.addCleanup(p.stop)
        cache.clear()
        seed_demo(reset=True)
        self.sh = ShiftRun.objects.select_related("mo").get(line="Barbara", active=True)
        self.old = self.sh.mo
        bar = Machine.objects.get(name="Barbara")
        self.new = MO.objects.create(number="777001", part="MG3045", qty=5000, status="OPEN", line=bar, seq=9)
        self.op = engine.Ctx(user=Person.objects.get(pin="1111"), line="Barbara")
        self.lead = engine.Ctx(user=Person.objects.get(pin="4444"), line="Barbara")

    def change(self, ctx=None, **p):
        return engine.execute("moChange", {"mo": "777001", "all": True, "why": "Wrong MO picked", **p}, ctx or self.op)

    def now(self, x):
        return type(x).objects.get(pk=x.pk)

    def test_all_of_the_run_moves(self):
        n, start, before = self.sh.mo_count, self.sh.mo_start, self.old.produced
        self.assertGreater(n, 0)
        QCCheck.objects.create(shift=self.sh, t=engine.now(), line="Barbara", mo=self.old.number, item=self.old.part, by="x", passed=True, scrap=5)
        scrap, moved = self.old.scrap, engine.run_scrap(self.sh, self.old)
        count, runs = self.sh.count, MoRun.objects.count()
        r = self.change()
        self.assertTrue(r["ok"], r)
        sh, old, new = self.now(self.sh), self.now(self.old), self.now(self.new)
        self.assertEqual((sh.mo_id, sh.mo_count, sh.mo_start, sh.state, sh.count), (new.pk, n, start, self.sh.state, count))
        self.assertEqual((old.produced, new.produced, new.scrap), (before - n, n, moved))
        self.assertEqual(old.scrap, max(0, scrap - moved))
        self.assertEqual(old.status, "OPEN")                      # still to be made
        self.assertEqual(MoRun.objects.count(), runs)             # the old MO never ran here
        self.assertFalse(QCCheck.objects.filter(shift=sh, mo=old.number, t__gte=start).exists())
        self.assertFalse(Downtime.objects.filter(shift=sh, mo=old.number, start_time__gte=start).exists())
        e = HistoryEdit.objects.get(kind="log", obj_id=sh.pk, field="MO running")
        self.assertIn(self.old.number, e.old); self.assertIn("777001", e.new); self.assertEqual(e.why, "Wrong MO picked")
        self.assertTrue(AuditLog.objects.filter(action="moChange", what__contains="777001").exists())

    def test_only_the_last_ones_move(self):
        n, before = self.sh.mo_count, self.old.produced
        r = self.change(all=False, qty="40")
        self.assertTrue(r["ok"], r)
        sh, run = self.now(self.sh), MoRun.objects.get(shift=self.sh, mo=self.old.number, end_time=self.now(self.sh).mo_start)
        self.assertEqual((sh.mo_count, run.qty, self.now(self.old).produced, self.now(self.new).produced), (40, n - 40, before - 40, 40))
        made = sum(PpmReading.objects.filter(shift=sh, t__gt=sh.mo_start).values_list("units", flat=True))
        self.assertGreaterEqual(made, 40)                         # the switch is where the readings add up to 40
        self.assertGreater(sh.mo_start, self.sh.mo_start)

    def test_filters_held_since_a_recipe_change_are_in_it(self):
        t = engine.now() - timedelta(minutes=5)
        self.sh.rx = {"mo": self.old.pk, "recipe": "A", "off": True, "changed": engine.ms(t), "held": 30}
        self.sh.save(update_fields=["rx"])
        self.assertTrue(self.change()["ok"])
        sh = self.now(self.sh)
        self.assertEqual((sh.mo_count, sh.rx, self.now(self.new).produced), (self.sh.mo_count + 30, None, self.sh.mo_count + 30))

    def test_what_is_refused(self):
        self.assertIn("Say why", self.change(why="")["error"])
        self.assertIn("How many", self.change(all=False, qty="")["error"])
        self.assertIn("How many", self.change(all=False, qty=str(self.sh.mo_count + 1))["error"])
        self.assertIn("not open", self.change(mo="000000")["error"])
        self.assertIn("already running", self.change(mo=self.old.number)["error"])
        self.new.line = Machine.objects.get(name="Salvatore"); self.new.save()
        self.assertIn("supervisor", self.change()["error"])       # another line's MO
        self.assertEqual(self.now(self.sh).mo_id, self.old.pk)
        self.assertTrue(self.change(ctx=self.lead)["ok"])
        self.assertEqual(self.now(self.new).line.name, "Barbara")

    def test_not_in_the_middle_of_a_changeover(self):
        self.sh.co = {"step": 3, "oldMo": self.old.pk}
        self.sh.save(update_fields=["co"])
        self.assertIn("changeover is under way", self.change()["error"])
        self.sh.co = {"step": 1, "oldMo": self.old.pk}            # only opened, nothing ended yet
        self.sh.save(update_fields=["co"])
        self.assertTrue(self.change()["ok"])
        self.assertIsNone(self.now(self.sh).co)

    def test_on_the_kiosk(self):
        c = Client(HTTP_HX_REQUEST="true")
        c.post("/kiosk/do/station", {"line": "Barbara"})
        c.post("/kiosk/do/login", {"pin": "1111"})
        self.assertContains(c.get("/kiosk/v/controls"), "Wrong MO? Change it")
        r = c.get("/kiosk/m/mochange")
        self.assertContains(r, "777001")
        r = c.post("/kiosk/do/moChange", {"pick": "777001", "mo": "", "much": "all", "qty": "", "why": ""}, HTTP_X_IN_MODAL="1")
        self.assertContains(r, "Say why")
        r = c.post("/kiosk/do/moChange", {"pick": "777001", "mo": "", "much": "all", "qty": "", "why": "Wrong one"}, HTTP_X_IN_MODAL="1")
        self.assertEqual(self.now(self.sh).mo_id, self.new.pk, r.content)


class SinceTheRecipe(TestCase):
    """The MO is tied to when the machine changed to its recipe: Wrong MO? Change it, Pick MO, and a changeover."""
    def setUp(self):
        from .test_audit_fixes import RecipeChange
        from plant.models import FilterModel3D
        self.minutes = RecipeChange.minutes.__get__(self)
        RecipeChange.setUp(self)
        cache.clear()
        for pid, cust in (("AQ1126HP", "MG3712HP"), ("AQ1107HP", "MG4107HP")):
            FilterModel3D.objects.create(pid=pid, part=pid, data={"part": pid, "info": {"base": pid, "cust": cust}, "config": {"ui": {}}})
        MO.objects.filter(line=self.m).update(line=None)
        self.wrong = MO.objects.create(number="315963", part="MG4107HP", qty=11967, status="OPEN", line=self.m, seq=1, ops={"s1": True})
        self.right = MO.objects.create(number="32051", part="MG3712HP", qty=2688, status="OPEN", ops={"s1": True})
        ShiftRun.objects.filter(pk=self.sh.pk).update(mo=self.wrong, mo_count=0, count=0, rx=None, co=None, mo_start=self.t - timedelta(minutes=1))
        self.op = engine.Ctx(user=Person.objects.get(pin="1111"), line="Barbara")
        self.lead = engine.Ctx(user=Person.objects.get(pin="4444"), line="Barbara")

    def made(self, mo):
        return MO.objects.get(pk=mo.pk).produced

    def run_(self):
        return ShiftRun.objects.get(pk=self.sh.pk)

    def test_change_it_from_the_recipe(self):
        self.minutes(["AQ1107HP"] * 2 + [""] + ["AQ1126HP"] * 4)
        ShiftRun.objects.filter(pk=self.sh.pk).update(rx=None)       # (whatever the minute rules held is in the total too)
        MO.objects.filter(pk=self.wrong.pk).update(produced=49)
        ShiftRun.objects.filter(pk=self.sh.pk).update(mo_count=49)
        r = engine.execute("moChange", {"mo": "32051", "recipe": True, "why": "switched, not changed on the schedule"}, self.op)
        self.assertTrue(r["ok"], r)
        sh = self.run_()
        self.assertEqual((sh.mo, sh.mo_count, self.made(self.right), self.made(self.wrong)), (self.right, 28, 28, 21))
        self.assertEqual(sh.mo_start, self.t + timedelta(minutes=2))

    def changeover(self, yes):
        self.minutes(["AQ1126HP"] * 4)                                # the wrong MO is picked: 28 go to it
        self.assertEqual(self.made(self.wrong), 28)
        with mock.patch("django.utils.timezone.now", return_value=self.t + timedelta(minutes=3, seconds=30)):
            self.assertTrue(engine.execute("coOpen", {}, self.op)["ok"])
            r = engine.execute("coEnd", {"rolls": 0, "checks": [True] * 20, "qty": 28, "scrap": 0}, engine.Ctx(user=self.op.user, line="Barbara", t=self.t + timedelta(minutes=3, seconds=30)))
        self.assertTrue(r["ok"], r)
        self.minutes(["AQ1126HP"] * 2, start=4)                       # still running it meanwhile
        c = Client(HTTP_HX_REQUEST="true")
        c.post("/kiosk/do/station", {"line": "Barbara"})
        c.post("/kiosk/do/login", {"pin": "4444"})
        r = c.post("/kiosk/do/coPickMo", {"mo": "32051", "why": "emergency switch"}, HTTP_X_IN_MODAL="1")
        self.assertContains(r, "Was it already running MO 32051?")
        self.assertContains(r, "<b>28</b> filters")
        r = c.post("/kiosk/do/coTie", {"yes": yes}, HTTP_X_IN_MODAL="1")
        self.assertNotContains(r, "Was it already running")
        self.minutes(["AQ1126HP"] * 2, start=6)
        with mock.patch("hmi.commands.changeover.co_counts", return_value=(0, 0)), mock.patch("hmi.engine.counter_check", return_value=None):
            r = engine.execute("coFinish", {}, self.lead)
        self.assertTrue(r["ok"], r)

    def test_a_changeover_starts_when_the_recipe_was_loaded(self):
        self.changeover("1")
        sh = self.run_()
        self.assertEqual((self.made(self.right), self.made(self.wrong), sh.mo_count), (56, 0, 56))
        self.assertEqual(sh.mo_start, self.t - timedelta(minutes=1))
        self.assertFalse(MoRun.objects.filter(shift=sh, mo="315963").exists())   # it never ran here
        self.assertTrue(HistoryEdit.objects.filter(kind="morun", field="Moved to the next MO").exists())

    def test_no_keeps_the_count_where_it_was(self):
        self.changeover("0")
        self.assertEqual(MoRun.objects.get(shift=self.sh, mo="315963").qty, self.made(self.wrong))
        self.assertGreaterEqual(self.made(self.wrong), 28)

    def test_not_asked_when_the_recipe_is_the_old_mos_or_unknown(self):
        from hmi.commands.changeover import tie_offer
        for n, recipe in enumerate(("AQ1107HP", "77")):
            ShiftRun.objects.filter(pk=self.sh.pk).update(mo=self.wrong, co=None, state="running", rx=None)
            self.minutes([recipe] * 3, start=n * 20)
            engine.execute("coOpen", {}, self.op)
            engine.execute("coEnd", {"rolls": 0, "checks": [True] * 20, "qty": self.run_().mo_count, "scrap": 0}, engine.Ctx(user=self.op.user, line="Barbara", t=self.t + timedelta(minutes=n * 20 + 9)))
            self.assertTrue(engine.execute("coPickMo", {"mo": "32051", "why": "x"}, self.lead)["ok"])
            self.assertIsNone(tie_offer(self.run_()), recipe)

    def test_asks_when_the_recipe_loaded_is_another_filters(self):
        ShiftRun.objects.filter(pk=self.sh.pk).update(mo=self.right, rx=None)
        self.minutes(["AQ1126HP"] * 3)                                    # MG3712HP's own recipe
        ctx = engine.Ctx(user=self.op.user, line="Barbara", t=self.t + timedelta(minutes=3))
        p = {"mo": "315963", "all": True, "why": "x"}
        r = engine.execute("moChange", p, ctx)
        self.assertEqual((r["ok"], r["confirm"]["key"]), (False, "rxOk"))
        self.assertIn("Barbara is on recipe AQ1126HP, but MO 315963 is MG4107HP", r["error"])
        self.assertEqual(self.run_().mo, self.right)
        r = engine.execute("moChange", {**p, "rxOk": "1"}, ctx)
        self.assertTrue(r["ok"], r)
        self.assertTrue(AuditLog.objects.filter(what__contains="picked with recipe AQ1126HP loaded, confirmed by J. Ortiz").exists())
        # back to the filter it's on, or with no recent reading: nothing to ask
        self.assertTrue(engine.execute("moChange", {**p, "mo": "32051"}, ctx)["ok"])
        late = engine.Ctx(user=self.op.user, line="Barbara", t=self.t + timedelta(minutes=30))
        self.assertTrue(engine.execute("moChange", p, late)["ok"])
