"""The plant's report table (one value per row, read only): what a silent logger, a network outage, a late burst of rows,
an offline inkjet and a code shared by two lines do to the records. Through the ticker, as on the server."""
import json
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.db import connection
from django.test import Client, TestCase

from hmi import alarms, engine, inkjet, machinedata, ticker
from hmi.filtergoal import caught_up, filter_goal
from hmi.models import Downtime, ErrorFix, LineState, MachineError, PpmReading, ShiftRun
from maintenance import errorlog
from plant.demo import seed_demo
from plant.models import Machine, Person, PlantSettings
from plant.util import now

from .test_machinedata import fake_table
from .test_suite import no_planned_time

TAGS = {"ppm": "ppm", "count": "filter_count", "recipe": "recipe", "pleats": "pleats_per_filter", "run": "running", "alarm": "alarm",
        "alarmText": "alarm_text", "auto": "auto_mode", "cpm": "cycles_per_minute"}


class Report(TestCase):
    order, clock = "id", "reporteddatetime"

    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        no_planned_time(self)
        fake_table(self)
        with connection.cursor() as c:
            c.execute("CREATE TABLE report (id INTEGER PRIMARY KEY, source TEXT, reporteddatetime TIMESTAMP, reportedname TEXT, reportedvalue TEXT)")
        self.addCleanup(lambda: connection.cursor().execute("DROP TABLE IF EXISTS report"))
        self.n = 0
        m = Machine.objects.get(name="Barbara")
        m.feed_type, m.count_kind, m.ppm = "db", "lifetime", 300
        m.feed_ppm_field = m.feed_count_field = m.feed_recipe_field = "reportedvalue"
        m.uptime_src = {"type": "feed", "field": "reportedvalue"}
        m.feed_src = {"db": "machines", "table": "report", "orderCol": self.order, "timeCol": self.clock, "utc": True, "pleatsField": "reportedvalue",
                      "slotWhere": {k: [{"col": "source", "val": "BARB_" + v}] for k, v in TAGS.items()},
                      "fields": {k: "reportedvalue" for k in ("alarm", "alarmText", "auto", "cpm")}}
        m.save()
        self.pk = m.pk
        Machine.objects.exclude(pk=m.pk).update(active=False)
        self.t = now().replace(second=0, microsecond=0)
        # one shift the whole test long: its minutes run ahead of the clock, and the demo's shift change (2:30 pm) would start a new log
        day = {"name": "1st shift", "s": self.t - timedelta(hours=12), "e": self.t + timedelta(hours=12), "noShift": False}
        p = mock.patch.object(engine, "machine_window", return_value=day)
        p.start()
        self.addCleanup(p.stop)
        ShiftRun.objects.filter(line="Barbara").update(mo=None, co=None, last_count=None, stop_start=None, state="running", count=0)
        for model in (PpmReading, Downtime, MachineError):
            model.objects.all().delete()
        LineState.objects.filter(machine=m).update(next_tick=self.t, gap=0, feed={})

    @property
    def m(self):
        return Machine.objects.get(pk=self.pk)

    def row(self, tag, v, at=None, line="BARB"):
        self.n += 1
        with connection.cursor() as c:
            c.execute("INSERT INTO report VALUES (%s,%s,%s,'heartbeat',%s)",
                      [self.n, f"{line}_{tag}", (at or self.t).replace(tzinfo=None).isoformat(sep=" "), str(v)])

    def live(self, count, run=1, ppm=300, alarm=0, **more):
        for k, v in {"ppm": ppm, "filter_count": count, "running": run, "alarm": alarm, "recipe": "1247C", "pleats_per_filter": 30, **more}.items():
            self.row(k, v)
        self.minute()

    def minute(self, n=1):
        for _ in range(n):
            ticker._tick_one_minute(self.m, self.t)
            self.t += timedelta(minutes=1)

    def run_(self):
        return ShiftRun.objects.get(line="Barbara", active=True)

    def feed(self):
        return LineState.objects.get(machine_id=self.pk).feed


