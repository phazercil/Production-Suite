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


class Crop(Base):
    """John Sr's case: planned for all of it, but the machine changed recipe after some."""
    def setUp(self):
        super().setUp()
        self.mo = MO.objects.get(number="306855")
        MO.objects.filter(pk=self.mo.pk).update(produced=0, scrap=0, qty=2000)
        Job.objects.filter(mo=self.mo).delete()
        Job.objects.filter(machine=self.m).delete()

    def ran(self, m):
        self.m = m
        for i, rx in ((0, "RX0"), (30, "RX1"), (130, "RX2"), (200, "RX3")):
            PpmReading.objects.bulk_create([PpmReading(machine=m, line=m.name, t=self.t0 + timedelta(minutes=i + k + 1), ppm=9, units=5, recipe=rx)
                                            for k in range(30 if not i else 100 if i == 30 else 70 if i == 130 else 10)])
        self.job = Job.objects.create(mo=self.mo, op=m.stage, machine=m, req_start=self.t0 + timedelta(minutes=30))

    def crop(self, rest, **kw):
        j = self.c.get(f"/api/scheduler/crop?key={self.job.key}").json()
        self.assertTrue(j["ok"], j)
        w = next(x for x in j["rows"] if x["recipe"] == "RX1")
        self.assertEqual((w["free"], w["start"], w["end"]), (500, ms(self.t0 + timedelta(minutes=30)), ms(self.t0 + timedelta(minutes=130))))
        self.assertNotIn("RX3", [x["recipe"] for x in j["rows"]])   # what it's on now isn't over
        return self.c.post("/api/scheduler/ran/assign", json.dumps({"key": self.job.key, "start": w["start"], "rest": rest, **kw}), content_type="application/json").json()

    def test_the_rest_goes_next(self):
        self.ran(self.m)
        r = self.crop("next")
        self.assertTrue(r["ok"], r)
        self.assertIn("1,500 are next", r["msg"])
        run = MoRun.objects.get(line=self.m.name)
        self.assertEqual((run.mo, run.qty, run.start_time, run.end_time),
                         ("306855", 500, self.t0 + timedelta(minutes=30), self.t0 + timedelta(minutes=130)))
        self.job.refresh_from_db()
        self.assertGreater(self.job.req_start, now() - timedelta(minutes=2))
        self.assertFalse(self.crop_again()["ok"])

    def crop_again(self):
        return self.c.post("/api/scheduler/ran/assign", json.dumps({"key": self.job.key, "start": ms(self.t0 + timedelta(minutes=30)), "rest": "next"}),
                           content_type="application/json").json()

    def test_the_rest_comes_off_the_board(self):
        self.ran(self.m)
        self.assertTrue(self.crop("hold")["ok"])
        self.assertFalse(Job.objects.filter(mo=self.mo).exists())
        self.mo.refresh_from_db()
        self.assertEqual(self.mo.produced, 500)

    def test_a_later_stage_keeps_its_count_and_its_rest_on_hold(self):
        from scheduler.engine import compute, load_world
        m = Machine.objects.filter(stage="eb").exclude(name="William").first()
        PpmReading.objects.filter(line=m.name).delete()
        ShiftRun.objects.filter(line=m.name).delete()
        MO.objects.filter(pk=self.mo.pk).update(stage_qty={"eb": 2000}, ops={"s1": True, "eb": True})
        self.ran(m)
        r = self.crop("hold")
        self.assertTrue(r["ok"], r)
        self.assertIn("1,500 are on hold", r["msg"])
        hold = self.c.get("/api/scheduler/state").json()["onHold"]
        self.assertEqual([(h["moId"], h["left"]) for h in hold], [(self.mo.pk, 1500)])
        self.assertNotIn(self.job.key, compute(load_world())["res"])   # nothing of it is planned
        r = self.c.post("/api/scheduler/job/unpark", json.dumps({"key": self.job.key}), content_type="application/json").json()
        self.assertTrue(r["ok"], r)
        self.assertEqual(compute(load_world())["res"][r["key"]]["qty"], 1500)
        self.mo.refresh_from_db()
        self.assertEqual(self.mo.produced, 0)   # end bands never count as pleated


