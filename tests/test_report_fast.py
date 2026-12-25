"""Reports: the records are read once (reports/facts.py), and the figures are still exactly the database's."""
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.db.models import Count, Q, Sum
from django.test import Client, TestCase

from hmi import engine as hmi
from hmi.models import Downtime, MoRun, PlannedTime, PpmReading, QCCheck, ShiftRun
from hmi.startup import ran_in_startup
from plant.demo import seed_demo
from plant.models import Machine
from reports import engine, facts, views
from tests.test_platform import at, login

MONTH = "month:2026-03"


class Base(TestCase):
    def setUp(self):
        cache.clear()
        hmi._planned_cache.clear()
        facts._kept.clear()
        views._last.clear()
        seed_demo(reset=True)
        for model in (PpmReading, Downtime, MoRun, QCCheck):
            model.objects.all().delete()
        self.bar, self.sal = Machine.objects.get(name="Barbara"), Machine.objects.get(name="Salvatore")
        self.logs = []
        for d in (3, 4, 5):
            for m, who in ((self.bar, "Ann"), (self.sal, "")):
                sh = ShiftRun.objects.create(machine=m, line=m.name, shift_name="2nd shift", user_name=who, start=at(2026, 3, d, 20), active=False)
                self.logs.append(sh)
                a = sh.start
                PlannedTime.objects.create(shift=sh, line=m.name, start=a, end=a + timedelta(minutes=9), kind="Start-up")
                PpmReading.objects.bulk_create([PpmReading(
                    machine=m, line=m.name, shift=sh if i % 50 else None, t=a + timedelta(minutes=i), ppm=(150 + i % 7) if i % 9 else 0, units=(i % 5) if i % 9 else 0,
                    run=bool(i % 9), planned=i < 12, pleats=30 if i % 2 else 42, recipe="A" if i < 200 else "") for i in range(360)])   # to 2 am the next day
                for k in range(3):
                    MoRun.objects.create(shift=sh, line=m.name, mo=f"30{d}{k}", item="1247C", qty=300, scrap=k,
                                         start_time=a + timedelta(minutes=117 * k, seconds=20), end_time=a + timedelta(minutes=117 * (k + 1), seconds=20))
                Downtime.objects.create(shift=sh, line=m.name, mo="1", start_time=a + timedelta(minutes=230), end_time=a + timedelta(minutes=250), minutes=20, reason="Jam")
                QCCheck.objects.create(shift=sh, line=m.name, t=a + timedelta(minutes=239), item="x", by="x", passed=d != 4)


