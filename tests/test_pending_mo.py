"""Scheduler › Create Pending MO: a placeholder until S2K sends the real MO overnight. When the import brings an MO for
the same part, the planner is asked to merge: what was made, the runs and the board slot move to the S2K MO."""
import json
from datetime import timedelta

from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from hmi import engine
from hmi.models import MoRun, Notice, QCCheck, ShiftRun
from plant.demo import seed_demo
from plant.models import MO, Machine, Person
from scheduler.models import Job


class PendingMoTests(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.lead = Person.objects.get(pin="9999")
        self.c = Client()
        self.c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        self.sal = Machine.objects.get(name="Salvatore")

    def post(self, **p):
        return self.c.post("/api/scheduler/mo/pending", json.dumps(p), content_type="application/json").json()

    def make(self):
        r = self.post(do="add", part="MG3686", qty=1500)
        self.assertTrue(r["ok"], r)
        return MO.objects.get(pk=r["id"])

    def test_create_numbers_it_and_shows_on_the_board(self):
        p = self.make()
        self.assertEqual((p.number, p.source, p.qty), ("PEND-1", "pending", 1500))
        self.assertEqual(self.make().number, "PEND-2")
        st = self.c.get("/api/scheduler/state?from=0&to=0").json()
        self.assertTrue(st["mos"][str(p.pk)]["pending"] if isinstance(st["mos"], dict) else next(m for m in st["mos"] if m["id"] == p.pk)["pending"])
        self.assertEqual(self.post(do="add", part="", qty=5)["ok"], False)

    def test_s2k_import_offers_the_match_and_tells_the_planner(self):
        p = self.make()
        engine.import_mos(engine.Ctx(user=self.lead), [{"mo": "309901", "item": "MG3686", "qty": 1400}, {"mo": "309902", "item": "MG4062", "qty": 50}])
        st = self.c.get("/api/scheduler/state?from=0&to=0").json()
        self.assertEqual([(x["number"], [m["number"] for m in x["mos"]]) for x in st["pending"]], [(p.number, ["309901"])])
        self.assertTrue(Notice.objects.filter(text__contains="merge Pending MO PEND-1").exists())

    def test_not_this_one(self):
        p = self.make()
        engine.import_mos(engine.Ctx(user=self.lead), [{"mo": "309901", "item": "MG3686", "qty": 1400}])
        mo = MO.objects.get(number="309901")
        self.assertTrue(self.post(do="skip", id=p.pk, mo=mo.pk)["ok"])
        self.assertEqual(self.c.get("/api/scheduler/state?from=0&to=0").json()["pending"], [])

    def test_merge_moves_what_was_made_and_the_board_slot(self):
        p = self.make()
        now = timezone.now()
        Job.objects.create(mo=p, op="s1", machine=self.sal, req_start=now)
        MO.objects.filter(pk=p.pk).update(line=self.sal, seq=1, produced=320, scrap=4)
        sh = ShiftRun.objects.create(machine=self.sal, line="Salvatore", shift_name="1st shift", start=now - timedelta(hours=1), active=True,
                                     state="running", mo=p, mo_start=now - timedelta(hours=1))
        MoRun.objects.create(shift=sh, line="Salvatore", mo=p.number, item=p.part, qty=100, start_time=now - timedelta(hours=2), end_time=now - timedelta(hours=1))
        QCCheck.objects.create(shift=sh, t=now, line="Salvatore", mo=p.number, item=p.part, by="x", passed=True)
        engine.import_mos(engine.Ctx(user=self.lead), [{"mo": "309901", "item": "MG3686", "qty": 1400}])
        mo = MO.objects.get(number="309901")
        r = self.post(do="merge", id=p.pk, mo=mo.pk)
        self.assertTrue(r["ok"], r)
        self.assertIn("PEND-1 is MO 309901 now", r["msg"])
        self.assertFalse(MO.objects.filter(pk=p.pk).exists())
        mo.refresh_from_db()
        sh.refresh_from_db()
        self.assertEqual((mo.produced, mo.scrap, mo.line, mo.seq), (320, 4, self.sal, 1))
        self.assertEqual(sh.mo, mo)
        self.assertEqual(Job.objects.get(op="s1", machine=self.sal, mo=mo).mo, mo)
        self.assertTrue(MoRun.objects.filter(mo="309901").exists())
        self.assertTrue(QCCheck.objects.filter(mo="309901").exists())
        self.assertEqual(self.c.get("/api/scheduler/state?from=0&to=0").json()["pending"], [])

    def test_merge_refuses_another_part(self):
        p = self.make()
        engine.import_mos(engine.Ctx(user=self.lead), [{"mo": "309902", "item": "MG4062", "qty": 50}])
        r = self.post(do="merge", id=p.pk, mo=MO.objects.get(number="309902").pk)
        self.assertFalse(r["ok"])
        self.assertIn("is for MG4062, not MG3686", r["error"])