class SilenceTests(Report):
    def test_a_silent_minute_is_missing_not_the_last_value_again(self):
        for i in range(3):
            self.live(100 + 10 * i)
        self.minute(5)
        self.assertEqual(PpmReading.objects.count(), 3)
        self.assertFalse(self.feed()["ok"])
        self.live(170)
        self.assertEqual(PpmReading.objects.count(), 4)
        self.assertEqual(self.run_().count, 70)     # the counter went on meanwhile: nothing lost

    def test_a_stop_ends_where_the_data_does(self):
        self.live(100)
        self.live(100, run=0, ppm=0)
        self.live(100, run=0, ppm=0)
        self.minute(20)
        self.live(100)
        self.assertEqual([round(d.minutes) for d in Downtime.objects.all()], [2])

    def test_old_rows_when_reading_starts(self):
        two_days = self.t - timedelta(days=2)
        for k, v in (("ppm", 300), ("running", 1), ("filter_count", 5)):
            self.row(k, v, two_days)
        self.minute(5)
        self.assertEqual(PpmReading.objects.count(), 0)

    def test_minutes_the_server_missed_arent_given_the_reading_of_now(self):
        self.live(100)
        self.live(110)
        for k, v in (("ppm", 0), ("filter_count", 150), ("running", 0)):
            self.row(k, v)
        ticker.tick_machines(self.t + timedelta(minutes=3))
        got = list(PpmReading.objects.order_by("t").values_list("t", "units", "run"))
        self.assertEqual(len(got), 3)
        self.assertEqual(got[-1][1:], (40, False))
        self.assertGreaterEqual(got[-1][0], self.t + timedelta(minutes=2))   # (the newest minute, not the oldest)

    def test_a_late_burst_is_neither_lost_nor_a_gain_in_speed(self):
        c = 14_000_000
        for _ in range(5):
            self.live(c)
            c += 10
        self.minute(20)
        for k in range(20):    # what was held arrives together
            self.row("filter_count", c + 10 * k)
        c += 200
        self.live(c)
        g = filter_goal(self.run_(), self.t)
        self.assertEqual(self.run_().count, 250)
        self.assertEqual((g["made"], g["goal"]), (250, 260))   # 6 minutes at 10, and the outage's 200 taken as made at goal
        self.assertLessEqual(PpmReading.objects.order_by("-t").first().ppm, 300)

    def test_caught_up(self):
        self.assertEqual(caught_up(10, 10, 0), 10)
        self.assertEqual(caught_up(10, 0, 20), 10)       # nothing made while it was silent: not counted as lost either
        self.assertEqual(caught_up(10, 210, 20), 210)
        self.assertEqual(caught_up(10, 500, 20), 210)    # no more than the goal makes in that time

    def test_manual_mode_and_cycles(self):
        self.live(1, auto_mode=0, cycles_per_minute="6.5")
        f = self.feed()
        self.assertEqual((f["manual"], f["cpm"]), (True, 6.5))
        self.live(1, auto_mode=1)
        self.assertFalse(self.feed()["manual"])
        c = Client(HTTP_HX_REQUEST="true")
        c.post("/kiosk/do/station", {"line": "Barbara"})
        page = c.get("/kiosk/v/controls").content.decode()
        self.assertIn("6.5/min", page)
        self.assertNotIn("In manual", page)


class AlarmTimeTests(Report):
    def lamp(self):
        return [(round((e.end - e.start).total_seconds()) if e.end else None) for e in MachineError.objects.filter(source="alarm").order_by("start")]

    def test_no_time_in_alarm_while_silent(self):
        self.live(1)
        self.live(1, alarm=1, alarm_text="0: EMERGENCY STOP: DOOR")
        self.assertEqual(alarms.current(self.m)["code"], "0")
        self.minute(30)
        self.assertEqual(self.feed()["alarm"], {})
        self.live(1, alarm=1)
        self.live(1, alarm=0)
        self.assertTrue(all(s is not None and s <= 60 for s in self.lamp()), self.lamp())
        e = MachineError.objects.get(source="log")
        self.assertEqual((e.code, e.text), ("0", "EMERGENCY STOP: DOOR"))

    def test_an_alarm_shorter_than_a_minute(self):
        self.live(1)
        self.row("alarm", 1, self.t - timedelta(seconds=50))
        self.row("alarm", 0, self.t - timedelta(seconds=20))
        self.live(1)
        self.assertEqual(self.lamp(), [30])

    def test_two_alarms_in_the_same_second(self):
        self.live(1)
        self.row("alarm_text", "113: Absence of air pressure")
        self.live(1)
        self.row("alarm_text", "114: Glue level", self.t - timedelta(minutes=1))   # (the same time as the one read before it)
        self.live(1)
        self.assertEqual(list(MachineError.objects.filter(source="log").order_by("id").values_list("code", flat=True)), ["113", "114"])


class ByIdTests(Report):
    order, clock = "reporteddatetime", ""

    def test_the_button_switches_every_line_on_the_table(self):
        self.live(100)
        self.assertEqual(machinedata.by_id(self.m), ("id", "reporteddatetime"))
        ctx = engine.Ctx(user=Person.objects.get(pin="9999"))
        self.assertNotIn("error", engine.execute("feedById", {"id": "Barbara"}, ctx))
        self.assertEqual((self.m.feed_src["orderCol"], self.m.feed_src["timeCol"]), ("id", "reporteddatetime"))
        self.assertIsNone(machinedata.by_id(self.m))
        self.live(110)
        self.assertEqual(self.run_().count, 10)          # the count goes on
        self.assertIn("error", engine.execute("feedById", {"id": "Barbara"}, ctx))


