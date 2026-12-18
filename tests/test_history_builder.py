"""Supervisor › History builder: operators and parts filled in from the paper log for time recorded with nobody logged
in (split at hand-overs), and logs added by hand for time with no record."""
import json
from datetime import datetime, timedelta

from django.test import Client, TestCase
from django.utils import timezone

from hmi import engine
from hmi.models import Downtime, MoRun, PpmReading, QCCheck, ShiftRun
from plant.demo import seed_demo
from plant.models import MO, Machine, Person
from supervisor.build import to_fill
from supervisor.models import HistoryEdit


class HistoryBuilderTests(TestCase):
    def setUp(self):
        seed_demo(reset=True)
        self.lead = engine.Ctx(user=Person.objects.get(name="S. Lead"))
        self.op = engine.Ctx(user=Person.objects.get(name="J. Ortiz"))
        self.m = Machine.objects.get(name="Salvatore")
        d = timezone.localdate() - timedelta(days=40)
        self.day = d
        self.t0 = timezone.make_aware(datetime(d.year, d.month, d.day, 6, 0))
        self.t1 = self.t0 + timedelta(hours=8)
        self.sh = ShiftRun.objects.create(machine=self.m, line=self.m.name, shift_name="1st shift", start=self.t0, end=self.t1, active=False,
                                          state="idle", count=480 * 3)
        PpmReading.objects.bulk_create([PpmReading(machine=self.m, line=self.m.name, shift=self.sh, t=self.t0 + timedelta(minutes=i + 1), ppm=180,
                                                   units=3, run=True) for i in range(480)])
        self.down = Downtime.objects.create(shift=self.sh, line=self.m.name, start_time=self.t0 + timedelta(hours=3, minutes=50),
                                            end_time=self.t0 + timedelta(hours=4, minutes=20), minutes=30, reason="Jam")
        self.qc = QCCheck.objects.create(shift=self.sh, t=self.t0 + timedelta(hours=6), line=self.m.name, item="MG4062HP", by="?", passed=True)
        self.mo = MO.objects.create(number="999001", part="MG4062HP", qty=5000)

    def fill(self, rows, ctx=None, **kw):
        return engine.execute("histFill", {"id": self.sh.pk, "rows": rows, **kw}, ctx or self.lead)

    def test_operators_cannot_fill(self):
        self.assertFalse(self.fill([{"who": "J. Ortiz", "from": "06:00", "to": "14:00"}], self.op)["ok"])

    def test_listed_until_filled(self):
        self.assertIn(self.sh.pk, [x.pk for x in to_fill(self.m.name)])
        r = self.fill([{"who": "J. Ortiz", "from": "06:00", "to": "14:00", "mo": "999001"}], why="paper log")
        self.assertTrue(r["ok"], r)
        self.sh.refresh_from_db()
        self.assertEqual((self.sh.user_name, self.sh.person.name, self.sh.count), ("J. Ortiz", "J. Ortiz", 1440))
        run = MoRun.objects.get(shift=self.sh)
        self.assertEqual((run.mo, run.item, run.qty), ("999001", "MG4062HP", 1440))   # part from the MO, qty from the machine
        self.assertTrue(HistoryEdit.objects.filter(kind="log", obj_id=self.sh.pk, field="Operator", new="J. Ortiz", why="paper log").exists())
        self.assertTrue(HistoryEdit.objects.filter(kind="morun", obj_id=run.pk).exists())
        self.assertNotIn(self.sh.pk, [x.pk for x in to_fill(self.m.name)])
        self.assertEqual(MO.objects.get(number="999001").produced, 0)   # order progress isn't touched

    def test_split_at_hand_over(self):
        r = self.fill([{"who": "J. Ortiz", "from": "06:00", "to": "10:00", "mo": "999001"},
                       {"who": "M. Lee", "from": "10:00", "to": "14:00", "item": "cf1234", "qty": "500", "scrap": "4"}])
        self.assertTrue(r["ok"], r)
        a, b = (ShiftRun.objects.get(pk=i) for i in r["data"]["ids"])
        self.assertEqual((a.user_name, a.start, a.end, a.count), ("J. Ortiz", self.t0, self.t0 + timedelta(hours=4), 720))
        self.assertEqual((b.user_name, b.start, b.end, b.count, b.shift_name), ("M. Lee", self.t0 + timedelta(hours=4), self.t1, 720, "1st shift"))
        self.assertEqual((PpmReading.objects.filter(shift=a).count(), PpmReading.objects.filter(shift=b).count()), (240, 240))
        self.down.refresh_from_db()   # the stop over the hand-over is split between them
        self.assertEqual((self.down.shift_id, self.down.minutes), (a.pk, 10))
        self.assertEqual(Downtime.objects.get(shift=b).minutes, 20)
        self.qc.refresh_from_db()
        self.assertEqual(self.qc.shift_id, b.pk)
        self.assertEqual(a.down_mins, 10)
        lee = MoRun.objects.get(shift=b)
        self.assertEqual((lee.item, lee.qty, lee.scrap), ("CF1234", 500, 4))
        self.assertEqual(MoRun.objects.get(shift=a).qty, 720)

    def test_refusals(self):
        self.assertFalse(self.fill([])["ok"])
        r = self.fill([{"who": "J. Ortiz", "from": "06:00", "to": "11:00"}, {"who": "M. Lee", "from": "10:00", "to": "14:00"}])
        self.assertIn("overlap", r["error"])
        self.assertIn("outside", self.fill([{"who": "J. Ortiz", "from": "05:00", "to": "14:00"}])["error"])
        self.assertTrue(self.fill([{"who": "J. Ortiz", "from": "05:50", "to": "14:10"}])["ok"])   # rounded paper times
        self.assertIn("MO or the part", engine.execute("histFill", {"id": self.sh.pk, "rows": [{"who": "x", "from": "06:00", "to": "07:00",
                                                                                                "qty": "5"}]}, self.lead)["error"])
        live = ShiftRun.objects.filter(active=True).first()
        self.assertFalse(engine.execute("histFill", {"id": live.pk, "rows": [{"who": "x", "from": "06:00", "to": "07:00"}]}, self.lead)["ok"])

    def test_add_by_hand(self):
        day = (self.day + timedelta(days=1)).isoformat()
        rows = [{"who": "J. Ortiz", "from": "22:00", "to": "02:00", "mo": "999001", "qty": "400"},
                {"who": "M. Lee", "from": "02:00", "to": "06:00", "mo": "999001", "qty": "350"}]
        r = engine.execute("histAdd", {"machine": "Salvatore", "day": day, "start": "22:00", "end": "06:00", "shift_name": "3rd shift",
                                       "rows": rows, "why": "feed down"}, self.lead)
        self.assertTrue(r["ok"], r)
        a, b = (ShiftRun.objects.get(pk=i) for i in r["data"]["ids"])
        self.assertEqual((a.user_name, a.count, b.user_name, b.count), ("J. Ortiz", 400, "M. Lee", 350))
        self.assertEqual((b.end - a.start), timedelta(hours=8))   # over midnight
        self.assertFalse(a.active or b.active)
        self.assertEqual(MoRun.objects.filter(shift__in=[a, b]).count(), 2)
        again = engine.execute("histAdd", {"machine": "Salvatore", "day": day, "start": "23:00", "end": "01:00", "rows": rows[:1]}, self.lead)
        self.assertIn("already has a log", again["error"])
        clash = engine.execute("histAdd", {"machine": "Salvatore", "day": self.day.isoformat(), "start": "07:00", "end": "08:00",
                                           "rows": [{"who": "x", "from": "07:00", "to": "08:00"}]}, self.lead)
        self.assertIn("already has a log", clash["error"])

    def test_pages(self):
        c = Client(enforce_csrf_checks=True)
        c.get("/supervisor/")
        c.post("/api/hmi/login", json.dumps({"pin": "4444", "perm": "section.supervisor"}), content_type="application/json",
               HTTP_X_CSRFTOKEN=c.cookies["csrftoken"].value)
        idle = ShiftRun.objects.create(machine=self.m, line=self.m.name, shift_name="No shift", start=self.t1, end=self.t1 + timedelta(hours=8),
                                       active=False, state="idle", count=0)   # the night between shifts: nobody on, nothing made
        r = c.get(f"/supervisor/build/?from={self.day.isoformat()}")
        self.assertContains(r, f"/supervisor/build/{self.sh.pk}/")
        self.assertNotContains(r, f"/supervisor/build/{idle.pk}/")
        self.assertContains(c.get(f"/supervisor/build/?from={self.day.isoformat()}&empty=1"), f"/supervisor/build/{idle.pk}/")
        page = c.get(f"/supervisor/build/{self.sh.pk}/")
        self.assertContains(page, "What the machine recorded")
        self.assertContains(page, 'name="who_0"')
        tok = c.cookies["csrftoken"].value
        r = c.post(f"/supervisor/build/{self.sh.pk}/", {"csrfmiddlewaretoken": tok, "who_0": "K. Patel", "from_0": "06:00", "to_0": "14:00",
                                                        "mo_0": "999001", "why": "paper"})
        self.assertEqual(r.status_code, 302)
        self.sh.refresh_from_db()
        self.assertEqual(self.sh.user_name, "K. Patel")
        r = c.post(f"/supervisor/build/{self.sh.pk}/", {"csrfmiddlewaretoken": tok, "who_0": "x", "from_0": "06:00", "to_0": "14:00", "mo_0": "999001"})
        self.assertContains(r, "already has MO run")   # shown on the page
        self.assertContains(r, "This log already has its MO runs")   # one place to enter them: corrected under MO runs and counts
        self.assertNotContains(r, "+ Add an MO run")
        self.assertContains(c.get("/supervisor/build/new/"), "Add a log by hand")
        self.assertContains(c.get(f"/supervisor/log/{self.sh.pk}/"), "Check and correct")
        self.assertContains(c.get("/supervisor/?tab=logs"), "History builder")


