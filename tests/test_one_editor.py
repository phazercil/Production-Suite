"""History builder › a log's page: the one place to check and correct a shift log. Everything on it can be changed
(details, MO runs, downtime, QC checks and scrap by reason, roll tags, changeovers), a stop, MO run, QC check or roll
tag the operator missed can be added by hand, and the log approved there. History tabs, Review & approve and the shift
report open records there."""
import json
from datetime import datetime, timedelta

from django.test import Client, TestCase
from django.utils import timezone

from hmi import engine
from hmi.models import Downtime, MoRun, QCCheck, RollTag, ShiftRun
from plant.demo import seed_demo
from plant.models import MO, Machine, Person, PlantSettings
from supervisor.models import HistoryEdit
from supervisor.views import _fields


def loc(dt):
    return timezone.localtime(dt).strftime("%Y-%m-%dT%H:%M")


class OneEditorTests(TestCase):
    def setUp(self):
        seed_demo(reset=True)
        self.lead = engine.Ctx(user=Person.objects.get(name="S. Lead"))
        m = Machine.objects.get(name="Salvatore")
        d = timezone.localdate() - timedelta(days=30)
        self.t0 = timezone.make_aware(datetime(d.year, d.month, d.day, 6, 0))
        self.sh = ShiftRun.objects.create(machine=m, line=m.name, shift_name="1st shift", start=self.t0, end=self.t0 + timedelta(hours=8),
                                          active=False, state="idle", count=900, user_name="J. Ortiz")
        MO.objects.create(number="999001", part="MG4062HP", qty=5000)

    def new(self, kind, **p):
        return engine.execute("histNew", {"kind": kind, "shift": self.sh.pk, **p}, self.lead)

    def test_a_missed_stop_is_added_and_kept_in_the_history(self):
        r = self.new("downtime", start=loc(self.t0 + timedelta(hours=1)), end=loc(self.t0 + timedelta(hours=1, minutes=25)),
                     reason="Jam or misfeed", why="from the paper log")
        self.assertTrue(r["ok"], r)
        d = Downtime.objects.get(pk=r["data"]["id"])
        self.assertEqual((d.shift_id, d.minutes, d.reason), (self.sh.pk, 25, "Jam or misfeed"))
        self.assertTrue(HistoryEdit.objects.filter(kind="downtime", obj_id=d.pk, field="Added", why="from the paper log").exists())
        self.sh.refresh_from_db()
        self.assertEqual(self.sh.down_mins, 25)          # the log's downtime follows
        # outside the log's time: refused, in plain words
        r = self.new("downtime", start=loc(self.t0 - timedelta(hours=3)), end=loc(self.t0 - timedelta(hours=2)))
        self.assertFalse(r["ok"])
        self.assertIn("inside this log", r["error"])
        self.assertFalse(engine.execute("histNew", {"kind": "log", "shift": self.sh.pk}, self.lead)["ok"])
        self.assertFalse(engine.execute("histNew", {"kind": "downtime", "shift": self.sh.pk}, engine.Ctx(user=Person.objects.get(name="J. Ortiz")))["ok"])

    def test_an_mo_run_takes_its_part_from_the_mo(self):
        self.assertFalse(self.new("morun", start=loc(self.t0), end=loc(self.t0 + timedelta(hours=8)))["ok"])   # no MO
        r = self.new("morun", mo="999001", qty="850", scrap="12", start=loc(self.t0), end=loc(self.t0 + timedelta(hours=8)))
        self.assertTrue(r["ok"], r)
        x = MoRun.objects.get(pk=r["data"]["id"])
        self.assertEqual((x.mo, x.item, x.qty, x.scrap), ("999001", "MG4062HP", 850, 12))
        r = engine.execute("histEdit", {"kind": "morun", "id": x.pk, "mo": "999001", "item": "", "qty": "900", "scrap": "10",
                                        "start": loc(x.start_time), "end": loc(x.end_time), "why": "recount"}, self.lead)
        self.assertTrue(r["ok"], r)
        x.refresh_from_db()
        self.assertEqual((x.qty, x.item), (900, "MG4062HP"))
        r = self.new("morun", mo="999001", qty="850", start=loc(self.t0 + timedelta(hours=1)), end=loc(self.t0 + timedelta(hours=2)))
        self.assertIn("already has MO run 999001", r["error"])   # the same time twice would count twice

    def test_roll_tags_are_added_and_corrected(self):
        self.assertFalse(self.new("roll", t=loc(self.t0 + timedelta(minutes=5)))["ok"])   # the roll number is needed
        r = self.new("roll", roll="R-1001", material="Synthetic 2", lot="L77", feet="1200", t=loc(self.t0 + timedelta(minutes=5)))
        self.assertTrue(r["ok"], r)
        x = RollTag.objects.get(pk=r["data"]["id"])
        r = engine.execute("histEdit", {"kind": "roll", "id": x.pk, "roll": "R-1001", "material": "Synthetic 2", "lot": "L78", "feet": "1100",
                                        "mo": "999001", "by": "J. Ortiz", "t": loc(x.t), "off_t": loc(self.t0 + timedelta(hours=3))}, self.lead)
        self.assertTrue(r["ok"], r)
        x.refresh_from_db()
        self.assertEqual((x.lot, x.feet, x.mo), ("L78", 1100, "999001"))
        self.assertIsNotNone(x.off_t)
        self.assertTrue(HistoryEdit.objects.filter(kind="roll", obj_id=x.pk, field="Lot", old="L77", new="L78").exists())
        bad = engine.execute("histEdit", {"kind": "roll", "id": x.pk, "roll": "R-1001", "t": loc(x.t), "off_t": loc(self.t0 - timedelta(hours=1))}, self.lead)
        self.assertFalse(bad["ok"])

    def test_qc_check_scrap_by_reason(self):
        ps = PlantSettings.load()
        ps.config["scrapReasons"] = ["Glue skip", "Bad pleats"]
        ps.save()
        form = _fields("qc", QCCheck(shift=self.sh, line=self.sh.line, mo="999001", item="MG4062HP", by="", t=self.t0 + timedelta(hours=2), passed=True))
        p = {f["name"]: (f["options"][0][0] if f["type"] == "select" else "1" if f["type"] == "number" else f["value"]) for f in form}
        self.assertIn("scrapBy0", p)                                    # one box per reason instead of one scrap box
        self.assertNotIn("scrap", p)
        p.update(by="J. Ortiz", scrapBy0="3", scrapBy1="2")
        r = self.new("qc", **p)
        self.assertTrue(r["ok"], r)
        q = QCCheck.objects.get(pk=r["data"]["id"])
        self.assertEqual((q.scrap, q.values["scrapBy"]), (5, {"Glue skip": 3, "Bad pleats": 2}))
        p.update(scrapBy0="1", scrapBy1="2", t=loc(q.t))
        self.assertTrue(engine.execute("histEdit", {"kind": "qc", "id": q.pk, **p}, self.lead)["ok"])
        q.refresh_from_db()
        self.assertEqual(q.scrap, 3)
        self.assertTrue(HistoryEdit.objects.filter(kind="qc", obj_id=q.pk, field="Scrap by reason").exists())

    def test_the_operators_counter_at_end_shift(self):
        p = {f["name"]: f["value"] for f in _fields("log", self.sh)}
        p.update(kind="log", id=self.sh.pk, op_counter="123456")
        self.assertTrue(engine.execute("histEdit", p, self.lead)["ok"])
        self.sh.refresh_from_db()
        self.assertEqual(self.sh.op_counter, 123456)

    def test_one_page_and_everything_points_at_it(self):
        c = Client(enforce_csrf_checks=True)
        c.get("/supervisor/")
        c.post("/api/hmi/login", json.dumps({"pin": "4444", "perm": "section.supervisor"}), content_type="application/json",
               HTTP_X_CSRFTOKEN=c.cookies["csrftoken"].value)
        tok = c.cookies["csrftoken"].value
        d = Downtime.objects.create(shift=self.sh, line=self.sh.line, start_time=self.t0 + timedelta(hours=2),
                                    end_time=self.t0 + timedelta(hours=2, minutes=10), minutes=10)
        page = c.get(f"/supervisor/build/{self.sh.pk}/")
        for text in ("MO runs and counts", "QC checks and scrap", "Roll tags", "Changeovers", f'id="rec-downtime-{d.pk}"', "+ Add a stop",
                     "Approve this log", "Machine operator log"):
            self.assertContains(page, text)
        # saved on the page: back to it, at that stop
        r = c.post(f"/supervisor/edit/downtime/{d.pk}/", {"csrfmiddlewaretoken": tok, "action": "save", "back": f"/supervisor/build/{self.sh.pk}/#rec-downtime-{d.pk}",
                                                          "start": loc(d.start_time), "end": loc(d.end_time), "reason": "Glue system", "notes": "", "mo": ""})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r["Location"].startswith(f"/supervisor/build/{self.sh.pk}/?msg="))
        self.assertTrue(r["Location"].endswith(f"#rec-downtime-{d.pk}"))
        d.refresh_from_db()
        self.assertEqual(d.reason, "Glue system")
        # a refusal comes back to the page as an error
        r = c.post(f"/supervisor/edit/downtime/{d.pk}/", {"csrfmiddlewaretoken": tok, "action": "delete", "back": f"/supervisor/build/{self.sh.pk}/"})
        self.assertIn("err=", r["Location"])
        # added from the page
        r = c.post(f"/supervisor/build/{self.sh.pk}/add/roll", {"csrfmiddlewaretoken": tok, "roll": "R-9", "t": loc(self.t0 + timedelta(hours=1))})
        self.assertIn("#rec-roll-", r["Location"])
        self.assertTrue(RollTag.objects.filter(shift=self.sh, roll="R-9").exists())
        # approved from the page, and taken back
        c.post(f"/supervisor/build/{self.sh.pk}/approve", {"csrfmiddlewaretoken": tok})
        self.sh.refresh_from_db()
        self.assertTrue(self.sh.approved_at)
        self.assertContains(c.get(f"/supervisor/build/{self.sh.pk}/"), "Take approval back")
        # the builder lists every log, and those waiting for approval
        self.assertContains(c.get(f"/supervisor/build/?from={self.t0.date().isoformat()}"), f"/supervisor/build/{self.sh.pk}/")
        self.assertNotContains(c.get(f"/supervisor/build/?from={self.t0.date().isoformat()}&need=approve"), f"/supervisor/build/{self.sh.pk}/\"")
        # Review & approve and the tabs open the builder; the tick-and-change bars are gone
        frm = f"&from={self.t0.date().isoformat()}"
        self.assertContains(c.get("/supervisor/?tab=review&result=all" + frm), f"/supervisor/build/{self.sh.pk}/")
        down = c.get("/supervisor/?tab=down" + frm)
        self.assertContains(down, f"/supervisor/build/{self.sh.pk}/#rec-downtime-{d.pk}")
        self.assertNotContains(down, 'id="dbatch"')
        self.assertNotContains(c.get("/supervisor/?tab=logs" + frm), 'id="dbatch"')