class SameFiguresTests(Base):
    def test_against_the_database(self):
        r = engine.report("plant", MONTH)
        per = engine.parse_period(MONTH)
        parts = [(r["total"], Q(t__gte=per["start"], t__lt=per["end"]))]
        parts += [(row, Q(line=row["label"], t__gte=per["start"], t__lt=per["end"])) for row in r["rows"] if row["label"] in ("Barbara", "Salvatore")]
        parts += [(b, Q(t__gte=x[2], t__lt=x[3])) for b, x in zip(r["buckets"], per["children"]) if not b.get("future")]
        for got, q in parts:
            x = PpmReading.objects.filter(q).aggregate(u=Sum("units"), seen=Count("id", filter=Q(run=True) | Q(planned=False)), going=Count("id", filter=Q(run=True)),
                                                      up=Count("id", filter=ran_in_startup()))
            self.assertEqual((got["units"], got["obs"]), (x["u"] or 0, x["seen"]))
            if "runStart" in got:
                self.assertEqual((got["run"], got["runStart"]), (x["going"], x["up"]))
        self.assertGreater(r["total"]["runStart"], 0)
        self.assertEqual([b["units"] > 0 for b in r["buckets"][1:7]], [False, True, True, True, True, False])   # shared out at midnight
        self.assertEqual(sum(b["down"] for b in r["buckets"] if not b.get("future")), r["total"]["down"])
        self.assertEqual((r["total"]["qc"], sum(b["qcFail"] for b in r["buckets"] if not b.get("future"))), (6, 2))

    def test_throughput_run_by_run(self):
        r = engine.report("line:Barbara", MONTH)
        made = run = 0
        for x in MoRun.objects.filter(line="Barbara"):   # every reading in an MO run, once
            q = PpmReading.objects.filter(line="Barbara", t__gte=x.start_time, t__lt=x.end_time)
            made += q.aggregate(u=Sum("units"))["u"]
            run += q.filter(run=True).count()
        self.assertEqual([(p["units"], p["run"]) for p in r["total"]["byPart"]], [(made, run)])

    def test_operator_rows_add_up(self):
        r = engine.report("plant", MONTH, by="operator")   # readings with no log, and logs with nobody on them, are one row
        self.assertEqual(sum(x["units"] for x in r["rows"]), r["total"]["units"])
        self.assertEqual({x["who"] for x in r["rows"]}, {"Ann", engine.NOBODY})
        one = engine.report("plant", MONTH, who="Ann")
        self.assertEqual(one["total"]["units"], PpmReading.objects.filter(shift__user_name="Ann").aggregate(u=Sum("units"))["u"])

    def test_missing_data_the_same_both_ways(self):
        PpmReading.objects.filter(line="Barbara", t__gt=at(2026, 3, 4, 21), t__lt=at(2026, 3, 4, 22)).delete()
        a, b = at(2026, 3, 1, 0), at(2026, 4, 1, 0)
        f = facts.Facts({}, {}, a, b)
        f.cells(a, b)
        self.assertEqual(engine.missing_data("Barbara", a, b, f.covered["Barbara"]), engine.missing_data("Barbara", a, b))

    def test_few_queries_however_many_days_and_runs(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from plant import schedule
        book = schedule.Book()   # (kept for a few seconds on a server; in tests it's read each time)
        with mock.patch("plant.schedule.book", return_value=book), CaptureQueriesContext(connection) as q:
            engine.report("plant", MONTH)
        self.assertLess(len(q), 100)   # (it was thousands: one set for every day and every MO run)


class KeptDaysTests(Base):
    """A past day is added up once and used again only while none of its readings has changed."""

    def marked(self, scope=MONTH):
        # the test database has no checksum of its own: one worked out here stands in for MariaDB's
        def days(f):
            out, d = [], f.a
            while d < f.b:
                e = d + timedelta(days=1)
                rows = list(PpmReading.objects.filter(t__gte=d, t__lt=e).order_by("pk").values_list())
                out.append((d, e, (len(rows), hash(tuple(rows)))))
                d = e
            return out
        with mock.patch.object(facts.Facts, "_days", days), mock.patch.object(facts, "_add_up", wraps=facts._add_up) as add:
            r = engine.report("plant", scope)
        return r, add.call_count

    def test_used_again_and_never_stale(self):
        plain = engine.report("plant", MONTH)
        first, n = self.marked()
        self.assertEqual(first, plain)
        again, m = self.marked()
        self.assertEqual((again, m), (first, 0))
        self.assertGreater(n, 25)
        # units moved from one minute to another in the same day: the day's total is the same, but it's added up again
        x = PpmReading.objects.filter(line="Barbara", units=4, t__lt=at(2026, 3, 4, 0)).order_by("t")
        a, b = x.first(), x.last()
        PpmReading.objects.filter(pk=a.pk).update(units=0)
        PpmReading.objects.filter(pk=b.pk).update(units=8)
        moved, m = self.marked()
        self.assertEqual(m, 1)
        self.assertEqual(moved, engine.report("plant", MONTH))

    def test_an_mo_run_changed_since(self):
        self.marked()
        r = MoRun.objects.filter(line="Barbara").first()
        MoRun.objects.filter(pk=r.pk).update(end_time=r.end_time - timedelta(minutes=33))
        got, _ = self.marked()
        self.assertEqual(got, engine.report("plant", MONTH))

    def test_a_log_renamed_since(self):
        self.marked()
        ShiftRun.objects.filter(pk=self.logs[0].pk).update(shift_name="Renamed", user_name="Zoe")
        got, _ = self.marked()
        self.assertEqual(got, engine.report("plant", MONTH))


class LastFiguresTests(Base):
    def test_shown_at_once_and_only_to_who_may_see_them(self):
        lead, anyone = Client(), Client()
        login(lead, "9999")
        q = {"scope": "plant", "period": MONTH}
        self.assertTrue(lead.get("/api/report", {**q, "last": "1"}).json()["none"])
        new = lead.get("/api/report", q).json()
        self.assertEqual(lead.get("/api/report", {**q, "last": "1"}).json(), new)
        self.assertTrue(anyone.get("/api/report", {**q, "last": "1"}).json()["none"])   # (a lead's figures have the wages)
