"""Supervisor › Pi dropouts (hmi/dropouts.py): spotting a Pi that stopped, and loading what it kept."""
from datetime import timedelta, timezone as dt_tz
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.utils import timezone

from hmi import dropouts, engine, machineerrors
from hmi.models import Downtime, MachineError, PpmReading
from plant.models import Machine, PlantSettings
from supervisor.models import HistoryEdit

from .test_report_table import Report
from .test_supervisor import login

HEAD = "reporteddatetime,source,reportedname,reportedvalue,utc,submitted_at,aps_id,clock_ok"


class Dropouts(Report):
    def setUp(self):
        super().setUp()
        self.runs = 0
        self.t = self.t - timedelta(minutes=30)   # (the file's times must be in the past)
        sh = self.run_()
        sh.start = self.t - timedelta(minutes=5)
        sh.save()
        from hmi.models import LineState
        LineState.objects.filter(machine_id=self.pk).update(next_tick=self.t)
        self.old = mock.patch.object(dropouts, "KEPT_SINCE", self.t - timedelta(days=1))
        self.old.start()
        self.addCleanup(self.old.stop)

    def do(self, name, **p):
        from plant.models import Person
        return engine.execute(name, p, engine.Ctx(user=Person.objects.get(pin="9999")))

    def beat(self, count=None, line="BARB", **more):
        """A minute's look with the Pi reporting."""
        self.runs += 10
        self.row("run_seconds", self.runs, line=line)
        if count is not None:
            self.row("lifetime_count", count, line=line)
        for k, v in more.items():
            self.row(k, v, line=line)
        dropouts.watch(self.t)
        self.t += timedelta(minutes=1)

    def quiet(self, n=1, **more):
        for _ in range(n):
            for k, v in more.items():
                self.row(k, v)
            dropouts.watch(self.t)
            self.t += timedelta(minutes=1)

    def drops(self, line="Barbara"):
        return list(MachineError.objects.filter(source="dropout", line=line).order_by("start"))

    def csv(self, rows, **over):
        out = [HEAD]
        for t, tag, v in rows:
            r = {"name": "heartbeat", "sub": "", "ok": "yes", "line": "BARB", **over}
            u = t.astimezone(dt_tz.utc)
            out.append(f'{timezone.localtime(t):%Y-%m-%d %H:%M:%S},{r["line"]}_{tag},{r["name"]},{v},{u:%Y-%m-%d %H:%M:%S},{r["sub"]},,{r["ok"]}')
        return "\n".join(out)

    def kept(self, a, n, start, step=10, ppm=300, run=1):
        """What the Pi kept of n minutes after a: two counts a minute, the counter going up `step` in each minute."""
        out = []
        for i in range(n):
            for s, c in ((5, start + step * i), (55, start + step * (i + 1))):
                t = a + timedelta(minutes=i, seconds=s)
                out += [(t, "ppm", ppm), (t, "running", run), (t, "recipe", "1247C"), (t, "pleats_per_filter", 30), (t, "filter_count", c)]
        return out