class FitToRecipe(Base):
    """The machine changed to the MO's recipe the evening before and ran; the MO was picked the next morning."""
    def setUp(self):
        super().setUp()
        self.mo = MO.objects.get(number="306855")   # MG3686
        MO.objects.filter(pk=self.mo.pk).update(produced=0, scrap=0)
        ShiftRun.objects.filter(active=True).exclude(line="Salvatore").delete()
        self.a = self.log(0, 100)
        self.make(self.a, 0, 40, "AQ9")
        self.make(self.a, 40, 100, "MG3686")

    def morning(self, recipe="MG3686", start=600):
        sh = self.log(start, 0, mo=self.mo, active=True)
        self.make(sh, start, start + 10, recipe)
        return sh

    def fit(self):
        return unassigned.fit_to_recipe(now())

    def made(self):
        self.mo.refresh_from_db()
        return self.mo.produced

    def test_it_goes_to_the_mo_back_to_the_recipe_change(self):
        self.morning()
        self.assertEqual(self.fit(), 1)
        run = MoRun.objects.get(line="Salvatore")
        self.assertEqual((run.mo, run.qty, run.start_time), ("306855", 300, self.t0 + timedelta(minutes=40)))
        self.assertEqual(self.made(), 300)
        self.assertEqual([s["recipe"] for s in self.listed()], ["AQ9"])   # the other recipe's is still to assign
        self.assertEqual(self.fit(), 0)

    def test_deleted_by_a_person_it_isnt_put_back(self):
        self.morning()
        self.fit()
        engine.execute("histDelete", {"kind": "morun", "id": MoRun.objects.get(line="Salvatore").pk}, engine.Ctx(user=self.lead))
        self.assertEqual((self.fit(), self.made()), (0, 0))

    def test_not_when_the_recipe_changed_in_between_or_is_another_filters(self):
        b = self.log(100, 200)
        self.make(b, 100, 103, "AQ7", units=1)
        self.morning()
        self.assertEqual(self.fit(), 0)
        PpmReading.objects.filter(line="Salvatore").update(recipe="NOBODYKNOWS")
        self.assertEqual(self.fit(), 0)

    def test_not_what_was_left_out_on_the_mos_own_shift(self):
        """The operator was asked how many of the filters made so far were the MO's."""
        ShiftRun.objects.filter(pk=self.a.pk).update(active=True, end=None, mo=self.mo, mo_start=self.t0 + timedelta(minutes=80))
        self.assertEqual(self.fit(), 0)

    def test_not_when_the_rule_is_off(self):
        self.morning()
        from unittest import mock
        with mock.patch.object(engine, "rules", return_value={"fitRecipe": 0}):
            self.assertEqual(self.fit(), 0)


class Details(Base):
    def test_a_finished_run_opens(self):
        mo = MO.objects.get(number="306855")
        a = self.log(0, 100, user_name="J. Ortiz", shift_name="1st shift")
        self.make(a, 0, 100, "RX")
        run = MoRun.objects.create(shift=a, line="Salvatore", mo=mo.number, item=mo.part, qty=500, scrap=20, start_time=self.t0, end_time=self.t0 + timedelta(minutes=100))
        QCCheck.objects.create(shift=a, line="Salvatore", mo=mo.number, item="X", by="x", t=self.t0 + timedelta(minutes=70), passed=False)
        h = next(x for x in self.c.get(f"/api/scheduler/state?from={ms(self.t0)}&to={ms(now())}").json()["hist"] if x["key"] == f"run:{run.pk}")
        j = self.c.get(f"/api/scheduler/ran/info?key={h['key']}").json()
        self.assertEqual((j["made"], j["scrap"], j["good"], j["operator"], j["recipes"], j["qc"]), (500, 20, 480, "J. Ortiz", ["RX"], {"n": 1, "failed": 1}))
        self.assertEqual(j["order"]["qty"], mo.qty)
        self.assertIn(h["key"], [r["key"] for r in j["runs"]])
        self.assertTrue(j["edit"])
        self.assertEqual(Client().get(f"/api/scheduler/ran/info?key={h['key']}").json()["edit"], "")   # looking needs no login, correcting does

    def test_one_running_now_and_one_thats_gone(self):
        mo = MO.objects.get(number="306855")
        sh = self.log(0, 0, mo=mo, active=True, mo_count=42)
        j = self.c.get(f"/api/scheduler/ran/info?key=log:{sh.pk}").json()
        self.assertEqual((j["live"], j["made"]), (True, 42))
        for bad in ("run:999999", "x", "log:abc", ""):
            self.assertFalse(self.c.get(f"/api/scheduler/ran/info?key={bad}").json()["ok"])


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