class NotScheduledTests(TestCase):
    """A machine shut down for a whole shift (no orders, no people): its log is marked not scheduled to run after the
    fact, so its time is planned time and not downtime, and it can be taken back."""
    def setUp(self):
        from hmi.models import PpmReading
        seed_demo(reset=True)
        self.lead = engine.Ctx(user=Person.objects.get(name="S. Lead"))
        m = Machine.objects.get(name="Salvatore")
        d = timezone.localdate() - timedelta(days=21)
        while d.weekday() > 4:   # a weekday, when the demo plant's shifts run
            d -= timedelta(days=1)
        t0 = timezone.make_aware(datetime(d.year, d.month, d.day, 6, 0))
        self.sh = ShiftRun.objects.create(machine=m, line=m.name, shift_name="1st shift", start=t0, end=t0 + timedelta(hours=8), active=False, state="idle")
        PpmReading.objects.bulk_create([PpmReading(machine=m, line=m.name, shift=self.sh, t=t0 + timedelta(minutes=i + 1), ppm=0, units=0, run=False)
                                        for i in range(480)])
        Downtime.objects.create(shift=self.sh, line=m.name, start_time=t0, end_time=t0 + timedelta(hours=8), minutes=480)

    def test_marked_and_taken_back(self):
        from hmi.models import PpmReading
        from plant.models import ExtraBreak
        from reports import engine as rep

        def planned_minutes(*a):
            rep._windows_cache.clear()   # (a report starts with it empty)
            return rep.planned_minutes(*a)
        sh = self.sh
        before = planned_minutes(sh.line, sh.start, sh.end)
        self.assertGreater(before, 0)
        r = engine.execute("logNotScheduled", {"id": sh.pk, "reason": "No orders", "why": "line idle all day"}, self.lead)
        self.assertTrue(r["ok"], r)
        self.assertIn("1 stop", r["msg"])
        self.assertFalse(Downtime.objects.filter(shift=sh).exists())                    # not downtime any more
        self.assertTrue(HistoryEdit.objects.filter(kind="downtime", field="Deleted", why__startswith="not scheduled to run").exists())
        self.assertFalse(PpmReading.objects.filter(shift=sh, planned=False).exists())   # every minute is planned time
        self.assertEqual(engine.shift_stats(sh)["mins"], 0)
        sh.refresh_from_db()
        self.assertEqual((sh.uptime, sh.down_mins), (None, 0))                            # shown as —, not 0% or 100%
        self.assertEqual(planned_minutes(sh.line, sh.start, sh.end), 0)                    # reports and OEE leave it out
        self.assertEqual(ExtraBreak.objects.get().label, "Not scheduled to run: No orders")
        self.assertFalse(engine.execute("logNotScheduled", {"id": sh.pk}, self.lead)["ok"])   # already marked
        # taken back: scheduled time again (the removed stops don't come back)
        self.assertTrue(engine.execute("logScheduled", {"id": sh.pk}, self.lead)["ok"])
        self.assertFalse(ExtraBreak.objects.exists())
        self.assertEqual(planned_minutes(sh.line, sh.start, sh.end), before)
        self.assertTrue(PpmReading.objects.filter(shift=sh, planned=False).exists())

    def test_refusals(self):
        op = engine.Ctx(user=Person.objects.get(name="J. Ortiz"))
        self.assertFalse(engine.execute("logNotScheduled", {"id": self.sh.pk}, op)["ok"])     # needs Correct history
        running = ShiftRun.objects.filter(active=True).first()
        r = engine.execute("logNotScheduled", {"id": running.pk}, self.lead)
        self.assertFalse(r["ok"])
        self.assertIn("still running", r["error"])