class StreamTests(Report):
    def test_each_input_newest_first(self):
        self.live(100)
        self.live(110)
        r = machinedata.stream(self.m, 5)
        self.assertEqual((r["err"], len(r["rows"])), ("", 5))
        ids = [int(x["vals"][0]) for x in r["rows"]]
        self.assertEqual(ids, sorted(ids, reverse=True))


class InkjetTagTests(Report):
    def setUp(self):
        super().setUp()
        self.ctx = engine.Ctx(user=Person.objects.get(pin="9999"))
        for k, v in (("label", "3047"), ("prints_as", "3047 12/24/26"), ("count", 500), ("online", 1), ("status_code", 200),
                     ("status", "print inhibited: printer ready"), ("ink", 7), ("makeup", 1), ("upside_down", 1)):
            self.row("inkjet_" + k, v)
        r = engine.execute("inkjetSet", {"m": "Barbara", "db": "machines", "table": "report", "order": "id", "key": "source", "value": "reportedvalue",
                                         "tags": "BARB_inkjet_", "transit": "3"}, self.ctx)
        self.assertNotIn("error", r)

    def read(self):
        cache.delete("inkjet:Barbara")
        return inkjet.read("Barbara", engine.config())

    def test_every_value_from_its_own_rows(self):
        r = self.read()
        self.assertEqual(r["v"], {"job": "3047", "message": "3047 12/24/26", "count": "500", "ink": "7", "makeup": "1", "orient": "1",
                                  "status": "On, not printing"})
        self.assertEqual((r["ok"], r["orient"], r["lowInk"], r["lowMakeup"], r["fault"]), (True, "down", False, True, ""))

    def test_status_codes(self):
        for code, words, want in ((0, "ready", ("", "")), (105, "ink low", ("ink low", "")), (210, "print inhibited: cover open", ("", "print inhibited: cover open"))):
            self.row("inkjet_status_code", code)
            self.row("inkjet_status", words)
            r = self.read()
            self.assertEqual((r["warning"], r["fault"]), want)

    def test_mounted_upside_down(self):
        cfg = PlantSettings.load().config
        cfg["inkjet"]["Barbara"].update(up="1", down="0")
        self.assertEqual(inkjet._read_tags("Barbara", inkjet.setting(cfg, "Barbara"))["orient"], "up")

    def test_offline_checks_nothing_and_leaves_the_line_alone(self):
        self.live(100)
        self.row("inkjet_online", 0)
        r = self.read()
        self.assertEqual((r["ok"], r["offline"]), (False, True))
        sh = self.run_()
        sh.count = 100
        for _ in range(5):
            sh.count += 10
            self.assertIsNone(inkjet.watch(sh, engine.config(), self.t))   # no "not printed" for filters it can't tell about
        self.live(110)
        self.assertTrue(PpmReading.objects.order_by("-t").first().run)
        c = Client(HTTP_HX_REQUEST="true")
        c.post("/kiosk/do/station", {"line": "Barbara"})
        self.assertIn("OFFLINE", c.get("/kiosk/v/controls").content.decode())

    def test_silent_is_offline(self):
        self.assertTrue(self.read()["ok"])
        import time
        with mock.patch("time.time", return_value=time.time() + 400):
            self.assertIn("sent nothing for", self.read()["err"])

    def test_a_tag_never_sent_doesnt_read_the_whole_table(self):
        """Only the newest rows are looked through, by id: on 119 million rows with no index on the tags, looking for one
        that isn't there held up every kiosk page."""
        self.row("inkjet_label", "4062HP")
        self.row("inkjet_count", 5)
        self.row("inkjet_count", 7)
        from django.test.utils import CaptureQueriesContext
        want = [f"BARB_inkjet_{x}" for x in ("label", "count", "never_sent")]
        with CaptureQueriesContext(connection) as q:
            got = machinedata.latest_tags("machines", "report", "source", "reportedvalue", want, "reporteddatetime")
        self.assertEqual({k: str(v[0]) for k, v in got.items()}, {want[0]: "4062HP", want[1]: "7"})
        reads = [x["sql"] for x in q.captured_queries if "FROM" in x["sql"] and "report" in x["sql"]]
        self.assertTrue(all("MAX(" in x or "IN (" in x for x in reads), reads)
        with mock.patch.object(machinedata, "TAG_WINDOW", 1):       # older than the window: not sent lately
            self.assertEqual(set(machinedata.latest_tags("machines", "report", "source", "reportedvalue", want, "id")), {want[1]})

    def test_the_button_uses_the_lines_own_tags(self):
        import re
        from html import unescape
        engine.execute("inkjetSet", {"m": "Barbara", "off": "1"}, self.ctx)
        Machine.objects.filter(pk=self.pk).update(code="STAGE1")   # (an S2K code isn't a tag: two lines can share it)
        c = Client()
        c.post("/api/hmi/login", '{"pin": "9999"}', content_type="application/json")
        page = lambda: c.get("/kiosk/v/setup?tab=machines", HTTP_HX_REQUEST="true").content.decode()   # noqa: E731
        html = page()
        self.assertIn("Read BARB_inkjet_… from report</button>", html)
        self.assertNotIn("STAGE1_inkjet", html)
        sent = json.loads(re.search(r"hx-vals='([^']*inkjetSet[^']*BARB_inkjet_[^']*)'", html)[1].replace("\\u005F", "_"))
        self.assertNotIn("error", engine.execute("inkjetSet", {k: unescape(v) for k, v in sent.items() if k != "c"}, self.ctx))
        self.assertEqual(self.read()["v"]["job"], "3047")
        self.assertNotIn("from report</button>", page())           # set up now: no button

    def test_no_button_without_a_tag_or_an_inkjet(self):
        m = self.m
        self.assertEqual(inkjet.from_wiring(m)["tags"], "BARB_inkjet_")
        m.feed_src["slotWhere"]["count"][0]["val"] = "TONE_filter_count"   # its tags don't agree
        self.assertIsNone(inkjet.from_wiring(m))
        m = self.m
        for f in m.feed_src["slotWhere"].values():
            f[0]["val"] = f[0]["val"].replace("BARB", "JSR")               # no inkjet on this line
        self.assertIsNone(inkjet.from_wiring(m))
        m = self.m
        m.feed_src["slotWhere"] = {}
        self.assertIsNone(inkjet.from_wiring(m))

    def test_set_up_rules(self):
        r = engine.execute("inkjetSet", {"m": "Barbara", "table": "report", "order": "id", "tags": "X_"}, self.ctx)
        self.assertIn("error", r)