class WrongRecipe(Base):
    """Counted to MG3686's MO while the machine ran another filter's recipe."""
    def setUp(self):
        super().setUp()
        self.old, self.right = MO.objects.get(number="306855"), MO.objects.get(number="306785")   # MG3686, MG3045
        for i, (part, base) in enumerate((("MG3686", "AQ7001"), ("MG3045", "AQ7002"))):
            FilterModel3D.objects.create(pid=f"w{i}", part=part, data={"info": {"base": base, "cust": part}})
        MO.objects.filter(pk=self.old.pk).update(produced=1000, scrap=10)
        MO.objects.filter(pk=self.right.pk).update(produced=0, scrap=0)
        self.a = self.log(0, 200)

    def run_(self, qty=1000):
        return MoRun.objects.create(shift=self.a, line="Salvatore", mo="306855", item="MG3686", qty=qty, scrap=10, start_time=self.t0, end_time=self.t0 + timedelta(minutes=200))

    def wrong(self):
        return [r for r in unassigned.listing(7, now())["wrong"] if r["line"] == "Salvatore"]

    def fix(self, r, **kw):
        return self.c.post("/api/scheduler/ran/assign", json.dumps({"line": "Salvatore", "start": r["start"], "from": r["from"], "mo": "306785", **kw}),
                           content_type="application/json").json()

    def made(self):
        return [MO.objects.get(pk=x.pk).produced for x in (self.old, self.right)]

    def test_the_part_on_the_other_recipe_moves(self):
        self.make(self.a, 0, 120, "AQ7001")
        self.make(self.a, 120, 200, "AQ7002")
        self.run_()
        QCCheck.objects.create(shift=self.a, line="Salvatore", mo="306855", item="MG3686", by="x", t=self.t0 + timedelta(minutes=150), passed=True, scrap=4)
        [r] = self.wrong()
        self.assertEqual((r["recipe"], r["made"], r["moPart"], r["mos"][0]["number"]), ("AQ7002", 400, "MG3686", "306785"))
        x = self.fix(r)
        self.assertTrue(x["ok"], x)
        self.assertEqual([(m.mo, m.qty, m.scrap) for m in MoRun.objects.filter(line="Salvatore").order_by("start_time")], [("306855", 600, 6), ("306785", 400, 4)])
        self.assertEqual(self.made(), [600, 400])
        self.assertEqual(MO.objects.get(pk=self.right.pk).scrap, 4)
        self.assertEqual(self.wrong(), [])
        self.assertFalse(self.fix(r)["ok"])

    def test_in_the_middle_leaves_both_ends(self):
        self.make(self.a, 0, 50, "AQ7001")
        self.make(self.a, 50, 100, "AQ7002")
        self.make(self.a, 100, 200, "AQ7001")
        self.run_()
        self.assertTrue(self.fix(self.wrong()[0])["ok"])
        self.assertEqual([(m.mo, m.qty) for m in MoRun.objects.filter(line="Salvatore").order_by("start_time")], [("306855", 250), ("306785", 250), ("306855", 500)])
        self.assertEqual(self.made(), [750, 250])

    def test_all_of_it_changes_the_run(self):
        self.make(self.a, 0, 200, "AQ7002")
        run = self.run_()
        self.assertTrue(self.fix(self.wrong()[0])["ok"])
        run.refresh_from_db()
        self.assertEqual((run.mo, run.qty, run.scrap, MoRun.objects.filter(line="Salvatore").count()), ("306785", 1000, 10, 1))
        self.assertEqual(self.made(), [0, 1000])

    def test_a_log_with_an_mo_and_nobody_on_it(self):
        ShiftRun.objects.filter(pk=self.a.pk).update(mo=self.old, mo_start=self.t0)
        self.make(self.a, 0, 200, "AQ7002")
        self.assertTrue(self.fix(self.wrong()[0])["ok"])
        self.assertEqual(self.made(), [0, 1000])
        self.assertEqual(self.wrong(), [])

    def test_running_now_and_an_unknown_recipe(self):
        self.make(self.a, 0, 200, "WHATISTHIS")
        self.run_()
        self.assertEqual(self.wrong(), [])
        sh = self.log(300, 0, mo=self.old, active=True)
        self.make(sh, 300, 400, "AQ7002")
        [r] = self.wrong()
        self.assertTrue(r["live"])
        self.assertIn("kiosk", self.fix(r)["error"])

    def test_supervisor_lists_and_assigns_them_too(self):
        self.make(self.a, 0, 200, "AQ7002")
        self.run_()
        page = self.c.get("/supervisor/?tab=morun")
        self.assertContains(page, "Made with no MO, or on the wrong one")
        [r] = [x for x in page.context["ran"] if x["line"] == "Salvatore"]
        self.assertEqual((r["recipe"], r["made"], r["guess"]), ("AQ7002", 1000, "306785"))
        self.assertContains(page, f'name="start" value="{r["start"]}"')
        x = self.c.post("/supervisor/floor-assign", {"line": "Salvatore", "start": r["start"], "from": r["src"], "mo": "306785"})
        self.assertIn("msg=", x["Location"])
        self.assertEqual(self.made(), [0, 1000])