class RowsByRecipe(HistoryBuilderTests):
    """The paper-log rows start as one per recipe the machine had loaded; Split divides a recipe's time between two
    parts by the first part's quantity."""
    def setUp(self):
        super().setUp()
        PpmReading.objects.filter(shift=self.sh, t__lte=self.t0 + timedelta(hours=3)).update(recipe="RX-A")   # 540 made
        PpmReading.objects.filter(shift=self.sh, t__gt=self.t0 + timedelta(hours=3)).update(recipe="MG4062HP")   # 900 made
        PpmReading.objects.filter(shift=self.sh, t=self.t0 + timedelta(hours=5)).update(recipe="")   # a gap carries on

    def test_rows_start_by_recipe(self):
        from supervisor.build import recipe_rows
        self.sh.mo = self.mo
        rows = recipe_rows(self.sh)
        self.assertEqual([(r["from"], r["to"], r["recipe"], r["item"], r["mo"], r["qty"]) for r in rows],
                         [("06:00", "09:00", "RX-A", "", "", 540), ("09:00", "14:00", "MG4062HP", "MG4062HP", "999001", 900)])
        PpmReading.objects.filter(shift=self.sh).update(recipe="")
        self.assertEqual(recipe_rows(self.sh), [])   # no recipe from the machine: the one row for the whole log

    def test_split_by_quantity(self):
        from supervisor.build import recipe_rows, split_row
        rows = recipe_rows(self.sh)
        rows[1]["qty"] = "300"   # 300 of the first part at 3 a minute: the second part from 10:40
        out = split_row(self.sh, rows, 1)
        self.assertEqual([(r["from"], r["to"], str(r["qty"]), r["item"]) for r in out[1:]],
                         [("09:00", "10:40", "300", "MG4062HP"), ("10:40", "14:00", "600", "")])
        out[2]["item"] = "CF1234"
        self.assertIn("enter the MO or the part the 540", self.fill(out)["error"])   # a recipe with no known part: enter it
        out[0]["item"] = "AQ1"
        self.assertTrue(self.fill(out, why="paper")["ok"])
        self.assertEqual(sorted(MoRun.objects.filter(shift=self.sh).values_list("item", "qty")), [("AQ1", 540), ("CF1234", 600), ("MG4062HP", 300)])
        for q in ("", "900", "0"):
            rows[1]["qty"] = q
            with self.assertRaisesMessage(engine.Need, "fewer than the 900"):
                split_row(self.sh, rows, 1)

    def test_split_on_the_page(self):
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "4444", "perm": "section.supervisor"}), content_type="application/json")
        page = c.get(f"/supervisor/build/{self.sh.pk}/")
        self.assertContains(page, 'name="split" value="1"')
        self.assertContains(page, 'value="540"')
        post = {"from_0": "06:00", "to_0": "09:00", "qty_0": "540", "recipe_0": "RX-A",
                "from_1": "09:00", "to_1": "14:00", "item_1": "MG4062HP", "qty_1": "300", "recipe_1": "MG4062HP", "split": "1"}
        r = c.post(f"/supervisor/build/{self.sh.pk}/", post)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'name="from_2" value="10:40"')
        self.assertContains(r, 'id="paper" open')   # the rows stay in view
        self.assertFalse(MoRun.objects.filter(shift=self.sh).exists())   # Split saves nothing


