"""A machine that was switched off isn't missing data: its silent time logged as downtime or ignored; and Reports for any dates."""
from datetime import date, datetime, timedelta

from django.test import Client, SimpleTestCase
from django.utils import timezone

from hmi import dropouts, engine
from hmi.models import Downtime, MachineError, PpmReading
from reports import engine as reports
from supervisor.build import missing
from supervisor.models import HistoryEdit

from .test_history_builder import BuilderCase
from .test_supervisor import login


class Ranges(SimpleTestCase):
    def per(self, a, b):
        return reports.parse_period(f"range:{a}..{b}")

    def test_days_weeks_and_months(self):
        p = self.per("2026-12-21", "2026-12-30")
        self.assertEqual((p["label"], len(p["children"]), p["children"][0][0], p["children"][-1][1]), ("Dec 21 – Dec 30, 2026", 10, "day:2026-12-21", "12/30"))
        w = self.per("2026-10-01", "2026-12-30")["children"]
        self.assertEqual((w[0][0], w[1][0], w[-1][0]), ("range:2026-10-01..2026-10-04", "week:2026-10-05", "range:2026-12-28..2026-12-30"))
        m = self.per("2025-11-15", "2026-12-30")["children"]
        self.assertEqual((m[0][0], m[1][0], m[-1][0], len(m)), ("range:2025-11-15..2025-11-30", "month:2025-12", "range:2026-12-01..2026-12-30", 14))

    def test_the_parts_make_up_the_whole(self):
        for a, b in (("2026-03-01", "2026-03-20"), ("2026-01-07", "2026-05-02"), ("2024-02-10", "2026-02-28")):
            p = self.per(a, b)
            c = p["children"]
            self.assertEqual((c[0][2], c[-1][3]), (p["start"], p["end"]))
            self.assertTrue(all(x[3] == y[2] for x, y in zip(c, c[1:])))
            self.assertEqual(p["end"], timezone.make_aware(datetime.combine(date.fromisoformat(b) + timedelta(days=1), datetime.min.time())))

    def test_one_day_backwards_and_nonsense(self):
        self.assertEqual(self.per("2026-12-30", "2026-12-30")["key"], "day:2026-12-30")
        self.assertEqual(self.per("2026-12-30", "2026-12-21"), self.per("2026-12-21", "2026-12-30"))
        for bad in ("range:2026-12-30", "range:x..y", "range:2020-01-01..2026-01-01"):
            with self.assertRaises(reports.BadPeriod):
                reports.parse_period(bad)


class SwitchedOff(BuilderCase):
    """The machine is switched off for the last 3 hours of its shift."""
    def setUp(self):
        super().setUp()
        self.off = self.t1 - timedelta(hours=3)
        PpmReading.objects.filter(shift=self.sh, t__gt=self.off).delete()
        PpmReading.objects.filter(line=self.m.name).exclude(shift=self.sh).delete()
        self.sh.refresh_from_db()

    def do(self, name, **p):
        return engine.execute(name, {"id": self.sh.pk, **p}, self.lead)

    def row(self):
        r = reports.report("plant", f"day:{self.day}")
        return next(x for x in r["rows"] if x["label"] == self.m.name), r["total"]

    def test_as_downtime(self):
        self.assertTrue(missing(self.sh))
        self.assertIn("reason", self.do("histGapDown")["error"])
        was, _ = self.row()
        self.assertTrue(was["lowCoverage"])
        self.assertTrue(was["gaps"])
        r = self.do("histGapDown", reason="no operator")
        self.assertTrue(r["ok"], r)
        got = list(Downtime.objects.filter(shift=self.sh, reason="No operator"))
        self.assertTrue(got)
        self.assertTrue(all(d.start_time >= self.off and d.end_time <= self.t1 for d in got))
        self.assertIsNone(missing(self.sh))
        now_, total = self.row()
        self.assertGreater(now_["coverage"], was["coverage"])
        self.assertFalse(any(g["from"] >= self.off.isoformat() for g in now_.get("gaps") or [] if g["to"] <= self.t1.isoformat()))
        self.assertGreater(now_["down"], was["down"] + 60)
        self.assertEqual(now_["avail"], was["avail"])   # it still didn't run
        self.sh.refresh_from_db()
        self.assertGreater(self.sh.down_mins, 60)
        self.assertIn("already", self.do("histGapDown", reason="No operator")["error"])

    def test_ignored(self):
        self.assertIn("Say why", self.do("histGapIgnore")["error"])
        was, _ = self.row()
        n = Downtime.objects.count()
        self.assertTrue(self.do("histGapIgnore", why="Machine off")["ok"])
        self.assertIsNone(missing(self.sh))
        self.assertEqual(Downtime.objects.count(), n)
        now_, _ = self.row()
        self.assertGreater(now_["coverage"], was["coverage"])
        self.assertEqual((now_["avail"], now_["down"]), (was["avail"], was["down"]))
        d = MachineError.objects.get(source="dropout")
        self.assertEqual(HistoryEdit.objects.get(kind="dropout", obj_id=d.pk).why, "Machine off")

    def test_a_dropout_as_downtime(self):
        d = MachineError.objects.create(machine=self.m, line=self.m.name, start=self.off, end=self.t1, source="dropout", text="{}")
        r = engine.execute("dropDown", {"id": d.pk, "reason": "No operator"}, self.lead)
        self.assertTrue(r["ok"], r)
        d.refresh_from_db()
        self.assertEqual(d.code, "ignored")
        self.assertTrue(Downtime.objects.filter(shift=self.sh, reason="No operator").exists())
        self.assertIsNone(missing(self.sh))
        o = MachineError.objects.create(machine=self.m, line=self.m.name, start=self.off, source="dropout", text="{}")
        self.assertIn("still down", engine.execute("dropDown", {"id": o.pk, "reason": "No operator"}, self.lead)["error"])

    def test_the_pages(self):
        c = Client()
        login(c, "9999")
        url = f"/supervisor/build/{self.sh.pk}/"
        s = c.get(url).content.decode()
        self.assertIn("Log it as downtime", s)
        self.assertIn('id="rp-from"', c.get("/reports/").content.decode())
        r = c.get(f"/api/report?period=range:{self.day - timedelta(days=1)}..{self.day}").json()
        self.assertTrue(r["ok"], r)
        self.assertEqual((r["period"]["from"], r["period"]["to"], len(r["buckets"])), ((self.day - timedelta(days=1)).isoformat(), self.day.isoformat(), 2))
        self.assertEqual(r["total"]["units"], c.get(f"/api/report?period=day:{self.day}").json()["total"]["units"])
        c.post(url + "gapdown", {"reason": "No operator"})
        self.assertNotIn("Log it as downtime", c.get(url).content.decode())
        self.assertEqual(dropouts.listed(), [])