class CorrectedCountTests(TestCase):
    """Correcting a log's Units: the minute readings the reports add up follow it, keeping their shape."""
    def setUp(self):
        from hmi.models import PpmReading
        seed_demo(reset=True)
        self.lead = engine.Ctx(user=Person.objects.get(name="S. Lead"))
        m = Machine.objects.get(name="Salvatore")
        d = timezone.localdate() - timedelta(days=20)
        self.t0 = timezone.make_aware(datetime(d.year, d.month, d.day, 6, 0))
        self.sh = ShiftRun.objects.create(machine=m, line=m.name, shift_name="1st shift", start=self.t0, end=self.t0 + timedelta(hours=2),
                                          active=False, state="idle", count=1_000_000)
        PpmReading.objects.bulk_create([PpmReading(machine=m, line=m.name, shift=self.sh, t=self.t0 + timedelta(minutes=i + 1), ppm=200,
                                                   units=(999_970 if i == 0 else 1) if i < 31 else 0, run=True) for i in range(120)])

    def total(self):
        from django.db.models import Sum

        from hmi.models import PpmReading
        return PpmReading.objects.filter(shift=self.sh).aggregate(n=Sum("units"))["n"] or 0

    def save(self, count):
        p = {f["name"]: f["value"] for f in _fields("log", self.sh)}
        p.update(kind="log", id=self.sh.pk, count=str(count), why="lifetime counter read as made")
        r = engine.execute("histEdit", p, self.lead)
        self.assertTrue(r["ok"], r)
        self.sh.refresh_from_db()

    def test_the_readings_follow_the_corrected_count(self):
        from hmi.models import PpmReading
        self.assertEqual(self.total(), 1_000_000)
        self.save(500)
        self.assertEqual(self.total(), 500)                                   # exact, shape kept
        self.assertTrue(HistoryEdit.objects.filter(kind="log", obj_id=self.sh.pk, field="Minute readings' total (reports)", old="1000000", new="500").exists())
        self.save(0)
        self.assertEqual(self.total(), 0)
        self.assertFalse(PpmReading.objects.filter(shift=self.sh, units__gt=0).exists())
        from reports import engine as rep
        rep._windows_cache.clear()
        tot, _ = rep.summarize({"level": "line", "line": "Salvatore"}, self.sh.start, self.sh.end, 10, with_rows=False)
        self.assertEqual(tot["units"], 0)                                     # the report shows the corrected count

    def test_logs_corrected_before_are_fixed_by_the_migration(self):
        import importlib

        from django.apps import apps
        mig = importlib.import_module("supervisor.migrations.0004_match_corrected_counts")
        ShiftRun.objects.filter(pk=self.sh.pk).update(count=0)                # corrected before the readings followed
        HistoryEdit.objects.create(t=timezone.now(), by="x", kind="log", obj_id=self.sh.pk, line="Salvatore", field="Units", old="1000000", new="0")
        mig.match(apps, None)
        self.assertEqual(self.total(), 0)


