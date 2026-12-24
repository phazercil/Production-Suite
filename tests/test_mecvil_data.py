"""The Mec-Vil loggers' report table (one value per row: source = JSR_gap_mm …): alarms on every line, and John Sr as a
belt line (goal = set speed × 60 ÷ (filter + maximum gap), the gap against its range, the filter-size check, and a
counter jump that isn't filters made). Read through the same code as the server's machine database."""
import json
from datetime import datetime, timedelta, timezone as dt_tz
from unittest import mock

from django.core.cache import cache
from django.db import connection
from django.test import Client, TestCase
from django.utils import timezone

from hmi import alarms, belt, engine, filtergoal, machinedata, machineerrors
from hmi.models import Downtime, LineState, MachineError, Notice, PpmReading, ShiftRun
from plant.demo import seed_demo
from plant.models import Machine
from reports import engine as reports

from .test_machinedata import fake_table

SRC = {"alarm": "JSR_alarm", "alarmOn": "JSR_alarm_on", "alarmText": "JSR_alarm_text", "setSpeed": "JSR_set_speed_mm_s",
       "filterMm": "JSR_filter_mm", "gap": "JSR_gap_mm", "made": "JSR_filters_made", "runSec": "JSR_run_seconds",
       "ppm": "JSR_speed_mm_s", "count": "JSR_lifetime_count"}


