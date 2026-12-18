"""Scrap by reason (hmi/scrapby.py): typed in the Machine operator log rows and on an MO run in the History builder,
kept with the run, and counted once: a run with its own breakdown replaces its QC checks' in the Quality totals."""
import json
from datetime import datetime, timedelta

from django.test import Client, TestCase
from django.utils import timezone

from hmi import engine, scrapby
from hmi.models import MoRun, QCCheck, ShiftRun
from plant.demo import seed_demo
from plant.models import MO, Machine, Person
from supervisor.models import HistoryEdit


def loc(t):
    return timezone.localtime(t).strftime("%Y-%m-%dT%H:%M")


class ScrapBy(TestCase):
    def setUp(self):
        seed_demo(reset=True)
        self.lead = engine.Ctx(user=Person.objects.get(pin="9999"))
        assert engine.execute("scrapReasonsSet", {"reasons": "Poor Glue/Adhesion\nSplices"}, self.lead)["ok"]
        m = Machine.objects.get(name="Salvatore")
        d = timezone.localdate() - timedelta(days=30)
        self.t0 = timezone.make_aware(datetime(d.year, d.month, d.day, 7, 0))
        self.sh = ShiftRun.objects.create(machine=m, line=m.name, shift_name="1st shift", start=self.t0, end=self.t0 + timedelta(hours=9),
                                          active=False, state="idle", count=3470, user_name="")
        MO.objects.create(number="999001", part="MG4062HP", qty=5000)

    def test_reasons_and_parsing(self):
        self.assertEqual(scrapby.reasons(), ["Poor Glue/Adhesion", "Splices", "Other"])
        p = {"scrapBy0": "40", "scrapBy1": "", "scrapBy2": "14"}
        self.assertEqual(scrapby.from_post(p.get, "scrapBy", "Row 1"), ({"Poor Glue/Adhesion": 40, "Other": 14}, 54))
        self.assertEqual(scrapby.from_post({}.get, "scrapBy", ""), (None, None))
        with self.assertRaises(engine.Need):
            scrapby.from_post({"scrapBy0": "2.5"}.get, "scrapBy", "Row 1")

    def test_operator_log_keeps_the_breakdown(self):
        r = engine.execute("histFill", {"id": self.sh.pk, "rows": [{"who": "", "from": "07:00", "to": "16:00", "mo": "999001", "qty": "3470",
                                                                  "scrapBy0": "40", "scrapBy1": "14", "scrapBy2": ""}]}, self.lead)
        self.assertTrue(r["ok"], r)
        run = MoRun.objects.get(shift=self.sh)
        self.assertEqual((run.scrap, run.scrap_by), (54, {"Poor Glue/Adhesion": 40, "Splices": 14}))

    def test_counted_once(self):
        run = MoRun.objects.create(shift=self.sh, line=self.sh.line, mo="999001", item="MG4062HP", qty=3000, scrap=10,
                                   start_time=self.t0, end_time=self.t0 + timedelta(hours=9))
        q = QCCheck.objects.create(shift=self.sh, line=self.sh.line, mo="999001", item="MG4062HP", by="x", t=self.t0 + timedelta(hours=1),
                                   passed=True, scrap=10, values={"scrapBy": {"Splices": 6}, "scrap": 10})
        self.assertEqual(scrapby.of_run(run), {"Splices": 6, "No reason given": 4})   # from its QC checks
        checks = QCCheck.objects.filter(pk=q.pk)
        self.assertEqual(dict(scrapby.total(checks, [])), {"Splices": 6, "No reason given": 4})
        run.scrap_by = {"Poor Glue/Adhesion": 7, "Splices": 3}   # corrected in the History builder: replaces its checks'
        self.assertEqual(dict(scrapby.total(checks, [run])), {"Poor Glue/Adhesion": 7, "Splices": 3})

    def test_correcting_a_run(self):
        run = MoRun.objects.create(shift=self.sh, line=self.sh.line, mo="999001", item="MG4062HP", qty=3000, scrap=0,
                                   start_time=self.t0, end_time=self.t0 + timedelta(hours=9))
        r = engine.execute("histEdit", {"kind": "morun", "id": run.pk, "mo": "999001", "item": "", "qty": "3000", "scrapBy0": "5", "scrapBy1": "2",
                                        "start": loc(run.start_time), "end": loc(run.end_time), "why": "paper log"}, self.lead)
        self.assertTrue(r["ok"], r)
        run.refresh_from_db()
        self.assertEqual((run.scrap, run.scrap_by), (7, {"Poor Glue/Adhesion": 5, "Splices": 2}))
        self.assertTrue(HistoryEdit.objects.filter(kind="morun", obj_id=run.pk, field="Scrap by reason").exists())

    def test_pages(self):
        c = Client()
        c.get("/quality/")
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        page = c.get(f"/supervisor/build/{self.sh.pk}/").content.decode()
        self.assertIn('name="scrapBy1_0"', page)
        self.assertIn(">Splices</th>", page)
        self.assertNotIn('name="scrap_0"', page)
        MoRun.objects.create(shift=self.sh, line=self.sh.line, mo="999001", item="MG4062HP", qty=3000, scrap=7, scrap_by={"Splices": 7},
                             start_time=self.t0, end_time=self.t0 + timedelta(hours=9))
        page = c.get(f"/supervisor/build/{self.sh.pk}/").content.decode()
        self.assertIn("7 scrap (Splices 7)", page)
        self.assertEqual(c.get("/quality/report/").status_code, 200)