class Watching(Dropouts):
    def test_a_silent_pi_is_a_dropout_from_when_it_was_last_heard_until_it_is_back(self):
        self.beat(1000)
        last = self.t
        self.beat(1000)
        self.quiet()
        self.assertEqual(self.drops(), [])   # one minute is not a dropout
        self.quiet(4)
        d, = self.drops()
        self.assertEqual((d.start, d.end), (last, None))
        back = self.t
        self.beat(1250)
        d, = self.drops()
        self.assertEqual((d.start, d.end), (last, back))
        x, = dropouts.listed()
        self.assertEqual((x["made"], x["code"], x["down"]), (250, "BARB", False))

    def test_an_idle_machine_that_still_reports_is_not_a_dropout(self):
        for _ in range(6):
            self.beat(1000)
        self.assertEqual(self.drops(), [])

    def test_the_limit_is_a_rule(self):
        st = PlantSettings.objects.get(pk=1)
        st.config["rules"]["dropoutMin"] = 5
        st.save()
        self.beat(1)
        self.quiet(4)
        self.assertEqual(self.drops(), [])
        self.quiet(2)
        self.assertEqual(len(self.drops()), 1)

    def test_a_line_that_never_reported_is_not_watched_and_a_table_that_cannot_be_read_says_nothing(self):
        self.quiet(5)
        self.assertEqual(self.drops(), [])
        self.beat(1)
        with mock.patch("hmi.machinedata.latest_tags", side_effect=engine.integrations.ConnError("down")):
            for _ in range(5):
                with self.assertRaises(engine.integrations.ConnError):
                    dropouts.watch(self.t)
                self.t += timedelta(minutes=1)
        self.beat(1)
        self.assertEqual(self.drops(), [])

    def two(self):
        m = self.m
        o = Machine.objects.exclude(pk=m.pk).first()
        o.active, o.feed_type, o.feed_ppm_field = True, "db", m.feed_ppm_field
        o.feed_src = {**m.feed_src, "slotWhere": {"ppm": [{"col": "source", "val": "TONE_ppm"}]}}
        o.save()
        return o

    def test_each_line_is_watched_by_itself_and_all_together_points_at_the_network(self):
        o = self.two()
        self.row("run_seconds", 1, line="TONE")
        self.beat(1)
        for i in range(4):
            self.beat(1)
        self.assertEqual((len(self.drops()), len(self.drops(o.name))), (0, 1))
        self.assertFalse(dropouts.listed()[0]["all"])
        self.row("run_seconds", 2, line="TONE")
        self.beat(1)
        self.quiet(4)
        self.assertEqual([x["all"] for x in dropouts.listed(open_only=True)], [True, True])

    def test_an_inkjet_still_counting_means_the_machine_is_off(self):
        self.beat(1, inkjet_count=5)
        self.quiet(5)
        self.assertFalse(dropouts.listed()[0]["ink"])
        self.quiet(3, inkjet_count=5)
        self.assertTrue(dropouts.listed()[0]["ink"])

    def test_it_is_not_a_machine_error(self):
        self.beat(1)
        self.quiet(4)
        self.assertFalse(MachineError.objects.exclude(source__in=machineerrors.HIDDEN).exists())

    def test_ignoring_needs_a_reason_and_can_be_taken_back(self):
        self.beat(1)
        self.quiet(4)
        d, = self.drops()
        self.assertIn("Say why", self.do("dropIgnore", id=d.pk)["error"])
        self.assertTrue(self.do("dropIgnore", id=d.pk, why="Machine off")["ok"])
        self.assertEqual(dropouts.listed(open_only=True), [])
        self.assertEqual(HistoryEdit.objects.get(kind="dropout").why, "Machine off")
        self.beat(1)
        self.assertEqual(self.drops()[0].code, "ignored")   # and stays so once it's back
        self.assertTrue(self.do("dropIgnore", id=d.pk, undo="1")["ok"])
        self.assertEqual(self.drops()[0].code, "")

    def test_the_page(self):
        c = Client()
        login(c, "9999")
        self.beat(1)
        self.quiet(4)
        with mock.patch.object(dropouts.timezone, "now", return_value=self.t):
            s = c.get("/supervisor/dropouts/").content.decode()
            self.assertIn("still down", s)
            self.assertIn("whether the machine is on", s)
            self.assertNotIn("paste this", s)
            self.assertIn("hasn't reported since", c.get("/supervisor/").content.decode())
            self.beat(5)
            s = c.get("/supervisor/dropouts/").content.decode()
            self.assertIn("On the BARB Pi, paste this", s)
            d, = self.drops()
            w = lambda t: timezone.localtime(t).strftime("%Y-%m-%d %H:%M")
            self.assertIn(f'local_log.py export &quot;{w(d.start - timedelta(minutes=5))}&quot; &quot;{w(d.end + timedelta(minutes=5))}&quot;', s)
            self.assertEqual(s.count("data-copy="), 2)
            self.assertIn("Paste the scp line", s)
            with mock.patch.object(dropouts, "KEPT_SINCE", self.t):   # before the Pis kept a record
                s = c.get("/supervisor/dropouts/").content.decode()
            self.assertIn("can't be recovered", s)
            self.assertNotIn("paste this", s)
            r = c.post("/supervisor/dropouts/", {"file": SimpleUploadedFile("x.csv", b"a,b\n1,2")})
            self.assertIn("isn&#x27;t the Pi", r.content.decode())