class CorrectionsFollowThroughTests(TestCase):
    """Everything in unison: a correction in the History builder shows in the reports, the MO and the log."""
    def setUp(self):
        from hmi.models import PpmReading
        seed_demo(reset=True)
        self.lead = engine.Ctx(user=Person.objects.get(name="S. Lead"))
        self.m = Machine.objects.get(name="Salvatore")
        d = timezone.localdate() - timedelta(days=20)
        self.t0 = timezone.make_aware(datetime(d.year, d.month, d.day, 6, 0))
        self.sh = ShiftRun.objects.create(machine=self.m, line=self.m.name, shift_name="1st shift", start=self.t0, end=self.t0 + timedelta(hours=2),
                                          active=False, state="idle", count=1200)
        PpmReading.objects.bulk_create([PpmReading(machine=self.m, line=self.m.name, shift=self.sh, t=self.t0 + timedelta(minutes=i + 1), ppm=200,
                                                   units=10, run=True) for i in range(120)])
        self.mo = MO.objects.create(number="888001", part="MG4062HP", qty=5000, produced=1200, scrap=20)
        self.run = MoRun.objects.create(shift=self.sh, line=self.m.name, mo="888001", item="MG4062HP", qty=1200, scrap=20,
                                        start_time=self.t0, end_time=self.t0 + timedelta(hours=2))

    def ok(self, name, p):
        r = engine.execute(name, p, self.lead)
        self.assertTrue(r["ok"], r)

    def units(self, a=None, b=None):
        from django.db.models import Sum

        from hmi.models import PpmReading
        qs = PpmReading.objects.filter(shift=self.sh)
        return qs.aggregate(n=Sum("units"))["n"] or 0

    def test_mo_run_qty_and_scrap(self):
        p = {f["name"]: f["value"] for f in _fields("morun", self.run)}
        p.update(kind="morun", id=self.run.pk, qty="1000", scrap="50")
        self.ok("histEdit", p)
        self.mo.refresh_from_db()
        self.sh.refresh_from_db()
        self.assertEqual((self.mo.produced, self.mo.scrap), (1000, 50))   # the MO follows
        self.assertEqual((self.units(), self.sh.count), (1000, 1000))      # the reports and the log follow

    def test_qc_scrap(self):
        q = QCCheck.objects.create(shift=self.sh, line=self.m.name, mo="888001", item="MG4062HP", by="x", t=self.t0 + timedelta(minutes=30),
                                   passed=True, scrap=5)
        p = {f["name"]: (f["options"][0][0] if f["type"] == "select" else "1" if f["type"] == "number" else f["value"]) for f in _fields("qc", q)}
        p.update(kind="qc", id=q.pk, scrap="12")
        self.ok("histEdit", p)
        self.mo.refresh_from_db()
        self.run.refresh_from_db()
        self.assertEqual((self.mo.scrap, self.run.scrap), (27, 27))         # +7 on the MO and its run (the reports' scrap)
        self.ok("histDelete", {"kind": "qc", "id": q.pk, "sure": "1"})
        self.mo.refresh_from_db()
        self.run.refresh_from_db()
        self.assertEqual((self.mo.scrap, self.run.scrap), (15, 15))

    def test_downtime_minutes_follow(self):
        from hmi.models import PpmReading
        a = self.t0 + timedelta(minutes=10)
        r = engine.execute("histNew", {"kind": "downtime", "shift": self.sh.pk, "start": loc(a), "end": loc(a + timedelta(minutes=20))}, self.lead)
        self.assertTrue(r["ok"], r)
        self.assertEqual(PpmReading.objects.filter(shift=self.sh, run=False).count(), 20)   # stopped in the reports
        d = Downtime.objects.get(pk=r["data"]["id"])
        p = {f["name"]: f["value"] for f in _fields("downtime", d)}
        p.update(kind="downtime", id=d.pk, end=loc(a + timedelta(minutes=5)))
        self.ok("histEdit", p)
        self.assertEqual(PpmReading.objects.filter(shift=self.sh, run=False).count(), 5)    # shortened: the rest runs
        self.ok("histDelete", {"kind": "downtime", "id": d.pk, "sure": "1"})
        self.assertEqual(PpmReading.objects.filter(shift=self.sh, run=False).count(), 0)
