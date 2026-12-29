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
