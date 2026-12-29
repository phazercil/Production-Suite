"""Scheduler, December 29: what ran without an MO is given to one, recipe lines on the board, the note when a run is put in
front of the one running, and AQ numbers without HP are Particulate."""
import json
from datetime import timedelta

from django.core.cache import cache
from django.test import Client, TestCase

from hmi import engine, recipes
from hmi.models import MoRun, PpmReading, QCCheck, ShiftRun
from plant.demo import seed_demo
from plant.models import MO, FilterModel3D, Machine, Person
from plant.mofamily import pick_open_by_name, upsert
from plant.util import ms, now
from scheduler import unassigned
from scheduler.models import Job
from supervisor.models import HistoryEdit


class Base(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.lead = Person.objects.get(pin="9999")
        self.c = Client()
        self.c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        self.m = Machine.objects.get(name="Salvatore")
        for x in (PpmReading, MoRun):
            x.objects.filter(line="Salvatore").delete()
        ShiftRun.objects.filter(line="Salvatore").delete()
        self.t0 = now().replace(second=0, microsecond=0) - timedelta(hours=30)

    def log(self, a, b, mo=None, active=False, **kw):
        """A shift log from minute a to minute b after t0."""
        at = self.t0 + timedelta(minutes=a)
        return ShiftRun.objects.create(machine=self.m, line="Salvatore", start=at, end=None if active else self.t0 + timedelta(minutes=b),
                                       active=active, mo=mo, mo_start=at if mo else None, state="running" if active else "idle", **kw)

    def make(self, sh, a, b, recipe, units=5):
        PpmReading.objects.bulk_create([PpmReading(machine=self.m, line="Salvatore", shift=sh, t=self.t0 + timedelta(minutes=i), ppm=100,
                                                   units=units, recipe=recipe) for i in range(a + 1, b + 1)])

    def listed(self):
        return unassigned.stretches("Salvatore", self.t0 - timedelta(minutes=1), now())[0]

    def assign(self, s, mo, **kw):
        return engine.execute("ranAssign", {"line": "Salvatore", "start": ms(s["start"]), "mo": mo, **kw}, engine.Ctx(user=self.lead))


class Stretches(Base):
    def test_one_row_per_recipe_with_its_times_and_count(self):
        a, b = self.log(0, 100), self.log(100, 200)
        self.make(a, 0, 60, "AQ1")
        self.make(a, 60, 100, "AQ2")
        self.make(b, 100, 150, "AQ2")   # the same recipe over a shift change is one run
        got = self.listed()
        self.assertEqual([(s["recipe"], s["made"], len(s["logs"])) for s in got], [("AQ1", 300, 1), ("AQ2", 450, 2)])
        self.assertEqual((got[1]["start"], got[1]["end"]), (self.t0 + timedelta(minutes=60), self.t0 + timedelta(minutes=150)))

    def test_what_an_mo_has_is_left_out(self):
        mo = MO.objects.get(number="306855")
        a = self.log(0, 100)
        self.make(a, 0, 100, "AQ1")
        MoRun.objects.create(shift=a, line="Salvatore", mo=mo.number, item=mo.part, qty=100, start_time=self.t0 + timedelta(minutes=20),
                             end_time=self.t0 + timedelta(minutes=40))
        b = self.log(100, 200, mo=mo)   # nobody logged in, but its count is the MO's
        self.make(b, 100, 200, "AQ1")
        self.assertEqual([s["made"] for s in self.listed()], [100, 300])

    def test_filters_held_for_the_kiosk_are_left_out(self):
        """After a recipe change they wait for the next MO picked at the kiosk: giving them away here too would count them twice."""
        mo = MO.objects.get(number="306855")
        cut = self.t0 + timedelta(minutes=50)
        sh = self.log(0, 100, mo=mo, active=True, rx={"mo": mo.pk, "recipe": "AQ1", "to": "AQ2", "off": True, "held": 250, "changed": ms(cut)})
        self.make(sh, 0, 50, "AQ1")
        self.make(sh, 50, 100, "AQ2")
        self.assertEqual(self.listed(), [])

    def test_a_few_filters_are_counted_not_listed(self):
        a = self.log(0, 100)
        self.make(a, 0, 1, "AQ1")
        out, n, made = unassigned.stretches("Salvatore", self.t0 - timedelta(minutes=1), now())
        self.assertEqual((out, n, made), ([], 1, 5))


class Assign(Base):
    def setUp(self):
        super().setUp()
        self.mo = MO.objects.get(number="306855")
        MO.objects.filter(pk=self.mo.pk).update(produced=0, scrap=0)
        self.a, self.b = self.log(0, 100), self.log(100, 200)
        self.make(self.a, 60, 100, "RX")
        self.make(self.b, 100, 150, "RX")

    def test_it_joins_the_history_and_counts_to_the_mo(self):
        QCCheck.objects.create(shift=self.a, line="Salvatore", item="X", by="x", t=self.t0 + timedelta(minutes=70), passed=True, scrap=3)
        r = self.assign(self.listed()[0], "306855")
        self.assertTrue(r["ok"], r)
        runs = list(MoRun.objects.filter(line="Salvatore").order_by("start_time"))
        self.assertEqual([(x.mo, x.qty, x.scrap, x.shift_id) for x in runs], [("306855", 200, 3, self.a.pk), ("306855", 250, 0, self.b.pk)])
        self.mo.refresh_from_db()
        self.assertEqual((self.mo.produced, self.mo.scrap), (450, 3))
        self.assertEqual(QCCheck.objects.get(line="Salvatore", scrap=3).mo, "306855")
        self.assertEqual(self.listed(), [])
        self.assertEqual(HistoryEdit.objects.filter(kind="morun", obj_id__in=[x.pk for x in runs]).count(), 2)
        hist = self.c.get(f"/api/scheduler/state?from={ms(self.t0)}&to={ms(now())}").json()["hist"]
        self.assertEqual(sorted(h["gross"] for h in hist if h["mo"] == "306855" and h["machineId"] == self.m.pk), [200, 250])

    def test_not_twice(self):
        s = self.listed()[0]
        self.assertTrue(self.assign(s, "306855")["ok"])
        self.assertFalse(self.assign(s, "306855")["ok"])
        self.mo.refresh_from_db()
        self.assertEqual(self.mo.produced, 450)

    def test_before_s2k_sent_the_mo_is_history_only(self):
        """S2K's quantity was what was still open after it ran: taking it off again would count it twice."""
        MO.objects.filter(pk=self.mo.pk).update(source="s2k", added=(now() + timedelta(days=1)).date())
        r = self.assign(self.listed()[0], "306855")
        self.assertIn("before S2K sent this MO", r["msg"])
        self.mo.refresh_from_db()
        self.assertEqual(self.mo.produced, 0)
        run = MoRun.objects.filter(line="Salvatore").first()
        r = engine.execute("histDelete", {"kind": "morun", "id": run.pk}, engine.Ctx(user=self.lead))
        self.assertTrue(r["ok"], r)
        self.mo.refresh_from_db()
        self.assertEqual(self.mo.produced, 0)   # (correcting it later doesn't change the count either)

    def test_deleting_the_run_takes_it_back(self):
        self.assign(self.listed()[0], "306855")
        for x in MoRun.objects.filter(line="Salvatore"):
            engine.execute("histDelete", {"kind": "morun", "id": x.pk}, engine.Ctx(user=self.lead))
        self.mo.refresh_from_db()
        self.assertEqual(self.mo.produced, 0)
        self.assertEqual([s["made"] for s in self.listed()], [450])

    def test_another_filters_recipe_is_asked_about(self):
        from unittest import mock
        with mock.patch("hmi.recipes.names_another", return_value=True):
            r = self.assign(self.listed()[0], "306855")
            self.assertFalse(r["ok"])
            self.assertEqual(r["confirm"]["key"], "rxOk")
            self.assertTrue(self.assign(self.listed()[0], "306855", rxOk="1")["ok"])

    def test_a_recipe_named_after_another_filter_is_asked_about(self):
        """Neither filter is in the catalog, but the recipe is another order's part number."""
        PpmReading.objects.filter(line="Salvatore").update(recipe="MG3045")   # MO 306785's; 306855 is MG3686
        self.assertIn("confirm", self.assign(self.listed()[0], "306855"))
        self.assertTrue(self.assign(self.listed()[0], "306785")["ok"])

    def test_the_page_and_its_permission(self):
        j = self.c.get("/api/scheduler/ran?days=7").json()
        row = next(r for r in j["rows"] if r["line"] == "Salvatore")
        self.assertEqual((row["recipe"], row["made"]), ("RX", 450))
        body = json.dumps({"line": "Salvatore", "start": row["start"], "mo": "306855"})
        self.assertEqual(Client().post("/api/scheduler/ran/assign", body, content_type="application/json").status_code, 403)
        r = self.c.post("/api/scheduler/ran/assign", body, content_type="application/json").json()
        self.assertTrue(r["ok"], r)

    def test_a_run_begun_before_the_time_shown_is_listed_whole_and_assigned(self):
        """Asked for the last day; it ran from 25 to 23 hours ago."""
        PpmReading.objects.filter(line="Salvatore").delete()
        self.make(self.log(300, 420), 300, 420, "RX")
        row = next(r for r in self.c.get("/api/scheduler/ran?days=1").json()["rows"] if r["line"] == "Salvatore")
        self.assertEqual(row["made"], 600)
        r = self.c.post("/api/scheduler/ran/assign", json.dumps({"line": "Salvatore", "start": row["start"], "mo": "306855"}), content_type="application/json").json()
        self.assertTrue(r["ok"], r)

    def test_a_number_typed_wrong_at_the_kiosk_is_listed_and_assigned(self):
        f = MO.objects.create(number="30685", part=self.mo.part, qty=500, source="floor", produced=120)
        self.assertIn("30685", [x["number"] for x in self.c.get("/api/scheduler/ran").json()["floor"]])
        r = self.c.post("/api/scheduler/ran/assign", json.dumps({"id": f.pk, "mo": "306855"}), content_type="application/json").json()
        self.assertTrue(r["ok"], r)
        self.mo.refresh_from_db()
        f.refresh_from_db()
        self.assertEqual((self.mo.produced, f.status), (120, "CLOSE"))

    def test_running_now_goes_on_as_that_mo(self):
        sh = self.log(200, 0, active=True)
        self.make(sh, 200, 260, "RX")
        s = self.listed()[0]
        self.assertTrue(s["live"])
        r = self.assign(s, "306855")
        self.assertTrue(r["ok"], r)
        sh.refresh_from_db()
        self.mo.refresh_from_db()
        self.assertEqual((sh.mo_id, sh.mo_count, self.mo.produced), (self.mo.pk, 300, 750))
        self.assertEqual(self.listed(), [])


class Board(Base):
    def test_recipe_lines(self):
        sh = self.log(0, 100)
        self.make(sh, 0, 30, "A")
        self.make(sh, 30, 40, "")   # no recipe reported for a while changes nothing
        self.make(sh, 40, 60, "A")
        self.make(sh, 60, 100, "B")
        got = recipes.recipe_changes("Salvatore", self.t0, self.t0 + timedelta(minutes=100))
        self.assertEqual(got, [(self.t0 + timedelta(minutes=1), "A"), (self.t0 + timedelta(minutes=61), "B")])
        j = self.c.get(f"/api/scheduler/recipes?from={ms(self.t0)}&to={ms(now())}").json()
        self.assertEqual([rx for _, rx in j["marks"][str(self.m.pk)]], ["A", "B"])

    def test_put_on_top_of_the_one_running_says_why_not(self):
        # (that MO has run for 30 hours; put before it began, the run stays there: test_scheduler_passed)
        on, other = MO.objects.get(number="306855"), MO.objects.filter(status="OPEN", parent__isnull=True).exclude(number="306855").first()
        Job.objects.filter(mo__in=[on, other]).delete()
        MO.objects.filter(pk=on.pk).update(produced=0, scrap=0, line=self.m)
        ShiftRun.objects.filter(active=True, mo__in=[on, other]).delete()
        self.log(0, 0, mo=on, active=True)
        Job.objects.create(mo=on, op="s1", machine=self.m, req_start=now())
        r = self.c.post("/api/scheduler/job", json.dumps({"moId": other.pk, "op": "s1", "part": 1, "machineId": self.m.pk,
                                                         "reqStart": ms(now() - timedelta(hours=2))}), content_type="application/json").json()
        self.assertTrue(r["ok"], r)
        self.assertIn(f"Salvatore is running MO {on.s2k_number} now", r["note"])
        self.assertIn("can only go after it", r["note"])


class AqNames(TestCase):
    def setUp(self):
        cache.clear()

    def filt(self, pid, part, base, cust, mtype):
        return FilterModel3D.objects.create(pid=pid, part=part, data={"info": {"base": base, "cust": cust, "mtype": mtype}})

    def test_without_hp_it_is_the_particulate_one(self):
        self.filt("a", "AQ1102-HEPA", "AQ1102", "MG3686HP", "HEPA")
        self.filt("b", "AQ1102-Particulate", "AQ1102", "MG3684", "Particulate")
        upsert([{"mo": "211751", "item": "1AQ1102", "qty": 1099}])
        mo = MO.objects.get(number="211751")
        self.assertEqual((mo.part, mo.ordered_part), ("1AQ1102-PARTICULATE", "1AQ1102"))

    def test_orders_already_on_file_get_it_and_a_planners_pick_stays(self):
        self.filt("a", "AQ1102-HEPA", "AQ1102", "MG3686HP", "HEPA")
        self.filt("b", "AQ1102-Particulate", "AQ1102", "MG3684", "Particulate")
        x = MO.objects.create(number="1", part="AQ1102", qty=5)
        y = MO.objects.create(number="2", part="AQ1102-HEPA", ordered_part="AQ1102", qty=5)
        self.assertEqual(pick_open_by_name(), 1)
        x.refresh_from_db()
        y.refresh_from_db()
        self.assertEqual((x.part, y.part), ("AQ1102-PARTICULATE", "AQ1102-HEPA"))

    def test_still_asked_when_none_or_two_are_particulate(self):
        self.filt("a", "AQ1278-HEPA", "AQ1278", "", "HEPA")
        self.filt("b", "AQ1278-Carbon", "AQ1278", "", "Carbon")
        self.filt("c", "AQ1300-Particulate", "AQ1300", "", "Particulate")
        self.filt("d", "AQ1300-Particulate-2", "AQ1300", "", "Particulate")
        for i, p in enumerate(("AQ1278", "AQ1300")):
            MO.objects.create(number=str(i), part=p, qty=5)
        self.assertEqual(pick_open_by_name(), 0)