class ReportTable(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        fake_table(self)
        with connection.cursor() as c:
            c.execute("CREATE TABLE report (id INTEGER PRIMARY KEY, source TEXT, reportedvalue TEXT)")
        self.addCleanup(lambda: connection.cursor().execute("DROP TABLE IF EXISTS report"))
        self.n = 0
        self.m = Machine.objects.get(name="Barbara")   # standing in for John Sr
        self.m.feed_type, self.m.feed_ppm_field, self.m.feed_count_field = "db", "reportedvalue", "reportedvalue"
        self.m.feed_src = {"db": "machines", "table": "report", "orderCol": "id",
                           "slotWhere": {k: [{"col": "source", "val": v}] for k, v in SRC.items()},
                           "fields": {k: "reportedvalue" for k in machinedata.EXTRA},
                           "belt": {"on": True, "minGap": 15, "maxGap": 20}}
        self.m.save()
        self.t = timezone.now().replace(second=0, microsecond=0)
        self.x = None

    def row(self, slot, v):
        self.n += 1
        with connection.cursor() as c:
            c.execute("INSERT INTO report (id, source, reportedvalue) VALUES (%s, %s, %s)", [self.n, SRC[slot], str(v)])

    def minute(self, **extra):
        """One minute of the belt reader (the ticker's call), after the rows inserted since the last."""
        self.t += timedelta(minutes=1)
        s = {"ppm": 30, "extra": {"setSpeed": 30, "filterMm": 249, **extra}}
        self.x, show = belt.collect(self.m, s, self.x, self.t)
        return s, show


class BeltTests(ReportTable):
    def test_goal_rate_from_set_speed_filter_and_maximum_gap(self):
        self.assertAlmostEqual(belt.rate_of(30, 249, 20), 6.69, places=2)   # the worked example
        self.assertIsNone(belt.rate_of(None, 249, 20))
        self.assertIsNone(belt.rate_of(30, 0, 20))
        self.minute()
        r = MachineError.objects.get(line="Barbara", source="rate", end__isnull=True)
        self.assertAlmostEqual(float(r.code), 6.69, places=2)
        self.minute()
        self.assertEqual(MachineError.objects.filter(source="rate").count(), 1)   # unchanged: the same period
        self.minute(setSpeed=25)
        self.assertEqual(MachineError.objects.filter(source="rate").count(), 2)
        self.minute(setSpeed=None)                                                 # no set speed: no goal, not a guess
        self.assertFalse(MachineError.objects.filter(source="rate", end__isnull=True).exists())

    def test_five_filters_out_of_range_warn_fewer_dont(self):
        self.row("gap", 18)
        self.minute()                                   # (the first minute only finds where the table is)
        self.row("gap", 24)
        for _ in range(4):
            self.row("made", 1)
        _, show = self.minute()
        self.assertTrue(show["out"])
        self.assertFalse(show["warn"])                  # 4 in a row: not yet
        self.assertFalse(MachineError.objects.filter(source="gap").exists())
        self.row("made", 1)
        _, show = self.minute()
        self.assertTrue(show["warn"])
        self.assertEqual(show["outN"], 5)
        g = MachineError.objects.get(source="gap")
        self.assertEqual((g.code, g.end), ("24 mm", None))
        self.assertIn("outside 15–20 mm", g.text)
        self.row("gap", 17)                             # back in range: cleared at once, period closed
        _, show = self.minute()
        self.assertFalse(show["warn"])
        self.assertIsNotNone(MachineError.objects.get(source="gap").end)

    def test_equal_gaps_arrive_as_one_row_and_a_missed_filter_isnt_a_problem(self):
        self.row("gap", 18)
        self.minute()
        self.row("gap", 40)                             # one double-size gap: a missed filter
        self.row("made", 1)
        self.row("gap", 18)
        _, show = self.minute()
        self.assertFalse(show["warn"])
        self.row("gap", 12)                             # sent once; five gaps counted from the filters made
        for n in (2, 2, 1):
            self.row("made", n)
        _, show = self.minute()
        self.assertTrue(show["warn"])

    def test_filter_size_check(self):
        Machine.objects.filter(pk=self.m.pk).update(feed_src={**self.m.feed_src, "belt": {"on": True, "minGap": 15, "maxGap": 20, "sizeTol": 10}})
        self.m.refresh_from_db()
        self.row("gap", 18)
        self.minute()
        for _ in range(6):                              # 6 reports: 10 s in cycle at 30 mm/s, a filter each
            self.row("runSec", 10)
            self.row("made", 1)
        _, show = self.minute()
        self.assertEqual(show["measured"], 300 - 18)    # 300 mm of belt per filter, less the gap
        self.assertTrue(show["sizeOff"])                # the recipe says 249
        Machine.objects.filter(pk=self.m.pk).update(feed_src={**self.m.feed_src, "belt": {"on": True, "minGap": 15, "maxGap": 20, "sizeTol": None}})
        self.m.refresh_from_db()
        _, show = self.minute()
        self.assertFalse(show["sizeOff"])               # blank: off

    def test_counter_jump_isnt_filters_made(self):
        sh = ShiftRun.objects.get(line="Barbara", active=True)
        ShiftRun.objects.filter(pk=sh.pk).update(last_count=6500, co=None, mo=None)
        Machine.objects.filter(pk=self.m.pk).update(count_kind="lifetime")
        m = Machine.objects.get(pk=self.m.pk)
        s, _ = self.minute()
        self.assertGreater(s["countCap"], 0)
        before = ShiftRun.objects.get(pk=sh.pk).count
        engine.tick(m, {**s, "count": 5160000}, self.t)
        sh.refresh_from_db()
        self.assertEqual((sh.count, sh.last_count), (before, 5160000))   # not counted; counting goes on from there
        self.assertTrue(Notice.objects.filter(text__contains="counter jumped from 6,500 to 5,160,000").exists())
        s, _ = self.minute()
        engine.tick(m, {**s, "count": 5160006}, self.t)
        sh.refresh_from_db()
        self.assertEqual(sh.count, before + 6)

    def test_goal_line_from_the_rates_alone(self):
        sh = ShiftRun.objects.get(line="Barbara", active=True)
        PpmReading.objects.filter(shift=sh).delete()
        a = sh.start
        MachineError.objects.create(line="Barbara", start=a, code="6.69", source="rate")
        for i in range(1, 11):
            PpmReading.objects.create(machine=self.m, line="Barbara", shift=sh, t=a + timedelta(minutes=i), ppm=30, units=6)
        g = filtergoal.filter_goal(sh, a + timedelta(minutes=10, seconds=30))
        self.assertEqual((g["made"], g["goal"], g["perMin"]), (60, 67, 6.69))
        MachineError.objects.filter(source="rate").delete()
        self.assertIsNone(filtergoal.filter_goal(sh, a + timedelta(minutes=11)))
        self.assertIn("hasn't sent its set speed and filter size", filtergoal.why_no_goal(sh))

    def test_a_belt_line_at_stage_2_shows_its_goal_with_or_without_an_mo(self):
        """John Sr set to End Bands: the goal is belt speed over filter size, so the stage doesn't take the chart away."""
        from datakiosk.screen import line_card
        sh = ShiftRun.objects.get(line="Barbara", active=True)
        PpmReading.objects.filter(shift=sh).delete()
        now = timezone.now()
        MachineError.objects.create(machine=self.m, line="Barbara", start=sh.start, code="5.49", source="rate")
        PpmReading.objects.bulk_create([PpmReading(machine=self.m, line="Barbara", shift=sh, t=now - timedelta(minutes=i), ppm=30, units=5, run=True)
                                        for i in range(1, 11)])
        Machine.objects.filter(pk=self.m.pk).update(stage="eb")
        c = Client(HTTP_HX_REQUEST="true")
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        c.post("/kiosk/do/station", {"line": "Barbara"})
        for mo in (sh.mo_id, None):
            ShiftRun.objects.filter(pk=sh.pk).update(mo=mo)
            r = c.get("/kiosk/v/controls").content.decode()
            self.assertIn("Filters made · this shift", r)
            self.assertIn("Shift goal", r)
        self.assertTrue(line_card("Barbara")["goal"])   # and on the wall screen
        self.m.refresh_from_db()
        self.assertTrue(filtergoal.has_goal(self.m))
        self.m.feed_src = {}   # a later-stage machine that isn't a belt line still shows its share of the order
        self.assertFalse(filtergoal.has_goal(self.m))

    def test_freshness_from_the_counter_on_a_belt_line(self):
        self.row("ppm", 30)                             # the speed is sent only when it changes
        self.row("count", 100)
        out, st = machinedata.fetch_feed(self.m, {}, 0)
        self.row("count", 106)
        out, st2 = machinedata.fetch_feed(self.m, st, 200000)   # 3+ minutes on: the counter's rows still come
        self.assertEqual(out["count"], "106")


class AlarmTests(ReportTable):
    def test_events_with_text_and_code_zero(self):
        alarms.collect(self.m, {"extra": {"alarm": "0"}}, None, self.t)   # finds where the table is
        x = None
        x, _ = alarms.collect(self.m, {"extra": {"alarm": "0"}}, x, self.t)
        self.row("alarmText", "1005: REPAIR OPEN 74FC1")
        self.row("alarmText", "0: EMERGENCY STOP")
        self.row("alarmOn", "1005")                     # the code row of the same event: the text row is read instead
        x, _ = alarms.collect(self.m, {"extra": {"alarm": "0"}}, {"evMark": 0}, self.t)
        got = list(MachineError.objects.filter(source="log").values_list("code", "text"))
        self.assertEqual(got, [("1005", "REPAIR OPEN 74FC1"), ("0", "EMERGENCY STOP")])

    def test_code_only_lines(self):
        f = dict(self.m.feed_src["fields"])
        f.pop("alarmText")
        Machine.objects.filter(pk=self.m.pk).update(feed_src={**self.m.feed_src, "fields": f})
        self.m.refresh_from_db()
        self.row("alarmOn", "1203")
        alarms.collect(self.m, {"extra": {}}, {"evMark": 0}, self.t)
        e = MachineError.objects.get(source="log")
        self.assertEqual((e.code, e.text), ("1203", ""))   # no borrowed description

    def test_periods_in_alarm_and_the_current_alarm(self):
        self.row("alarm", "1")
        _, show = alarms.collect(self.m, {"extra": {"alarm": "1"}}, {"evMark": 0}, self.t)
        self.assertEqual(show["text"], alarms.NO_CODE)   # on before the logger started: no event inside
        self.row("alarmText", "1005: REPAIR OPEN 74FC1")
        _, show = alarms.collect(self.m, {"extra": {"alarm": "1"}}, {"evMark": 1}, self.t + timedelta(minutes=1))
        self.assertEqual((show["code"], show["text"]), ("1005", "REPAIR OPEN 74FC1"))
        self.row("alarm", "0")
        _, show = alarms.collect(self.m, {"extra": {"alarm": "0"}}, {"evMark": 2}, self.t + timedelta(minutes=3))
        self.assertEqual(show, {})
        p = MachineError.objects.get(source="alarm")
        self.assertIsNotNone(p.end)

    def test_split(self):
        self.assertEqual(alarms.split("1005: REPAIR OPEN 74FC1"), ("1005", "REPAIR OPEN 74FC1"))
        self.assertEqual(alarms.split("0: E-STOP"), ("0", "E-STOP"))
        self.assertEqual(alarms.split("ODD TEXT"), ("ODD TEXT", ""))

    def test_utc_times(self):
        d = datetime(2026, 12, 14, 17, 27)
        self.assertNotEqual(machinedata.as_time(self.m, d), d.replace(tzinfo=dt_tz.utc))
        self.m.feed_src = {**self.m.feed_src, "utc": True}
        self.assertEqual(machinedata.as_time(self.m, d), d.replace(tzinfo=dt_tz.utc))
        self.assertIsNone(machinedata.as_time(self.m, 42))


class AlarmUseTests(ReportTable):
    def setUp(self):
        super().setUp()
        a = self.t - timedelta(minutes=30)
        self.a = a
        MachineError.objects.create(machine=self.m, line="Barbara", start=a, end=a + timedelta(minutes=12), text="In alarm", source="alarm")
        MachineError.objects.create(machine=self.m, line="Barbara", start=a + timedelta(seconds=5), end=a + timedelta(seconds=5),
                                    code="1005", text="REPAIR OPEN 74FC1", source="log")
        MachineError.objects.create(machine=self.m, line="Barbara", start=a, code="6.69", source="rate")
        MachineError.objects.create(machine=self.m, line="Barbara", start=a + timedelta(minutes=20), end=a + timedelta(minutes=26),
                                    code="24 mm", text="Gap 24 mm, outside 15–20 mm", source="gap")

    def test_attached_to_downtime_operator_picks_the_reason(self):
        d = Downtime.objects.create(line="Barbara", start_time=self.a + timedelta(minutes=1), end_time=self.a + timedelta(minutes=8), minutes=7)
        got = machineerrors.for_downtime([d])[d.id]
        self.assertIn("1005", [e["code"] for e in got])
        self.assertNotIn("rate", [e["src"] for e in got])   # the goal rate is never an error
        d.refresh_from_db()
        self.assertIsNone(d.reason)

    def test_error_log_in_time_order(self):
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        r = c.get("/maintenance/?tab=errors&view=order&machine=Barbara").content.decode()
        self.assertIn("REPAIR OPEN 74FC1", r)
        self.assertIn("In alarm", r)
        self.assertIn("Gap out of range", r)
        self.assertNotIn("6.69", r)

    def test_in_reports(self):
        A = reports.alarm_intel({"level": "plant"}, self.a - timedelta(hours=1), self.t)
        row = next(x for x in A["byLine"] if x["line"] == "Barbara")
        self.assertEqual((row["events"], row["inAlarm"], row["gapMin"]), (1, 12, 6))
        self.assertEqual(A["top"][0]["code"], "1005")

    def test_on_the_screens(self):
        MachineError.objects.filter(source="alarm").update(end=None)
        show = alarms.current(self.m)
        LineState.objects.update_or_create(machine=self.m, defaults={"feed": {"type": "db", "ok": True, "t": 0, "alarm": show, "recipe": "AQ1225",
                                                                              "belt": {"gap": 24, "min": 15, "max": 20, "out": True, "outN": 7, "warn": True}}})
        from datakiosk.screen import line_card
        card = line_card("Barbara")
        self.assertIn("In alarm since", card["alarm"])
        self.assertIn("1005: REPAIR OPEN 74FC1", card["alarm"])
        self.assertTrue(card["gap"]["bad"])
        self.assertEqual(card["recipe"], "AQ1225")


class SettingsTests(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        from plant.models import Person
        self.ctx = engine.Ctx(user=Person.objects.get(pin="9999"))

    def set(self, f, v):
        return engine.execute("lineSet", {"id": "Barbara", "f": f, "v": v}, self.ctx)

    def test_belt_settings(self):
        self.assertTrue(self.set("belt", "belt")["ok"])
        m = Machine.objects.get(name="Barbara")
        self.assertTrue(machinedata.is_belt(m))
        self.assertEqual(belt.cfg(m)["maxGap"], 20)
        self.assertIn("can't be more than the maximum", self.set("belt.minGap", "25")["error"])
        self.assertTrue(self.set("belt.sizeTol", "8")["ok"])
        self.assertTrue(self.set("belt.sizeTol", "")["ok"])            # blank: off
        self.assertIsNone(belt.cfg(Machine.objects.get(name="Barbara"))["sizeTol"])
        self.assertTrue(self.set("feed.utc", True)["ok"])
        self.assertTrue(machinedata.utc_times(Machine.objects.get(name="Barbara")))
        self.set("belt", "ppm")
        self.assertFalse(machinedata.is_belt(Machine.objects.get(name="Barbara")))


class KioskWarningTests(TestCase):
    """The operator sees the alarm, a bad gap, a filter size that doesn't measure up and a recipe that doesn't match."""
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.c = Client(HTTP_HX_REQUEST="true")
        self.c.post("/kiosk/do/station", {"line": "Barbara"})
        self.sh = ShiftRun.objects.get(line="Barbara", active=True)

    def feed(self, **kw):
        LineState.objects.update_or_create(machine=self.sh.machine, defaults={"feed": {"type": "db", "ok": True, "t": 0, **kw}})
        return self.c.get("/kiosk/m/alarms").content.decode()

    def test_alarm_gap_and_size(self):
        from plant.util import ms
        r = self.feed(alarm={"since": ms(timezone.now()), "code": "1005", "text": "REPAIR OPEN 74FC1"},
                      belt={"gap": 24, "min": 15, "max": 20, "out": True, "outN": 6, "warn": True, "sizeOff": True, "filterMm": 249, "measured": 262})
        self.assertIn("is in alarm since", r)
        self.assertIn("1005: REPAIR OPEN 74FC1", r)
        self.assertIn("Gap 24 mm is outside 15–20 mm for 6 filters in a row", r)
        self.assertIn("the belt measures about 262 mm", r)
        r = self.feed(belt={"gap": 24, "min": 15, "max": 20, "out": True, "outN": 2, "warn": False})
        self.assertNotIn("filters in a row", r)

    def test_recipe_against_the_mo(self):
        part = self.sh.mo.part
        self.assertNotIn("Check the recipe", self.feed(recipe=part))
        r = self.feed(recipe="AQ9999")
        self.assertIn(f"has recipe AQ9999 loaded, but MO {self.sh.mo.floor_number} is for {part}", r)
        self.assertNotIn("Check the recipe", self.feed(recipe="12"))   # a recipe number with nothing on file to compare
