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


class BuilderCase(TestCase):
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


class HistoryBuilderTests(BuilderCase):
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


class StageNumbers(BuilderCase):
    """An S2K order's pleating goes by its 1MG… MO (315522), not the finished part's (315523): shown so, and kept as one order's."""
    def setUp(self):
        super().setUp()
        from tests.test_s2k_stages import s2k_mo
        s2k_mo("315522-018", "1MG3047", 22659, 22659)
        s2k_mo("315523-018", "MG3047", 22659, 22659)
        PpmReading.objects.filter(shift=self.sh).update(recipe="MG3047")
        self.c = Client()
        self.c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")

    def page(self):
        return self.c.get(f"/supervisor/build/{self.sh.pk}/")

    def test_the_stage_1_mo_everywhere_and_the_order_kept(self):
        from supervisor.build import recipe_rows
        MO.objects.filter(part="MG3047", parent__isnull=True).exclude(number="315523-018").update(status="CLOSE")
        self.assertEqual([(r["mo"], r["item"]) for r in recipe_rows(self.sh)], [("315522-018", "1MG3047")])
        for typed in ("315522", "315522-018", "315523-018"):
            MoRun.objects.filter(shift=self.sh).delete()
            self.assertTrue(self.fill([{"who": "J. Ortiz", "from": "06:00", "to": "14:00", "mo": typed, "item": "1MG3047", "qty": "900"}])["ok"])
            run = MoRun.objects.get(shift=self.sh)
            self.assertEqual((run.mo, run.item), ("315523-018", "MG3047"), typed)
        self.assertContains(self.page(), "MO 315522-018")
        self.assertNotContains(self.page(), "MO 315523")
        r = self.c.get(f"/supervisor/log/{self.sh.pk}/")
        self.assertContains(r, "<td>315522-018</td><td>1MG3047</td>")
        # saving the run as shown changes nothing; another MO does
        p = {"kind": "morun", "id": run.pk, "mo": "315522-018", "item": "1MG3047", "qty": "900", "scrap": "0",
             "start": timezone.localtime(run.start_time).strftime("%Y-%m-%dT%H:%M"), "end": timezone.localtime(run.end_time).strftime("%Y-%m-%dT%H:%M")}
        self.assertEqual(engine.execute("histEdit", p, self.lead)["msg"], "Nothing changed.")
        self.assertTrue(engine.execute("histEdit", {**p, "mo": "999001", "item": ""}, self.lead)["ok"])
        run.refresh_from_db()
        self.assertEqual((run.mo, run.item), ("999001", "MG4062HP"))

    def test_the_lists_under_the_boxes(self):
        from supervisor.build import choices
        MO.objects.create(number="888", part="MG9999", qty=5, status="CLOSE")
        MO.objects.filter(number="888").update(updated=self.t0 - timedelta(days=2))   # closed before this log
        MO.objects.update(added=self.day)
        got = choices(self.sh, ["MG3047"])
        self.assertEqual([m["no"] for m in got["mo"]["MG3047"]][0], "315522-018")   # the recipe's own first
        nos = [m["no"] for m in got["mo"][""]]
        self.assertIn("999001", nos)
        self.assertNotIn("888", nos)
        self.assertNotIn("315523-018", nos)
        r = self.page()
        self.assertContains(r, '<option value="315522-018" data-part="1MG3047">')
        MO.objects.filter(number="999001").update(added=self.day + timedelta(days=3))   # came in after that day: last, and says so
        last = choices(self.sh, [])["mo"][""][-1]
        self.assertEqual((last["no"], last["new"]), ("999001", self.day + timedelta(days=3)))


