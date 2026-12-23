"""The scheduled MO is linked to the machine by itself, only when the machine's recipe is that filter's
(hmi/autolink.py): with no MO, after a recipe change, and between two MOs on one recipe."""
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import TestCase

from hmi import recipes
from hmi.models import AuditLog, MoRun, ShiftRun
from plant.models import MO, FilterModel3D, Person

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

    def test_the_inkjet_job_decides_when_it_is_read(self):
        aq, mg = self.order("M1", "AQ1293-Particulate", 2000), self.order("M2", "MG4127", 8000)
        self.nobody(aq)
        jobs = {aq.pk: "aq job", mg.pk: "mg job"}
        with mock.patch("hmi.autolink._job", side_effect=lambda mo: jobs.get(mo.pk, "")), mock.patch("hmi.autolink._printing") as p:
            p.return_value = "aq job"
            self.minutes(["AQ1293"] * 2)
            p.return_value = "mg job"
            self.minutes(["AQ1293"] * 3, start=2)
        sh = self.run_()
        self.assertEqual((sh.mo, self.made(aq), self.made(mg)), (mg, 14, 21))

    def test_the_inkjet_still_on_the_first_job_keeps_it_past_its_quantity(self):
        aq, mg = self.order("M1", "AQ1293-Particulate", 10), self.order("M2", "MG4127", 8000)
        self.nobody(aq)
        jobs = {aq.pk: "aq job", mg.pk: "mg job"}
        with mock.patch("hmi.autolink._job", side_effect=lambda mo: jobs.get(mo.pk, "")), mock.patch("hmi.autolink._printing", return_value="aq job"):
            self.minutes(["AQ1293"] * 3)
        self.assertEqual((self.run_().mo, self.made(mg)), (aq, 0))

    def test_an_error_never_stops_the_minute(self):
        self.order("M1", "MG4127", 1000)
        self.nobody()
        with mock.patch("hmi.autolink.scheduled", side_effect=RuntimeError("bad data")):
            self.minutes(["AQ1293"] * 3)
        self.assertEqual((self.run_().count, self.run_().mo), (21, None))
