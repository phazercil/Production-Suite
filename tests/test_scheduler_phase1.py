"""Scheduler Phase 1 (correctness and trust): the split-by-quantity count while Stage 1 runs, where pleats and speeds
come from and how a default is labelled, maintenance windows on the board, the conflict list with its three levels,
the record of schedule changes, and the board version check."""
from datetime import timedelta

from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from plant.demo import seed_demo
from plant.models import MO, Machine
from scheduler.engine import compute, load_world
from scheduler.models import Job

from .test_scheduler_split import post


class Base(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.c = Client()
        assert post(self.c, "/api/hmi/login", {"pin": "9999"})["ok"]
        self.j = Job.objects.filter(op="s1", machine=Machine.objects.get(name="Salvatore")).select_related("mo").order_by("req_start").first()
        self.mo, self.k = self.j.mo, self.j.key

    def res(self):
        cache.clear()
        return compute(load_world())["res"]

    def state(self):
        return self.c.get("/api/scheduler/state").json()

    def post(self, path, **body):
        return post(self.c, "/api/scheduler/" + path, {**body, "bv": self.state()["bv"]})


class SplitByQuantityWhileItRuns(Base):
    def test_part_1_counts_down_as_filters_are_made(self):
        left = self.mo.qty - max(0, self.mo.produced - self.mo.scrap)
        self.assertTrue(self.post("job/split", key=self.k, mode="qty", qty=1000)["ok"])
        self.assertEqual((self.res()[self.k]["qty"], self.res()[self.k + "__2"]["qty"]), (1000, left - 1000))
        MO.objects.filter(pk=self.mo.pk).update(produced=self.mo.produced + 300)      # part 1 makes 300
        r = self.res()
        self.assertEqual((r[self.k]["qty"], r[self.k + "__2"]["qty"]), (700, left - 1000))   # part 2's share doesn't shrink
        MO.objects.filter(pk=self.mo.pk).update(produced=self.mo.produced + 1000)     # part 1 is done
        r = self.res()
        self.assertNotIn(self.k, r)
        self.assertEqual(r[self.k + "__2"]["qty"], left - 1000)
        MO.objects.filter(pk=self.mo.pk).update(produced=self.mo.produced + 1200)     # and part 2 has made 200
        self.assertEqual(self.res()[self.k + "__2"]["qty"], left - 1200)

    def test_a_split_made_before_the_update_keeps_working_as_it_did(self):
        self.assertTrue(self.post("job/split", key=self.k, mode="qty", qty=1000)["ok"])
        Job.objects.filter(pk=self.j.pk).update(split_base=None)                      # as saved before the column existed
        MO.objects.filter(pk=self.mo.pk).update(produced=self.mo.produced + 300)
        self.assertEqual(self.res()[self.k]["qty"], 1000)

    def test_merging_clears_it(self):
        self.assertTrue(self.post("job/split", key=self.k, mode="qty", qty=1000)["ok"])
        self.assertIsNotNone(Job.objects.get(pk=self.j.pk).split_base)
        self.assertTrue(self.post("job/merge", key=self.k)["ok"])
        self.assertIsNone(Job.objects.get(pk=self.j.pk).split_base)


class WherePleatsAndSpeedComeFrom(Base):
    """Each step of rate_for's order, and the label a value gets when it isn't the filter's own."""

    def setUp(self):
        super().setUp()
        from scheduler import engine
        engine._OWN["t"] = 0   # (the board's 30-second read of the Filter catalog)
        self.m = {**next(m for m in load_world()["cfg"]["machines"] if m["name"] == "Salvatore"), "mode": "old", "ppm": 180}

    def rate(self, part, item=None, pleats=0, **m):
        from scheduler.engine import rate_for
        notes = []
        r, basis = rate_for({**self.m, **m}, item, {"part": part, "pleats": pleats}, notes)
        return r, basis, [(n["level"], n["code"]) for n in notes]

    def test_pleats_step_by_step(self):
        from plant.models import FilterModel3D
        FilterModel3D.objects.create(pid="MGP1", part="MGP1", data={"info": {}, "needs": [], "config": {"P": {"pc": 40, "pp": 6, "mw": 200, "ph": 30}}})
        item = {"pleats": 28, "ppm": 150}
        self.assertEqual(self.rate("MGP1", item, pleats=30)[::2], (150 * 60 / 40, []))                       # 1: the Filter catalog's
        r, _, notes = self.rate("ZZNOPE", item, pleats=30)
        self.assertEqual((r, notes), (150 * 60 / 28, [("warning", "pleats-cost-sheet")]))                    # 2: the cost sheet's, said so
        r, _, notes = self.rate("ZZNOPE", {"ppm": 150}, pleats=30)
        self.assertEqual((r, notes), (150 * 60 / 30, [("warning", "pleats-mo")]))                            # 3: typed on the MO, said so
        r, basis, notes = self.rate("ZZNOPE", {"ppm": 150})
        self.assertEqual((r, basis, notes), (0, "No pleat count for this part", [("error", "no-pleats")]))   # 4: none: an error

    def test_a_rated_speed_used_for_want_of_the_filters_own_says_so(self):
        r, basis, notes = self.rate("ZZNOPE", {"pleats": 28}, pleats=0)
        self.assertEqual((r, ("warning", "speed-default") in notes), (180 * 60 / 28, True))
        self.assertIn("the line's rated speed", basis)
        self.assertNotIn(("warning", "speed-default"), self.rate("ZZNOPE", {"pleats": 28, "ppm": 150})[2])   # the cost sheet has one
        self.assertNotIn(("warning", "speed-default"), self.rate("ZZNOPE", {"pleats": 28}, mode="fixed")[2])   # a fixed-speed line: by design

    def test_the_board_shows_it_as_a_warning_and_still_plans_the_run(self):
        mo = MO.objects.create(number="990001", part="ZZNOPE", qty=500, pleats=30, due=timezone.localdate() + timedelta(days=30), status="OPEN")
        r = self.post("job", moId=mo.pk, op="s1", machineId=self.j.machine_id, reqStart=int(timezone.now().timestamp() * 1000))
        self.assertTrue(r["ok"], r)
        res = self.state()["res"][f"{mo.pk}__s1"]
        self.assertEqual(res["level"], "warning")
        self.assertIn("pleats-mo", [x["code"] for x in res["issues"]])
        self.assertGreater(res["end"], res["start"])


class Conflicts(Base):
    def test_an_error_is_let_through_and_listed_first(self):
        mo = MO.objects.create(number="990002", part="ZZNOPE", qty=500, due=timezone.localdate() + timedelta(days=30), status="OPEN")
        r = self.post("job", moId=mo.pk, op="s1", machineId=self.j.machine_id, reqStart=int(timezone.now().timestamp() * 1000))
        self.assertTrue(r["ok"], r)                                                # nothing is refused for being wrong
        st = self.state()
        key = f"{mo.pk}__s1"
        self.assertEqual(st["res"][key]["level"], "error")
        c = st["conflicts"]
        self.assertGreaterEqual(c["counts"]["error"], 1)
        self.assertEqual((c["items"][0]["level"], c["items"][0]["levelName"], c["items"][0]["key"], c["items"][0]["mo"]), ("error", "Error", key, "990002"))
        levels = [x["level"] for x in c["items"]]
        self.assertEqual(levels, sorted(levels, key=["error", "warning", "info"].index))
        self.assertIn("no-pleats", [x["code"] for x in c["items"] if x["key"] == key])

    def test_a_late_run_is_a_warning(self):
        MO.objects.filter(pk=self.mo.pk).update(due=timezone.localdate() - timedelta(days=3))
        res = self.state()["res"][self.k]
        self.assertTrue(res["late"])
        self.assertIn(("warning", "late"), [(x["level"], x["code"]) for x in res["issues"]])

    def test_a_maintenance_window_takes_time_off_the_board_and_says_so(self):
        from maintenance.models import MaintWindow
        from plant.util import from_ms
        before = self.res()[self.k]
        MaintWindow.objects.create(machine=self.j.machine, start=from_ms(before["runStart"] + 10 * 60_000),
                                   end=from_ms(before["runStart"] + 130 * 60_000), note="Belt change", t=timezone.now(), by="test")
        after = self.state()["res"][self.k]
        self.assertGreater(after["end"], before["end"])                            # nothing is planned through the window
        notes = [x for x in after["issues"] if x["code"] == "maintenance"]
        self.assertEqual([x["level"] for x in notes], ["info"])
        self.assertIn("Maintenance: Belt change", notes[0]["text"])

    def test_preview_carries_the_issues_too(self):
        mo = MO.objects.create(number="990003", part="ZZNOPE", qty=500, due=timezone.localdate() + timedelta(days=30), status="OPEN")
        r = post(self.c, "/api/scheduler/preview", {"moId": mo.pk, "op": "s1", "machineId": self.j.machine_id,
                                                     "reqStart": int(timezone.now().timestamp() * 1000)})
        self.assertEqual(r["res"]["level"], "error")


class ChangeRecord(Base):
    def test_every_change_is_recorded_with_who_and_where(self):
        from scheduler.models import ScheduleChange
        other = Machine.objects.filter(stage="s1").exclude(pk=self.j.machine_id).first()
        t0 = int(self.j.req_start.timestamp() * 1000)
        self.assertTrue(self.post("job", moId=self.mo.pk, op="s1", machineId=other.pk, reqStart=t0 + 3_600_000, why="Hot order")["ok"])
        c = ScheduleChange.objects.latest("id")
        self.assertEqual((c.action, c.by, c.mo_number, c.op, c.machine_from_id, c.machine_to_id, c.why, c.via),
                         ("moved", "Plant Admin", self.mo.s2k_number, "s1", self.j.machine_id, other.pk, "Hot order", "job"))
        self.assertEqual(int(c.start_from.timestamp() * 1000), t0)
        self.assertTrue(self.post("job/split", key=self.k, mode="qty", qty=1000)["ok"])
        self.assertEqual(sorted(ScheduleChange.objects.filter(pk__gt=c.pk).values_list("action", "part")), [("placed", 2), ("split", 1)])
        self.assertTrue(self.post("job/delete", key=self.k)["ok"])
        rows = self.c.get("/api/scheduler/changes?mo=" + self.mo.s2k_number).json()["changes"]
        self.assertEqual(rows[0]["action"], "removed")
        self.assertIn(f"Moved from {self.j.machine.name}", [r["text"] for r in rows if r["action"] == "moved"][0])
        self.assertIn("Split by quantity: part 1 makes 1,000", [r["text"] for r in rows if r["action"] == "split"])
        self.assertEqual(self.c.get("/api/scheduler/changes?mo=NOSUCHMO").json()["changes"], [])

    def test_a_refused_change_leaves_no_record(self):
        from scheduler.models import ScheduleChange
        eb = Machine.objects.filter(stage="eb").first()
        r = self.post("job", moId=self.mo.pk, op="s1", machineId=eb.pk, reqStart=1)
        self.assertFalse(r["ok"])
        self.assertEqual(ScheduleChange.objects.count(), 0)

    def test_the_kiosk_putting_an_mo_on_a_line_is_recorded(self):
        from scheduler.engine import place_on_line
        from scheduler.models import ScheduleChange
        other = Machine.objects.filter(stage="s1").exclude(pk=self.j.machine_id).first()
        self.assertTrue(place_on_line(self.mo, other, timezone.now(), by="J. Ortiz"))
        c = ScheduleChange.objects.get()
        self.assertEqual((c.action, c.by, c.via, c.machine_to_id), ("moved", "J. Ortiz", "kiosk", other.pk))


class BoardVersion(Base):
    def test_a_move_from_an_out_of_date_board_is_refused(self):
        from scheduler.models import ScheduleChange
        mine = self.state()["bv"]
        t0 = int(self.j.req_start.timestamp() * 1000)
        body = {"moId": self.mo.pk, "op": "s1", "machineId": self.j.machine_id}
        self.assertTrue(post(self.c, "/api/scheduler/job", {**body, "reqStart": t0 + 3_600_000, "bv": mine})["ok"])   # someone moves it
        self.assertNotEqual(self.state()["bv"], mine)
        r = self.c.post("/api/scheduler/job", __import__("json").dumps({**body, "reqStart": t0 + 7_200_000, "bv": mine}), content_type="application/json")
        self.assertEqual((r.status_code, r.json()["stale"]), (409, True))
        self.assertIn("The board changed; reloaded", r.json()["error"])
        self.assertEqual(int(Job.objects.get(pk=self.j.pk).req_start.timestamp() * 1000), t0 + 3_600_000)     # the first move stands
        self.assertEqual(ScheduleChange.objects.count(), 1)

    def test_counts_and_station_check_ins_dont_change_the_version(self):
        v = self.state()["bv"]
        MO.objects.filter(pk=self.mo.pk).update(produced=self.mo.produced + 50)
        Job.objects.filter(pk=self.j.pk).update(wip_qty=5)
        self.assertEqual(self.state()["bv"], v)


class PlannedTimesFollowTheLivePlan(Base):
    def test_stored_times_are_brought_up_to_the_plan_quietly(self):
        from hmi.models import Notice
        from scheduler.engine import refresh_plan_times
        mo = MO.objects.get(pk=self.mo.pk)
        right, line, seq = mo.plan_end, mo.line_id, mo.seq
        self.assertIsNotNone(right)
        MO.objects.filter(pk=mo.pk).update(plan_end=right + timedelta(minutes=45))    # as if the plan moved since the last queue write
        n = Notice.objects.count()
        self.assertGreaterEqual(refresh_plan_times(), 1)
        mo.refresh_from_db()
        self.assertLess(abs((mo.plan_end - right).total_seconds()), 120)
        self.assertEqual((mo.line_id, mo.seq, Notice.objects.count()), (line, seq, n))  # nobody's queue changed: no notice
        self.assertEqual(refresh_plan_times(), 0)


class OnTheKiosk(Base):
    def test_the_schedule_page_marks_a_run_with_an_error(self):
        Job.objects.filter(machine=self.j.machine).delete()      # nothing before it, so it's on today's page whatever the time
        mo = MO.objects.create(number="990004", part="ZZNOPE", qty=500, due=timezone.localdate() + timedelta(days=30), status="OPEN")
        self.assertTrue(self.post("job", moId=mo.pk, op="s1", machineId=self.j.machine_id, reqStart=int(timezone.now().timestamp() * 1000))["ok"])
        k = Client(HTTP_HX_REQUEST="true")
        k.post("/kiosk/do/station", {"line": self.j.machine.name})
        html = k.get("/kiosk/v/schedule").content.decode()
        self.assertRegex(html, r'class="blk\s+err"')
        self.assertTrue("Error: No pleat count for this filter" in html)