class Importing(Dropouts):
    def gap(self, n=5, jump=True):
        """3 minutes of data, n with none, then the counter where it got to meanwhile. Returns when it stopped."""
        for i in range(3):
            self.live(1000 + 10 * i)
        a = self.t - timedelta(minutes=1)
        self.minute(n)
        self.live(1020 + 10 * n + 10 if jump else 1030)
        return a

    def units(self):
        return list(PpmReading.objects.filter(line="Barbara").order_by("t").values_list("units", flat=True))

    def test_the_missing_minutes_are_filled_and_the_filters_are_not_counted_twice(self):
        a = self.gap()
        before = self.run_()
        self.assertEqual((before.count, self.units()[-1]), (80, 60))   # the whole jump, in the first minute back
        text = self.csv(self.kept(a, 5, 1020))
        r = self.do("dropImport", text=text)
        self.assertTrue(r["ok"], r)
        self.assertIn("5 minutes filled in, 50 filters", r["msg"])
        self.assertEqual(self.units(), [0, 10, 10, 10, 10, 10, 10, 10, 10])
        self.assertEqual(self.run_().count, 80)
        self.assertEqual(set(PpmReading.objects.values_list("recipe", flat=True)), {"1247C"})
        # the same file again changes nothing
        r = self.do("dropImport", text=text)
        self.assertIn("nothing new", r["msg"])
        self.assertEqual((sum(self.units()), PpmReading.objects.count(), self.run_().count), (80, 9, 80))

    def test_a_later_file_that_still_holds_an_earlier_dropout_fills_only_the_new_one(self):
        a = self.gap()
        first = self.kept(a, 5, 1020)
        self.do("dropImport", text=self.csv(first))
        self.live(1090)
        b = self.t - timedelta(minutes=1)
        self.minute(4)
        self.live(1140)
        r = self.do("dropImport", text=self.csv(first + self.kept(b, 4, 1090)))
        self.assertIn("4 minutes filled in, 40 filters", r["msg"])   # not what ran between the two dropouts
        self.assertEqual(self.units()[-6:], [10, 10, 10, 10, 10, 10])
        self.assertEqual(sum(self.units()), self.run_().count)

    def test_a_gap_that_is_still_open_waits(self):
        for i in range(3):
            self.live(1000 + 10 * i)
        a = self.t - timedelta(minutes=1)
        self.minute(3)
        r = self.do("dropImport", text=self.csv(self.kept(a, 3, 1020)))
        self.assertIn("are waiting", r["msg"])
        self.assertEqual(PpmReading.objects.count(), 3)

    def test_filters_nothing_counted_are_added(self):
        a = self.gap(jump=False)   # the counter came back without the jump (reset meanwhile)
        r = self.do("dropImport", text=self.csv(self.kept(a, 5, 1020)))
        self.assertIn("50 filters", r["msg"])
        self.assertEqual((sum(self.units()), self.run_().count), (80, 80))

    def test_a_stop_in_the_missing_time_is_logged_as_downtime(self):
        a = self.gap(n=6, jump=False)
        self.do("dropImport", text=self.csv(self.kept(a, 6, 1020, step=0, ppm=0, run=0)))
        d = Downtime.objects.get(line="Barbara")
        self.assertEqual(d.minutes, 6)

    def test_what_is_left_out(self):
        a = self.gap()
        rows = self.kept(a, 5, 1020)
        self.assertIn("already in aps.dev", self.do("dropImport", text=self.csv(rows, sub="2026-12-30 13:00:00"))["data"]["notes"][0])
        self.assertIn("isn't set up", self.do("dropImport", text=self.csv(rows, line="SALV"))["data"]["notes"][0])
        r = self.do("dropImport", text=self.csv([(a, "pi_event", "lost the network")], name="event"))
        self.assertIn("lost the network", r["data"]["events"][0])
        bad = self.csv(rows, ok="no")
        self.assertIn("wasn't sure of its clock", self.do("dropImport", text=bad)["data"]["notes"][0])
        self.assertEqual(PpmReading.objects.count(), 4)
        self.assertIn("5 minutes filled in", self.do("dropImport", text=bad, trust=True)["msg"])

    def test_the_alarms_come_in_once_and_the_dropout_is_marked(self):
        MachineError.objects.create(machine=self.m, line="Barbara", start=self.t + timedelta(minutes=2), end=self.t + timedelta(minutes=8), source="dropout")
        a = self.gap()
        text = self.csv(self.kept(a, 5, 1020) + [(a + timedelta(minutes=2, seconds=7), "alarm_text", "1005: REPAIR OPEN")])
        self.do("dropImport", text=text)
        self.do("dropImport", text=text)
        self.assertEqual(self.drops()[0].code, "imported")
        self.assertEqual(MachineError.objects.filter(source="log", code="1005").count(), 1)

    def test_a_finished_log_keeps_its_count_and_gets_its_uptime(self):
        a = self.gap()
        sh = self.run_()
        engine.close_log(sh, self.t)
        n = engine.ShiftRun.objects.get(pk=sh.pk).count
        self.do("dropImport", text=self.csv(self.kept(a, 5, 1020)))
        sh.refresh_from_db()
        self.assertEqual((sh.count, n), (80, 80))
        self.assertTrue(HistoryEdit.objects.filter(kind="log", obj_id=sh.pk, field="Pi data imported").exists())

    def test_each_value_goes_to_the_shift_it_was_read_in(self):
        """The dropout runs over a shift change, and a whole shift passes with no log: loaded later, each part lands in its own shift."""
        a = self.gap(n=0)
        old = self.run_()
        PpmReading.objects.filter(t__gt=a).delete()
        engine.ShiftRun.objects.filter(pk=old.pk).update(count=20, active=False, end=a + timedelta(minutes=3), state="idle")
        cut = a + timedelta(minutes=6)
        new = engine.ShiftRun.objects.create(machine=self.m, line="Barbara", shift_name="3rd shift", start=cut, active=True, state="running", count=0)
        PpmReading.objects.create(machine=self.m, line="Barbara", shift=new, t=a + timedelta(minutes=10), ppm=300, units=0, run=True)
        names = lambda m, t: {"name": "1st shift" if t < a + timedelta(minutes=3) else "2nd shift" if t < cut else "3rd shift",
                              "s": a - timedelta(hours=1), "e": cut if t < cut else cut + timedelta(hours=8), "noShift": False}
        with mock.patch.object(engine, "machine_window", side_effect=names):
            r = self.do("dropImport", text=self.csv(self.kept(a, 9, 1020)))
        self.assertTrue(r["ok"], r)
        got = [(x["shift"], x["mins"], x["rows"], x["made"]) for x in r["data"]["shifts"]]
        self.assertEqual([x[1:] for x in got], [(3, 30, 30), (3, 30, 30), (3, 30, 30)])
        self.assertEqual([x[0] for x in got][1:], ["2nd shift", "3rd shift"])
        counts = {x.pk: x.count for x in engine.ShiftRun.objects.filter(pk__in=[y["id"] for y in r["data"]["shifts"]])}
        self.assertEqual([counts[x["id"]] for x in r["data"]["shifts"]], [50, 30, 30])

    def test_a_jump_counted_in_a_later_piece_of_the_log_moves_back(self):
        a = self.gap()
        old = self.run_()
        back = a + timedelta(minutes=5)
        engine.ShiftRun.objects.filter(pk=old.pk).update(count=20, active=False, end=back, state="idle")
        new = engine.ShiftRun.objects.create(machine=self.m, line="Barbara", shift_name="2nd shift", start=back, active=True, state="running", count=60)
        PpmReading.objects.filter(t__gt=back).update(shift=new)
        self.do("dropImport", text=self.csv(self.kept(a, 5, 1020)))
        old.refresh_from_db()
        new.refresh_from_db()
        self.assertEqual((old.count, new.count), (70, 10))

    def test_an_mo_run_gets_what_was_made_in_its_time(self):
        from hmi.models import MoRun
        a = self.gap(jump=False)
        sh = self.run_()
        engine.close_log(sh, self.t)
        MoRun.objects.filter(shift=sh).delete()
        r = MoRun.objects.create(shift=sh, line="Barbara", mo="X1", item="P", qty=20, start_time=sh.start, end_time=a + timedelta(minutes=2))
        self.do("dropImport", text=self.csv(self.kept(a, 5, 1020)))
        r.refresh_from_db()
        self.assertEqual(r.qty, 40)

    def test_a_count_corrected_by_hand_stays(self):
        a = self.gap()
        sh = self.run_()
        engine.close_log(sh, self.t)
        engine.ShiftRun.objects.filter(pk=sh.pk).update(count=95)
        r = self.do("dropImport", text=self.csv(self.kept(a, 5, 1020)))
        sh.refresh_from_db()
        self.assertEqual((sh.count, r["data"]["shifts"][0]["typed"]), (95, True))