class SameCodeTests(TestCase):
    def test_a_code_belongs_to_its_line(self):
        cache.clear()
        seed_demo(reset=True)
        MachineError.objects.all().delete()
        t = now()
        for line, text, h in (("Barbara", "Z old wording", 5), ("Barbara", "Absence of air pressure", 1), ("Salvatore", "Glue tank low", 1)):
            MachineError.objects.create(line=line, start=t - timedelta(hours=h), end=t, code="113", text=text, source="log")
        ErrorFix.objects.create(code="113", line="Salvatore", fix="Refilled the glue", by="x", t=t)
        rows = {r["line"]: r for r in errorlog.codes(t)}
        self.assertEqual((rows["Barbara"]["text"], rows["Barbara"]["fixes"], rows["Salvatore"]["fixes"]), ("Absence of air pressure", 0, 1))
        self.assertIsNone(errorlog.suggestion("113", "Barbara"))
        self.assertEqual(errorlog.suggestion("113", "Salvatore").fix, "Refilled the glue")
        self.assertEqual(errorlog.master("Barbara")["Barbara"][0]["text"], "Absence of air pressure")
        ErrorFix.objects.create(code="113", line="", fix="Any line", by="x", t=t)
        self.assertEqual(errorlog.suggestion("113", "Barbara").fix, "Any line")
        c = Client()
        c.post("/api/hmi/login", '{"pin": "9999"}', content_type="application/json")
        page = c.get("/maintenance/?tab=errors&code=113&on=Barbara").content.decode()
        self.assertIn("The same code on other lines", page)
        self.assertLess(page.index("Any line"), page.index("Refilled the glue"))
        from reports.engine import alarm_intel
        top = alarm_intel({"level": "plant"}, t - timedelta(hours=8), t + timedelta(minutes=1))["top"]
        self.assertEqual(sorted((x["lines"][0], x["text"]) for x in top), [("Barbara", "Absence of air pressure"), ("Salvatore", "Glue tank low")])


class GoalLookups(TestCase):
    def test_the_filter_is_looked_up_once_for_the_shift(self):
        """Not once a minute: the run screen got slower the longer the shift ran."""
        seed_demo(reset=True)
        sh = ShiftRun.objects.get(line="Barbara", active=True)
        self.assertGreater(PpmReading.objects.filter(shift=sh).count(), 30)
        from plant.util import part_spec
        with mock.patch("hmi.filtergoal.part_spec", side_effect=part_spec) as look:
            self.assertTrue(filter_goal(sh, now()))
        self.assertEqual(look.call_count, 1)