class RecipeSummary(HistoryBuilderTests):
    """The builder shows the log's totals by recipe at the top, opens the paper log while nothing is on an MO, and fills
    in the MO when only one open MO fits the recipe's filter."""
    def setUp(self):
        super().setUp()
        PpmReading.objects.filter(shift=self.sh, t__lte=self.t0 + timedelta(hours=3)).update(recipe="RX-A")
        PpmReading.objects.filter(shift=self.sh, t__gt=self.t0 + timedelta(hours=3)).update(recipe="MG4062HP")

    def test_mo_filled_when_one_fits(self):
        from supervisor.build import open_mo_for, recipe_rows
        MO.objects.filter(part__in=["MG4062HP"]).exclude(pk=self.mo.pk).update(status="CLOSE")
        self.assertEqual(open_mo_for("MG4062HP", self.sh), "999001")
        self.assertEqual(recipe_rows(self.sh)[1]["mo"], "999001")
        MO.objects.create(number="999002", part="MG4062HP", qty=10)
        self.assertEqual(open_mo_for("MG4062HP", self.sh), "")   # two fit, neither on this line: the supervisor picks
        MO.objects.filter(number="999002").update(line=self.m)
        self.assertEqual(open_mo_for("MG4062HP", self.sh), "999002")   # the one planned on this line
        self.assertEqual(open_mo_for("", self.sh), "")

    def test_summary_on_the_page(self):
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "4444", "perm": "section.supervisor"}), content_type="application/json")
        page = c.get(f"/supervisor/build/{self.sh.pk}/").content.decode()
        self.assertIn("Machine operator log", page)   # one form, by recipe, near the top
        self.assertNotIn("Fill in from the paper log", page)
        self.assertIn("RX-A", page)
        self.assertIn('id="paper" open', page)   # nothing on an MO yet: the rows are in view
        PpmReading.objects.filter(shift=self.sh).update(recipe="")
        self.assertIn("has no recipe for this log", c.get(f"/supervisor/build/{self.sh.pk}/").content.decode())
