"""Scheduler Phase 2: screw and helix sets. A filter's information sheet names the sets it needs; Lines & Shifts says
how many of each there are; runs that need a set at the same time on more machines than there are sets get an error."""
from django.core.cache import cache
from django.test import Client, TestCase

from plant.demo import seed_demo
from plant.models import MO, FilterModel3D, Machine, PlantSettings
from scheduler import tooling
from scheduler.engine import compute, load_world
from scheduler.models import Job

from .test_scheduler_split import post


def design(part, screw="", helix=""):
    return FilterModel3D.objects.create(pid=part, part=part, data={
        "info": {"screw": screw, "helix": helix}, "needs": [], "config": {"P": {"pc": 30, "pp": 6, "mw": 200, "ph": 30}}})


class ToolingSets(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        Job.objects.all().delete()
        from scheduler import engine
        engine._OWN["t"] = tooling._NEEDS["t"] = 0
        self.c = Client()
        assert post(self.c, "/api/hmi/login", {"pin": "9999"})["ok"]
        self.lines = list(Machine.objects.filter(stage="s1").order_by("id")[:2])
        design("TS1", screw="8.1", helix="3")
        design("TS2", screw="8.1", helix="4")
        design("TS3")
        self.t0 = load_world()["now"] + 26 * 3_600_000

    def mo(self, number, part, qty=2000):
        return MO.objects.create(number=number, part=part, qty=qty, status="OPEN")

    def place(self, mo, line, at=None):
        from plant.util import from_ms
        return Job.objects.create(mo=mo, op="s1", machine=line, req_start=from_ms(at or self.t0))

    def counts(self, **sets):
        st = PlantSettings.load()
        st.planner = {**st.planner, "toolSets": sets}
        st.save(update_fields=["planner"])

    def found(self):
        w = load_world()
        return w, tooling.conflicts(w, compute(w))

    def test_what_a_filter_needs_comes_from_its_information_sheet(self):
        self.assertEqual((tooling.needs("TS1"), tooling.needs("1TS1"), tooling.needs("TS3"), tooling.needs("NOPE")),
                         ({"screw": "8.1", "helix": "3"}, {"screw": "8.1", "helix": "3"}, {}, None))
        named = tooling.sets_named()
        self.assertEqual(([x for x in named["screw"] if x["name"] == "8.1"], [x["name"] for x in named["helix"] if x["name"] in ("3", "4")]),
                         ([{"name": "8.1", "filters": 2}], ["3", "4"]))

    def test_two_runs_one_set_at_the_same_time_is_an_error_on_both(self):
        a, b = self.place(self.mo("880001", "TS1"), self.lines[0]), self.place(self.mo("880002", "TS2"), self.lines[1])
        self.counts(screw={"8.1": 1})
        w, got = self.found()
        for j in (a, b):
            errs = [x for x in got[j.key] if x["level"] == "error"]
            self.assertEqual([(x["code"], x["set"]) for x in errs], [("tooling-screw", "8.1")])
            self.assertIn("Screw set 8.1: 2 runs need it", errs[0]["text"])
            for words in ("1 on hand (", f"MO 880001 on {self.lines[0].name}", f"MO 880002 on {self.lines[1].name}"):   # earliest run first
                self.assertIn(words, errs[0]["text"])
        self.assertLess(errs[0]["from"], errs[0]["to"])

    def test_enough_sets_a_set_with_no_count_or_one_after_the_other_is_fine(self):
        a, b = self.place(self.mo("880001", "TS1"), self.lines[0]), self.place(self.mo("880002", "TS2"), self.lines[1])
        for sets in ({"screw": {"8.1": 2}}, {}, {"helix": {"3": 1, "4": 1}}):
            self.counts(**sets)
            self.assertEqual([x for k in (a.key, b.key) for x in self.found()[1].get(k, []) if x["level"] == "error"], [], sets)
        self.counts(screw={"8.1": 1})
        end = compute(load_world())["res"][a.key]["end"]
        from plant.util import from_ms
        Job.objects.filter(pk=b.pk).update(req_start=from_ms(end + 3_600_000))    # the second run starts after the first is done
        self.assertEqual([x for x in self.found()[1].get(b.key, []) if x["level"] == "error"], [])

    def test_a_filter_with_no_tooling_on_file_says_so_and_needs_none(self):
        a, b = self.place(self.mo("880003", "TS3"), self.lines[0]), self.place(self.mo("880004", "NOPE9"), self.lines[1])
        self.counts(screw={"8.1": 0})
        got = self.found()[1]
        self.assertEqual([[(x["level"], x["code"]) for x in got[k]] for k in (a.key, b.key)], [[("info", "tooling-none")]] * 2)
        self.assertIn("names no screw or helix set", got[a.key][0]["text"])
        self.assertIn("no filter in the 3D library", got[b.key][0]["text"])

    def test_the_board_shows_it_red_and_lets_the_move_through(self):
        a = self.place(self.mo("880001", "TS1"), self.lines[0])
        mo2 = self.mo("880002", "TS2")
        self.counts(screw={"8.1": 1})
        body = {"moId": mo2.pk, "op": "s1", "machineId": self.lines[1].pk, "reqStart": self.t0}
        pv = post(self.c, "/api/scheduler/preview", body)["res"]                    # Preview says so before the drop
        self.assertEqual((pv["level"], [x["code"] for x in pv["issues"] if x["level"] == "error"]), ("error", ["tooling-screw"]))
        self.assertTrue(post(self.c, "/api/scheduler/job", body)["ok"])            # and the drop is not refused
        st = self.c.get("/api/scheduler/state").json()
        self.assertEqual((st["res"][a.key]["level"], st["res"][f"{mo2.pk}__s1"]["level"]), ("error", "error"))
        self.assertEqual(sum(1 for x in st["conflicts"]["items"] if x["code"] == "tooling-screw"), 2)
        self.assertEqual(st["tooling"]["needs"][str(mo2.pk)], {"screw": "8.1", "helix": "4"})

    def test_counts_are_saved_from_lines_and_shifts(self):
        st = self.c.get("/api/scheduler/state").json()
        r = post(self.c, "/api/scheduler/config", {**st["cfg"], "cfgSig": st["cfgSig"], "toolSets": {"screw": {"8.1": "2", "9": ""}, "helix": {"3": 1}}})
        self.assertTrue(r["ok"], r)
        self.assertEqual(PlantSettings.load().planner["toolSets"], {"screw": {"8.1": 2}, "helix": {"3": 1}})
        st = self.c.get("/api/scheduler/state").json()
        r = post(self.c, "/api/scheduler/config", {**st["cfg"], "cfgSig": st["cfgSig"], "toolSets": {"screw": {"8.1": "two"}}})
        self.assertFalse(r["ok"])
        self.assertIn("Screw set 8.1", r["error"])
        self.assertEqual(PlantSettings.load().planner["toolSets"]["screw"], {"8.1": 2})

    def test_a_runs_tooling_names_the_filters_own_screw_and_helix(self):
        """The run dialog, the kiosk and the line display: screw and helix from the Filter catalog, with nothing set
        up in the asset database."""
        from hmi import runinfo
        t = runinfo.tooling("TS1", self.lines[0].name)
        self.assertEqual((t["src"], [(g["label"], [i["name"] for i in g["items"]], g["items"][0]["detail"]) for g in t["groups"]]),
                         ("catalog", [("Screws", ["8.1"], "Filter catalog"), ("Helix", ["3"], "Filter catalog")]))
        self.assertEqual((runinfo.tooling("TS3", self.lines[0].name)["groups"], runinfo.tooling("NOPE", self.lines[0].name)["groups"]), ([], []))
        mo = self.mo("880009", "TS1")
        pv = post(self.c, "/api/scheduler/preview", {"moId": mo.pk, "op": "s1", "machineId": self.lines[0].pk, "reqStart": self.t0})
        self.assertEqual([(g["label"], g["items"][0]["name"]) for g in pv["pull"]["tooling"]], [("Screws", "8.1"), ("Helix", "3")])

    def test_the_asset_database_still_gives_what_the_sheet_does_not_name(self):
        from unittest import mock

        from hmi import runinfo
        db = {"src": "db", "groups": [{"key": "screws", "label": "Screws", "items": [{"name": "OLD", "detail": ""}]},
                                      {"key": "media", "label": "Media", "items": [{"name": "M-12", "detail": ""}]}]}
        with mock.patch.object(runinfo, "_db_tooling", return_value=db):
            t = runinfo.tooling("TS1", self.lines[0].name)                           # the sheet names the screw: the database's isn't shown
            self.assertEqual((t["src"], [(g["label"], g["items"][0]["name"]) for g in t["groups"]]), ("db", [("Screws", "8.1"), ("Helix", "3"), ("Media", "M-12")]))
            self.assertEqual(runinfo.tooling("TS3", self.lines[0].name), db)          # the sheet names none: as the database has it
