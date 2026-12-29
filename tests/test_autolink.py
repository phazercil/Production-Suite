"""The scheduled MO is linked to the machine by itself, only when the machine's recipe is that filter's
(hmi/autolink.py): with no MO, after a recipe change, and between two MOs on one recipe."""
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from django.utils.timezone import localtime

from hmi import autolink, engine, inkjet, recipes
from hmi.commands import changeover
from hmi.models import AuditLog, MoRun, ShiftRun
from plant.models import MO, FilterModel3D, Person
from plant.util import ms

from .test_audit_fixes import RecipeChange


class AutoLink(TestCase):
    minutes = RecipeChange.minutes

    def setUp(self):
        RecipeChange.setUp(self)
        cache.clear()
        MO.objects.filter(line=self.m).update(line=None)   # the board: only what each test schedules
        # one filter known by two numbers: the base AQ1293 and the customer number MG4127
        FilterModel3D.objects.create(pid="AQ1293-Particulate", part="AQ1293-Particulate", data={
            "part": "AQ1293-Particulate", "info": {"base": "AQ1293", "cust": "MG4127"}, "config": {"ui": {"c_ink": True}}})
        self.seq = 0

    def order(self, number, part, qty):
        self.seq += 1
        return MO.objects.create(number=number, part=part, qty=qty, line=self.m, seq=self.seq, status="OPEN", ops={"s1": True})

    def nobody(self, mo=None):
        ShiftRun.objects.filter(pk=self.sh.pk).update(person=None, user_name="", mo=mo, mo_count=0, count=0, rx=None, co=None, start=self.t - timedelta(minutes=30))

    def run_(self):
        return ShiftRun.objects.get(pk=self.sh.pk)

    def made(self, mo):
        return MO.objects.get(pk=mo.pk).produced

    # ---- no MO on the machine
    def test_the_scheduled_mo_is_linked_with_what_the_recipe_made(self):
        mo = self.order("317928-010", "MG4127", 24624)
        self.nobody()
        self.minutes(["AQ9999", "AQ9999", "AQ1293", "AQ1293", "AQ1293"])
        sh = self.run_()
        self.assertEqual(sh.mo, mo)
        self.assertEqual((sh.mo_count, self.made(mo), sh.count), (21, 21, 35))   # not the 14 made on the other recipe
        self.assertEqual(sh.mo_start, self.t + timedelta(minutes=1))
        self.assertTrue(AuditLog.objects.filter(what__contains="317928-010").exists())

    def test_nothing_is_linked_without_the_right_recipe(self):
        self.order("M1", "MG4127", 1000)
        self.nobody()
        self.minutes(["AQ9999"] * 4 + [""] * 3)
        self.assertIsNone(self.run_().mo)

    def test_one_minute_on_the_recipe_is_not_enough(self):
        self.order("M1", "MG4127", 1000)
        self.nobody()
        self.minutes(["AQ9999", "AQ1293", "AQ9999"])
        self.assertIsNone(self.run_().mo)

    def test_an_order_on_another_line_or_already_full_is_passed_over(self):
        full = self.order("M1", "MG4127", 1000)
        MO.objects.filter(pk=full.pk).update(produced=1000)
        other = self.order("M2", "MG4127", 1000)
        MO.objects.filter(pk=other.pk).update(line=None)
        mine = self.order("M3", "AQ1293-Particulate", 1000)
        self.nobody()
        self.minutes(["AQ1293"] * 2)
        self.assertEqual(self.run_().mo, mine)

    def test_a_set_recipe_decides_over_the_part_number(self):
        x = FilterModel3D.objects.get(pid="AQ1293-Particulate")
        x.data["info"]["recipe"] = "R55"
        x.save()
        self.assertFalse(recipes.runs_on("MG4127", "Barbara", "AQ1293"))
        self.assertTrue(recipes.runs_on("MG4127", "Barbara", "R55"))

    # ---- nobody logged in, on a recipe that isn't the MO's, and nothing scheduled on it
    def other_filter(self):
        FilterModel3D.objects.create(pid="AQ1126HP", part="AQ1126HP", data={"part": "AQ1126HP", "info": {"base": "AQ1126HP"}, "config": {"ui": {}}})
        FilterModel3D.objects.create(pid="AQ1107HP", part="AQ1107HP", data={"part": "AQ1107HP", "info": {"base": "AQ1107HP", "cust": "MG4107HP"}, "config": {"ui": {}}})
        return self.order("315963-011", "MG4107HP", 11967)

    def test_an_mo_the_machine_never_ran_is_taken_off(self):
        mo = self.other_filter()
        self.nobody(mo)
        self.minutes(["AQ1126HP"] * 4)
        sh = self.run_()
        self.assertEqual((sh.mo, sh.mo_count, self.made(mo), sh.count), (None, 0, 0, 28))   # counted for the shift, not the MO
        self.assertFalse(MoRun.objects.filter(shift=sh, mo=mo.number).exists())
        mo.refresh_from_db()
        self.assertEqual((mo.status, mo.line), ("OPEN", self.m))                             # still scheduled here
        self.assertTrue(AuditLog.objects.filter(what__contains="315963-011 (MG4107HP) taken off the machine").exists())

    def test_what_it_made_before_the_recipe_changed_stays_its_own(self):
        mo = self.other_filter()
        self.nobody(mo)
        self.minutes(["AQ1107HP"] * 3 + ["AQ1126HP"] * 4)
        sh = self.run_()
        self.assertEqual((sh.mo, self.made(mo), MoRun.objects.get(shift=sh, mo=mo.number).qty), (None, 21, 21))
        # an MO for the filter it's running is scheduled: it gets everything made on the recipe
        new = self.order("M9", "AQ1126HP", 1000)
        self.minutes(["AQ1126HP"], start=7)
        self.assertEqual((self.run_().mo, self.made(new), self.made(mo)), (new, 35, 21))

    def test_not_with_an_operator_or_a_recipe_nobody_knows(self):
        mo = self.other_filter()
        self.nobody(mo)
        self.minutes(["R77"] * 4)                       # not a filter in the catalog: can't be told
        self.assertEqual(self.run_().mo, mo)
        ShiftRun.objects.filter(pk=self.sh.pk).update(person=Person.objects.get(pin="1111"), rx=None)
        self.minutes(["AQ1126HP"] * 4, start=4)
        self.assertEqual(self.run_().mo, mo)

    # ---- stopped for the changeover, with nobody logged in
    def stopped(self, recipes_, start):
        m = type(self.m).objects.get(pk=self.m.pk)
        for i, r in enumerate(recipes_, start=start):
            engine.tick(m, {"ppm": 0, "count": 0, "recipe": r}, self.t + timedelta(minutes=i))

    def test_the_next_mo_takes_over_while_the_machine_is_stopped(self):
        """Barbara, Dec 28: AQ1251 was loaded with the machine down, and MO 317928 stayed on the kiosk."""
        a, b = self.order("317928-010", "MG4127", 24624), self.order("322066", "AQ1251", 3230)
        self.nobody(a)
        self.minutes(["AQ1293"] * 3)
        self.stopped(["AQ1293", "AQ1251"], 3)
        self.assertEqual(self.run_().mo, a)                      # one minute on it isn't enough
        self.stopped(["AQ1251"] * 2, 5)
        sh = self.run_()
        self.assertEqual((sh.mo, sh.mo_count, sh.state), (b, 0, "stopped"))
        self.assertEqual((self.made(a), MoRun.objects.get(shift=sh, mo=a.number).qty), (21, 21))
        self.minutes(["AQ1251"] * 3, start=7)
        self.assertEqual((self.run_().mo, self.made(b), self.made(a)), (b, 21, 21))

    def test_loaded_and_changed_back_leaves_nothing_behind(self):
        a, b = self.order("M1", "MG4127", 24624), self.order("M2", "AQ1251", 3230)
        self.nobody(a)
        self.minutes(["AQ1293"] * 3)
        self.stopped(["AQ1251"] * 3 + ["AQ1293"] * 3, 3)
        self.minutes(["AQ1293"] * 2, start=9)
        self.assertEqual((self.run_().mo, self.made(a), self.made(b)), (a, 35, 0))
        self.assertFalse(MoRun.objects.filter(mo="M2").exists())   # it made nothing here

    def test_a_stopped_machine_with_no_mo_is_left_alone(self):
        self.order("M1", "MG4127", 1000)
        self.nobody()
        self.stopped(["AQ1293"] * 4, 0)
        self.assertIsNone(self.run_().mo)

    # ---- the recipe changes
    def test_a_recipe_change_moves_to_the_next_mo_when_nobody_is_logged_in(self):
        a, b = self.order("M1", "AQ7000", 1000), self.order("M2", "MG4127", 1000)
        self.nobody(a)
        self.minutes(["AQ7000"] * 3 + ["AQ1293"] * 3)
        sh = self.run_()
        self.assertEqual(sh.mo, b)
        self.assertEqual((self.made(a), self.made(b), sh.mo_count), (21, 21, 21))
        r = MoRun.objects.get(shift=sh, mo="M1")
        self.assertEqual((r.qty, r.end_time), (21, self.t + timedelta(minutes=2)))

    def test_with_someone_logged_in_the_changeover_stays_theirs(self):
        a, b = self.order("M1", "AQ7000", 1000), self.order("M2", "MG4127", 1000)
        self.nobody(a)
        ShiftRun.objects.filter(pk=self.sh.pk).update(person=Person.objects.get(pin="1111"))
        self.minutes(["AQ7000"] * 3 + ["AQ1293"] * 3)
        sh = self.run_()
        self.assertEqual((sh.mo, sh.rx["held"], self.made(b)), (a, 21, 0))

    # ---- two MOs on one recipe
    def test_the_first_one_fills_before_the_next_gets_any(self):
        aq, mg = self.order("M1", "AQ1293-Particulate", 2000), self.order("M2", "MG4127", 8000)
        MO.objects.filter(pk=aq.pk).update(produced=993)
        self.nobody(aq)
        self.minutes(["AQ1293"])
        self.assertEqual((self.made(aq), self.made(mg), self.run_().mo), (1000, 0, aq))

    def test_at_the_ordered_quantity_the_rest_goes_to_the_next(self):
        aq, mg = self.order("M1", "AQ1293-Particulate", 2000), self.order("M2", "MG4127", 8000)
        MO.objects.filter(pk=aq.pk).update(produced=1990)
        self.nobody(aq)
        self.minutes(["AQ1293"] * 3)   # 21 made: 10 finish the first, 11 are the next one's
        sh = self.run_()
        self.assertEqual((self.made(aq), self.made(mg), sh.mo, sh.mo_count), (2000, 11, mg, 11))
        self.assertTrue(AuditLog.objects.filter(what__contains="assumed").exists())

    def test_with_nothing_next_the_order_keeps_counting(self):
        aq = self.order("M1", "AQ1293-Particulate", 2000)
        MO.objects.filter(pk=aq.pk).update(produced=1999)
        self.nobody(aq)
        self.minutes(["AQ1293"] * 2)
        self.assertEqual((self.made(aq), self.run_().mo), (2013, aq))

    def test_how_the_print_names_an_mo(self):
        mg = self.order("M1", "MG4127", 10)
        self.assertEqual([autolink.printed_for(mg, x) for x in ("MG4127 | 122326", "JOB 5 | MG4127 LOT 3", "MG4127HP", "MG4127-HP", "XMG4127", "")],
                         [2, 2, 0, 0, 0, 0])

    def test_the_label_has_no_letters_in_front_and_the_end_is_exact(self):
        def ok(text, part):
            return inkjet.prints(text, part)
        for text, part in (("3047", "MG3047"), ("1247C", "AQ1247C"), ("4062HP", "MG4062HP"), ("MG4062HP", "MG4062HP"), ("1247", "1AQ1247"),
                           ("JOB 3047 12/24", "MG3047"), ("1247c", "AQ1247C")):
            self.assertTrue(ok(text, part), (text, part))
        for text, part in (("1247", "AQ1247C"), ("1247C", "AQ1247"), ("4062", "MG4062HP"), ("4062HP", "MG4062"), ("1247 C", "AQ1247"), ("1247-C", "AQ1247"),
                           ("13047", "MG3047"), ("30471", "MG3047"), ("AQ4062", "MG4062"), ("", "MG3047"), ("3047", "")):
            self.assertFalse(ok(text, part), (text, part))

    def test_the_count_moves_to_the_order_with_the_same_ending(self):
        a, plain, c = self.order("M1", "AQ1293", 2000), self.order("M2", "AQ1247", 500), self.order("M3", "AQ1247C", 500)
        self.nobody(a)
        ShiftRun.objects.filter(pk=self.sh.pk).update(person=Person.objects.get(pin="1111"))
        with mock.patch("hmi.autolink._reading", return_value="1247C"):
            self.minutes([""] * 3)
        self.assertEqual(self.run_().rx["inkMo"], c.pk)
        self.assertNotEqual(self.run_().rx["inkMo"], plain.pk)

    def test_the_count_is_divided_when_the_inkjet_changed(self):
        aq, mg = self.order("M1", "AQ1293", 2000), self.order("M2", "MG4127", 8000)
        self.nobody(aq)
        with mock.patch("hmi.autolink._reading") as r:
            r.return_value = "AQ1293"
            self.minutes(["AQ1293"] * 2)
            r.return_value = "MG4127"
            self.minutes(["AQ1293"] * 3, start=2)
        sh = self.run_()
        self.assertEqual((sh.mo, self.made(aq), self.made(mg), sh.mo_start), (mg, 14, 21, self.t + timedelta(minutes=1)))

    def test_with_an_operator_it_is_held_for_the_next_mo(self):
        aq, mg = self.order("M1", "AQ1293", 2000), self.order("M2", "MG4127", 8000)
        self.nobody(aq)
        ShiftRun.objects.filter(pk=self.sh.pk).update(person=Person.objects.get(pin="1111"))
        with mock.patch("hmi.autolink._reading") as r:
            r.return_value = "AQ1293"
            self.minutes(["AQ1293"] * 2)
            r.return_value = "MG4127"
            self.minutes(["AQ1293"] * 4, start=2)
        sh = self.run_()
        self.assertEqual((sh.mo, sh.mo_count, sh.rx["held"], self.made(aq), self.made(mg)), (aq, 14, 28, 14, 0))
        self.assertEqual(engine.recipe_cut(sh), (self.t + timedelta(minutes=1), 28))

    def test_one_minute_on_the_other_print_does_not_count(self):
        aq, mg = self.order("M1", "AQ1293", 2000), self.order("M2", "MG4127", 8000)
        self.nobody(aq)
        for i, x in enumerate(("AQ1293", "MG4127", "AQ1293", "AQ1293")):
            with mock.patch("hmi.autolink._reading", return_value=x):
                self.minutes(["AQ1293"], start=i)
        self.assertEqual((self.run_().mo, self.made(aq), self.made(mg)), (aq, 28, 0))

    def test_the_inkjet_changed_after_the_tap_divides_at_finish(self):
        """Tap at minute 0, the inkjet changes after 3 more minutes: those are still the old MO's."""
        aq, mg = self.order("M1", "AQ1293", 2000), self.order("M2", "MG4127", 8000)
        self.nobody(None)
        sh = self.run_()
        MO.objects.filter(pk=aq.pk).update(produced=100)
        MoRun.objects.create(shift=sh, line=sh.line, mo="M1", item="AQ1293", qty=100, machine_qty=100, start_time=self.t - timedelta(minutes=20), end_time=self.t)
        sh.co = {"step": 3, "oldMo": aq.pk, "newMo": mg.pk, "inkjet": True, "oldRecipe": "AQ1293", "endAt": ms(self.t - timedelta(minutes=1)),
                 "start": ms(self.t), "ended": {"qty": 100}}
        sh.state = "changeover"
        sh.save()
        with mock.patch("hmi.autolink._reading") as r:
            r.return_value = "AQ1293"
            self.minutes(["AQ1293"] * 3)
            r.return_value = "MG4127"
            self.minutes(["AQ1293"] * 3, start=3)
        sh = self.run_()
        self.assertEqual(self.made(mg), 42)   # until Finish all of it sits on the new one
        co = sh.co
        changeover.settle_count(sh, co, mg, self.t + timedelta(minutes=6))
        self.assertEqual((self.made(aq), self.made(mg), co["made"]), (121, 21, 21))
        self.assertEqual(MoRun.objects.get(shift=sh, mo="M1").qty, 121)

    def test_the_inkjet_still_on_the_first_job_keeps_it_past_its_quantity(self):
        aq, mg = self.order("M1", "AQ1293", 10), self.order("M2", "MG4127", 8000)
        self.nobody(aq)
        with mock.patch("hmi.autolink._reading", return_value="AQ1293"):
            self.minutes(["AQ1293"] * 3)
        self.assertEqual((self.run_().mo, self.made(mg)), (aq, 0))

    # ---- corrected afterwards
    def test_a_linked_log_leaves_a_run_that_can_be_moved(self):
        """Nobody logged in: the log's run is on file when it closes, and part of it moves to the other MO by quantity."""
        aq, mg = self.order("M1", "AQ1293", 2000), self.order("M2", "MG4127", 8000)
        self.nobody()
        self.minutes(["AQ1293"] * 10)
        sh = self.run_()
        engine.close_log(sh, self.t + timedelta(minutes=9))
        run = MoRun.objects.get(shift=sh, mo="M1")
        self.assertEqual(run.qty, 70)
        lead = engine.Ctx(user=Person.objects.get(pin="9999"))
        self.client.post("/api/hmi/login", {"pin": "9999"}, content_type="application/json")
        self.assertContains(self.client.get(f"/supervisor/edit/morun/{run.pk}/"), "Move part of this run to another MO")
        r = engine.execute("runMove", {"id": run.pk, "mo": "M2", "qty": "28", "why": "changed over"}, lead)
        self.assertTrue(r["ok"], r)
        run.refresh_from_db()
        new = MoRun.objects.get(shift=sh, mo="M2")
        self.assertEqual((run.qty, new.qty, self.made(aq), self.made(mg)), (42, 28, 42, 28))
        self.assertEqual((run.end_time, new.start_time), (self.t + timedelta(minutes=5), self.t + timedelta(minutes=5)))
        at = localtime(self.t + timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M")   # and by time: 3 more minutes
        r = engine.execute("runMove", {"id": run.pk, "mo": "M2", "at": at}, lead)
        self.assertTrue(r["ok"], r)
        self.assertEqual((self.made(aq), self.made(mg)), (21, 49))
        self.assertFalse(engine.execute("runMove", {"id": run.pk, "mo": "M2", "qty": "21"}, lead)["ok"])   # all of it
        self.assertFalse(engine.execute("runMove", {"id": run.pk, "mo": "nope", "qty": "1"}, lead)["ok"])

    def test_an_error_never_stops_the_minute(self):
        self.order("M1", "MG4127", 1000)
        self.nobody()
        with mock.patch("hmi.autolink.scheduled", side_effect=RuntimeError("bad data")):
            self.minutes(["AQ1293"] * 3)
        self.assertEqual((self.run_().count, self.run_().mo), (21, None))
