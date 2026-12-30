"""Nothing on the schedule: the operator runs by filter number; a supervisor assigns the real MO to it later."""
import json
from datetime import timedelta

from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from hmi import engine
from hmi.models import MoRun, QCCheck, ShiftRun
from plant.demo import seed_demo
from plant.models import MO, Machine, Person


class RunWithoutAnMO(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.sal = Machine.objects.get(name="Salvatore")
        MO.objects.filter(line=self.sal).update(line=None)   # nothing on Salvatore's schedule
        self.op = Person.objects.filter(role="operator", active=True).first()
        self.op.trained.add(self.sal)
        self.lead = Person.objects.get(pin="9999")
        self.safety = [True] * len(engine.config()["safety"])

    def cmd(self, c, p, who, line="Salvatore"):
        return engine.execute(c, p, engine.Ctx(user=who, line=line, t=timezone.now()))

    def start_nomo(self):
        r = self.cmd("startShift", {"line": "Salvatore", "part": "MG3686", "safety": self.safety}, self.op)
        self.assertTrue(r["ok"], r)
        sh = ShiftRun.objects.get(line="Salvatore", active=True)
        self.assertTrue(sh.mo.number.startswith("NOMO-SALVATORE-"))
        self.assertEqual((sh.mo.source, sh.mo.part), ("floor", "MG3686"))
        return sh

    def test_operator_runs_by_filter_number_when_nothing_is_scheduled(self):
        self.start_nomo()

    def test_not_when_mos_are_lined_up_unless_a_supervisor(self):
        bar = Machine.objects.get(name="Barbara")
        self.op.trained.add(bar)
        ShiftRun.objects.filter(line="Barbara", active=True).update(active=False)
        r = self.cmd("startShift", {"line": "Barbara", "part": "MG3045", "safety": self.safety}, self.op, "Barbara")
        self.assertFalse(r["ok"])
        self.assertIn("lined up", r["error"])

    def test_supervisor_assigns_the_mo_while_it_runs(self):
        sh = self.start_nomo()
        f = sh.mo
        MO.objects.filter(pk=f.pk).update(produced=120, scrap=4)
        QCCheck.objects.create(shift=sh, line="Salvatore", mo=f.number, item=f.part, by="x", t=timezone.now(), passed=True)
        real = MO.objects.get(number="306855")   # MG3686, the same filter
        before = real.produced
        self.assertFalse(self.cmd("floorAssign", {"id": f.pk, "mo": "306855"}, self.op)["ok"])   # a supervisor's job
        r = self.cmd("floorAssign", {"id": f.pk, "mo": "306855"}, self.lead)
        self.assertTrue(r["ok"], r)
        real.refresh_from_db()
        self.assertEqual((real.produced, real.scrap), (before + 120, 4))
        self.assertEqual(ShiftRun.objects.get(pk=sh.pk).mo_id, real.pk)   # the line runs the MO from now on
        self.assertEqual(QCCheck.objects.get(shift=sh).mo, "306855")
        f.refresh_from_db()
        self.assertEqual((f.status, f.produced), ("CLOSE", 0))

    def test_after_the_run_and_a_different_filter_needs_a_reason(self):
        sh = self.start_nomo()
        f = sh.mo
        MoRun.objects.create(shift=sh, line="Salvatore", mo=f.number, item=f.part, qty=50, start_time=timezone.now(), end_time=timezone.now())
        MO.objects.filter(pk=f.pk).update(produced=50, status="CLOSE")
        ShiftRun.objects.filter(pk=sh.pk).update(mo=None)
        r = self.cmd("floorAssign", {"id": f.pk, "mo": "306785"}, self.lead)   # MG3045: another filter
        self.assertFalse(r["ok"])
        self.assertIn("Say why", r["error"])
        r = self.cmd("floorAssign", {"id": f.pk, "mo": "306785", "why": "relabelled part"}, self.lead)
        self.assertTrue(r["ok"], r)
        run = MoRun.objects.get(shift=sh)
        self.assertEqual((run.mo, run.item), ("306785", "MG3045"))

    def test_supervisor_page(self):
        sh = self.start_nomo()
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        h = c.get("/supervisor/?tab=morun").content.decode()
        self.assertIn("Runs without an MO", h)
        self.assertIn(sh.mo.number, h)
        r = c.post("/supervisor/floor-assign", {"id": sh.mo.pk, "mo": "306855"})
        self.assertIn("msg=", r["Location"])
        self.assertEqual(ShiftRun.objects.get(pk=sh.pk).mo.number, "306855")

    def test_a_supervisor_clears_one_nobody_will_match(self):
        sh = self.start_nomo()
        f = sh.mo
        MO.objects.filter(pk=f.pk).update(produced=3)
        run = MoRun.objects.create(shift=sh, line="Salvatore", mo=f.number, item=f.part, qty=3, start_time=timezone.now(), end_time=timezone.now())
        r = self.cmd("floorClear", {"id": f.pk}, self.lead)
        self.assertIn("is running", r["error"])
        ShiftRun.objects.filter(pk=sh.pk).update(active=False, mo=None, active_machine=None)
        self.assertFalse(self.cmd("floorClear", {"id": f.pk}, self.op)["ok"])   # a supervisor's job
        self.assertTrue(self.cmd("floorClear", {"id": f.pk}, self.lead)["ok"])
        from supervisor.views import floor_runs
        self.assertNotIn(f.pk, [x["m"].pk for x in floor_runs()])
        self.assertTrue(MoRun.objects.filter(pk=run.pk, mo=f.number, qty=3).exists())   # the history stays
        self.assertFalse(self.cmd("floorClear", {"id": f.pk}, self.lead)["ok"])


class BesideInTheHistoryBuilder(TestCase):
    """Previous and Next on a shift log's page, by time, within what the list showed."""
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.c = Client()
        self.c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        t = timezone.now() - timedelta(days=5)
        ShiftRun.objects.all().delete()
        m = {n: Machine.objects.get(name=n) for n in ("Barbara", "Salvatore")}
        self.logs = [ShiftRun.objects.create(machine=m[n], line=n, shift_name="1st shift", start=t + timedelta(hours=10 * i),
                                             end=t + timedelta(hours=10 * i + 8), active=False, state="idle", count=5)
                     for i, n in enumerate(("Barbara", "Salvatore", "Barbara", "Barbara"))]

    def beside(self, x):
        r = self.c.get(f"/supervisor/build/{x.pk}/")
        return [getattr(r.context[k], "pk", None) for k in ("before", "after")]

    def test_by_time_and_within_the_filters(self):
        a, b, c, d = self.logs
        self.assertEqual(self.beside(b), [a.pk, c.pk])
        self.assertEqual((self.beside(a)[0], self.beside(d)[1]), (None, None))
        self.c.get("/supervisor/build/?line=Barbara&need=approve")
        self.assertEqual(self.beside(c), [a.pk, d.pk])
        ShiftRun.objects.filter(pk=c.pk).update(approved_at=timezone.now())   # off the list now, still between them
        self.assertEqual(self.beside(c), [a.pk, d.pk])
        self.assertEqual(self.beside(a), [None, d.pk])
        self.assertContains(self.c.get(f"/supervisor/build/{c.pk}/"), "/supervisor/build/?line=Barbara&amp;need=approve")
