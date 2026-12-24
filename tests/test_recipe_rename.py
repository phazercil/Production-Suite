"""Supervisor › Recipe names: a wrong recipe name corrected in the logs."""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from hmi import engine
from hmi.models import AuditLog, PpmReading, ShiftRun
from plant.demo import seed_demo
from plant.models import MO, Machine, Person
from supervisor.models import HistoryEdit


class RenameRecipe(TestCase):
    def setUp(self):
        seed_demo()
        self.m, self.other = Machine.objects.get(name="Barbara"), Machine.objects.get(name="Salvatore")
        PpmReading.objects.all().delete()
        self.now = timezone.now().replace(second=0, microsecond=0)
        self.lead = engine.Ctx(user=Person.objects.get(pin="9999"))
        for m in (self.m, self.other):
            PpmReading.objects.bulk_create([PpmReading(machine=m, line=m.name, t=self.now - timedelta(minutes=30 - i), ppm=100, run=True, units=5,
                                                       recipe="AQ1239" if i < 20 else "AQ1293") for i in range(30)])

    def go(self, **kw):
        return engine.execute("recipeRename", {"line": "Barbara", "old": "AQ1239", "new": "AQ1293", "why": "typed wrong", **kw}, self.lead)

    def count(self, line, rx):
        return PpmReading.objects.filter(line=line, recipe=rx).count()

    def test_the_name_changes_on_that_line_only_and_the_old_one_is_kept(self):
        units = sum(PpmReading.objects.values_list("units", flat=True))
        r = self.go()
        self.assertTrue(r["ok"], r)
        self.assertEqual((self.count("Barbara", "AQ1239"), self.count("Barbara", "AQ1293"), self.count("Salvatore", "AQ1239")), (0, 30, 20))
        self.assertEqual(sum(PpmReading.objects.values_list("units", flat=True)), units)
        e = HistoryEdit.objects.get(kind="recipe")
        self.assertEqual((e.old, e.line, e.why), ("AQ1239", "Barbara", "typed wrong"))
        self.assertIn("20 minutes", e.new)
        self.assertTrue(AuditLog.objects.filter(what__contains="AQ1239 renamed to AQ1293").exists())

    def test_only_between_the_times_given(self):
        at = timezone.localtime(self.now - timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M")
        self.assertTrue(self.go(**{"from": at})["ok"])
        self.assertEqual(self.count("Barbara", "AQ1239"), 10)

    def test_what_it_refuses(self):
        for kw in ({"old": "NOPE"}, {"new": ""}, {"new": "AQ1239"}, {"line": "Nowhere"}):
            self.assertFalse(self.go(**kw)["ok"], kw)
        op = engine.Ctx(user=Person.objects.get(pin="1111"))
        self.assertFalse(engine.execute("recipeRename", {"line": "Barbara", "old": "AQ1239", "new": "AQ1293"}, op)["ok"])
        self.assertEqual(self.count("Barbara", "AQ1239"), 20)

    def test_filters_held_as_a_recipe_change_go_back_to_the_mo(self):
        sh = ShiftRun.objects.get(active=True, line="Barbara")
        mo = MO.objects.create(number="R1", part="AQ1293", qty=900, produced=100)
        ShiftRun.objects.filter(pk=sh.pk).update(mo=mo, mo_count=100, rx={"mo": mo.pk, "recipe": "AQ1239", "to": "AQ1293", "off": True, "held": 50, "changed": 1})
        r = self.go()
        self.assertTrue(r["ok"], r)
        sh.refresh_from_db()
        mo.refresh_from_db()
        self.assertEqual((sh.mo_count, mo.produced, sh.rx), (150, 150, {"mo": mo.pk, "recipe": "AQ1293"}))

    def test_the_page(self):
        self.client.post("/api/hmi/login", {"pin": "9999"}, content_type="application/json")
        self.assertContains(self.client.get("/supervisor/recipes/"), "AQ1239")
        r = self.client.post("/supervisor/recipes/", {"line": "Barbara", "old": "AQ1239", "new": "AQ1293"}, follow=True)
        self.assertContains(r, "now say AQ1293 instead of AQ1239")