class HandOver(BuilderCase):
    def test_a_row_is_split_at_the_time_its_to_was_moved_to(self):
        from supervisor.build import split_row
        rows = [{"who": "J. Ortiz", "from": "06:00", "to": "08:00", "mo": "999001", "item": "MG4062HP", "qty": "1440"}]
        out = split_row(self.sh, rows, 0)
        self.assertEqual([(r["who"], r["from"], r["to"], r["mo"], r["qty"]) for r in out],
                         [("J. Ortiz", "06:00", "08:00", "999001", 360), ("", "08:00", "14:00", "999001", 1080)])
        out[1]["who"] = "M. Lee"
        self.assertTrue(self.fill(out)["ok"])
        self.assertEqual(list(ShiftRun.objects.filter(line="Salvatore", start__gte=self.t0, end__lte=self.t1).order_by("start").values_list("user_name", "count")),
                         [("J. Ortiz", 360), ("M. Lee", 1080)])

    def test_a_finished_log_is_handed_over(self):
        self.fill([{"who": "J. Ortiz", "from": "06:00", "to": "14:00", "mo": "999001", "qty": "1200", "scrap": "12"}])
        made = MO.objects.get(number="999001").produced
        r = engine.execute("histHandover", {"id": self.sh.pk, "at": timezone.localtime(self.t0 + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M"), "who": "M. Lee"}, self.lead)
        self.assertTrue(r["ok"], r)
        a, b = ShiftRun.objects.filter(line="Salvatore", start__gte=self.t0, end__lte=self.t1).order_by("start")
        self.assertEqual([(x.user_name, x.count) for x in (a, b)], [("J. Ortiz", 360), ("M. Lee", 1080)])
        self.assertEqual([MoRun.objects.filter(shift=x).values_list("mo", "qty", "scrap").get() for x in (a, b)], [("999001", 300, 12), ("999001", 900, 0)])
        self.assertEqual(Downtime.objects.get(pk=self.down.pk).shift_id, b.pk)
        self.assertEqual(MO.objects.get(number="999001").produced, made)
        self.assertFalse(engine.execute("histHandover", {"id": a.pk, "at": "2020-01-01T00:00", "who": "K. Patel"}, self.lead)["ok"])


class SilentMachine(BuilderCase):
    """Tone, December 23: the machine sent 10 minutes of data and 1,689 were made: uptime showed 0%."""
    def test_filled_in_from_the_runs_and_stops(self):
        from supervisor.build import missing
        PpmReading.objects.filter(shift=self.sh, t__gt=self.t0 + timedelta(minutes=10)).delete()
        PpmReading.objects.filter(shift=self.sh).update(units=0, run=False)
        got = missing(self.sh)
        self.assertTrue(got["most"])
        do = lambda: engine.execute("histFillGap", {"id": self.sh.pk, "why": "feed was down"}, self.lead)
        self.assertIn("Enter what was made first", do()["error"])
        self.fill([{"who": "J. Ortiz", "from": "06:00", "to": "14:00", "mo": "999001", "qty": "1689"}])
        self.assertTrue(do()["ok"])
        self.sh.refresh_from_db()
        self.assertEqual(self.sh.count, 1689)
        self.assertGreater(self.sh.uptime, 80)
        self.assertIsNone(missing(self.sh))
        q = PpmReading.objects.filter(shift=self.sh)
        self.assertFalse(q.filter(t__lte=self.t0 + timedelta(minutes=10), run=True).exists())   # what it sent stays
        self.assertFalse(q.filter(t__gt=self.down.start_time, t__lte=self.down.end_time, run=True).exists())
        self.assertTrue(HistoryEdit.objects.filter(obj_id=self.sh.pk, field="Missing machine time filled in").exists())
        self.assertIn("nothing to fill in", do()["error"])


class ChangeoverOverAShiftChange(BuilderCase):
    def test_both_shifts_parts_of_the_stop_are_changeover(self):
        PpmReading.objects.filter(shift=self.sh).update(recipe="AQ1")
        cut = Downtime.objects.create(shift=self.sh, line="Salvatore", start_time=self.t1 - timedelta(minutes=20), end_time=self.t1, minutes=20)
        new = ShiftRun.objects.create(machine=self.m, line="Salvatore", start=self.t1, end=self.t1 + timedelta(hours=8), active=False)
        self.assertEqual(engine.recipe_before(new, self.t1), "AQ1")   # nothing on its own log yet: the one before it
        self.assertEqual(engine.recipe_before(new, self.t1 + timedelta(minutes=30)), "")
        engine.changeover_before(new, self.t1, "Recipe AQ1 → AQ2 while stopped")
        cut.refresh_from_db()
        self.assertEqual((cut.reason, cut.notes), ("Changeover", "Recipe AQ1 → AQ2 while stopped"))
        self.down.refresh_from_db()
        self.assertEqual(self.down.reason, "Jam")
        cut.reason = "Jam"
        cut.save()
        engine.changeover_before(new, self.t1, "x")   # a reason someone gave stays
        cut.refresh_from_db()
        self.assertEqual(cut.reason, "Jam")


class DownAllShift(BuilderCase):
    """Tone, December 28: no operator, the machine switched off after 42 minutes."""
    def setUp(self):
        super().setUp()
        PpmReading.objects.filter(shift=self.sh, t__gt=self.t0 + timedelta(minutes=42)).delete()
        PpmReading.objects.filter(shift=self.sh).update(units=0, run=False)
        ShiftRun.objects.filter(pk=self.sh.pk).update(count=0)
        self.down.delete()
        self.down = Downtime.objects.create(shift=self.sh, line="Salvatore", start_time=self.t0, end_time=self.t0 + timedelta(minutes=42), minutes=42)

    def test_a_stop_counts_after_the_machine_was_switched_off(self):
        from supervisor.build import missing
        self.sh.refresh_from_db()
        before = engine.shift_stats(self.sh)["down"]
        self.assertLessEqual(before, 42)
        Downtime.objects.filter(pk=self.down.pk).update(end_time=self.t1, minutes=480, reason="No operator")
        st = engine.shift_stats(self.sh)
        self.assertGreater(st["down"], 400)   # all of it but the breaks
        self.assertEqual((st["run"], st["uptime"]), (0, 0))
        self.assertIsNone(missing(self.sh))

    def test_no_operator_in_one_click(self):
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        url = f"/supervisor/build/{self.sh.pk}/"
        self.assertContains(c.get(url), "Why was the machine down?")
        r = c.post(url + "down", {"reason": "No operator"}, follow=True)
        self.assertContains(r, "The whole shift is downtime now: No operator.")
        self.assertNotContains(r, "Why was the machine down?")
        self.assertEqual(set(Downtime.objects.filter(shift=self.sh).values_list("reason", flat=True)), {"No operator"})
        self.sh.refresh_from_db()
        self.assertGreater(self.sh.down_mins, 400)
        self.assertEqual(self.sh.uptime, 0)

    def test_the_shifts_graphs_are_on_the_page(self):
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        for url in (f"/supervisor/build/{self.sh.pk}/", f"/supervisor/log/{self.sh.pk}/"):
            r = c.get(url)
            self.assertContains(r, "Line rate")
            self.assertContains(r, "Filters made")
            self.assertContains(r, 'class="chartbox')

    def test_not_when_something_was_made(self):
        ShiftRun.objects.filter(pk=self.sh.pk).update(count=5)
        self.assertFalse(engine.execute("logDown", {"id": self.sh.pk, "reason": "No operator"}, self.lead)["ok"])
