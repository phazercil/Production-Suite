"""Operator Kiosk › run screen: filters made against the goal. 300 P/m at 30 pleats per filter is 10 filters a minute,
so an hour is a goal of 600; lose 20 and it shows 580 / 600."""
from datetime import timedelta

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone

from hmi.filtergoal import filter_goal
from hmi.models import MoRun, PpmReading, ShiftRun
from plant.demo import seed_demo
from plant.models import MO, Machine, PartSpec


class FilterGoalTests(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.m = Machine.objects.get(name="Barbara")
        Machine.objects.filter(pk=self.m.pk).update(ppm=300, speed_unit="ppm")
        self.m.refresh_from_db()
        PartSpec.objects.update_or_create(key="FG30", defaults={"pleats": 30})
        self.now = timezone.now().replace(second=0, microsecond=0)
        self.a = self.now - timedelta(hours=1)
        mo = MO.objects.create(number="777001", part="FG30", qty=5000, line=self.m)
        ShiftRun.objects.filter(line="Barbara", active=True).delete()
        self.sh = ShiftRun.objects.create(machine=self.m, line="Barbara", shift_name="1st shift", start=self.a, active=True, state="running",
                                          mo=mo, mo_start=self.a)

    def minutes(self, n, units, start=0, **kw):
        PpmReading.objects.bulk_create([PpmReading(machine=self.m, line="Barbara", shift=self.sh, t=self.a + timedelta(minutes=start + i + 1),
                                                   ppm=300 if units else 0, units=units, run=bool(units), **kw) for i in range(n)])

    def test_an_hour_two_minutes_stopped(self):
        self.minutes(58, 10)
        self.minutes(2, 0, start=58)              # 2 minutes stopped: 20 filters lost
        g = filter_goal(self.sh, self.now)
        self.assertEqual((g["moMade"], g["moGoal"], g["moBehind"], g["perMin"]), (580, 600, 20, 10.0))
        self.assertEqual((g["made"], g["goal"]), (580, 600))

    def test_the_machines_pleats_and_planned_time(self):
        self.minutes(30, 10, pleats=30)
        self.minutes(30, 0, start=30, planned=True)   # a break: no goal
        g = filter_goal(self.sh, self.now)
        self.assertEqual(g["moGoal"], 300)
        PpmReading.objects.all().delete()
        self.minutes(60, 8, pleats=37.5)               # the machine says 37.5 pleats: 300 / 37.5 = 8 a minute
        g = filter_goal(self.sh, self.now)
        self.assertEqual((g["moMade"], g["moGoal"], g["perMin"]), (480, 480, 8.0))

    def test_the_parts_own_speed_and_earlier_runs(self):
        PartSpec.objects.filter(key="FG30").update(speed=240)   # 240 / 30 = 8 a minute
        self.minutes(60, 8)
        g = filter_goal(self.sh, self.now)
        self.assertEqual((g["moGoal"], g["perMin"]), (480, 8.0))
        # an earlier run on this log counts towards the shift's goal, not this MO's
        PartSpec.objects.update_or_create(key="FG20", defaults={"pleats": 20})
        early = self.a - timedelta(minutes=30)
        self.sh.start = early
        self.sh.save()
        MoRun.objects.create(shift=self.sh, line="Barbara", mo="777000", item="FG20", qty=0, start_time=early, end_time=self.a)
        PpmReading.objects.bulk_create([PpmReading(machine=self.m, line="Barbara", shift=self.sh, t=early + timedelta(minutes=i + 1), ppm=300, units=15, run=True)
                                        for i in range(30)])
        g = filter_goal(self.sh, self.now)
        self.assertEqual((g["goal"], g["made"], g["moGoal"]), (480 + 450, 480 + 450, 480))

    def test_no_goal_without_a_rated_speed_or_pleats(self):
        self.minutes(10, 10)
        Machine.objects.filter(pk=self.m.pk).update(ppm=0)
        self.sh.machine.refresh_from_db()
        self.assertIsNone(filter_goal(self.sh, self.now))
        Machine.objects.filter(pk=self.m.pk).update(ppm=300)
        self.sh.machine.refresh_from_db()
        PartSpec.objects.filter(key="FG30").update(pleats=None)
        self.assertIsNone(filter_goal(self.sh, self.now))        # no pleat count: not guessed

    def test_shown_on_the_run_screen(self):
        from django.test import Client
        self.minutes(58, 10)
        self.minutes(2, 0, start=58)
        c = Client(HTTP_HX_REQUEST="true")
        c.post("/kiosk/do/station", {"line": "Barbara"})
        r = c.get("/kiosk/v/controls")
        self.assertContains(r, "Filters vs goal")
        self.assertContains(r, "580 / 600")
        self.assertContains(r, "20 behind")
        self.assertContains(r, "Goal 10.0 / min")
        self.assertContains(r, "Shift goal")

    def test_the_filters_made_chart(self):
        from django.test import Client
        self.minutes(58, 10)
        self.minutes(2, 0, start=58)
        c = Client(HTTP_HX_REQUEST="true")
        c.post("/kiosk/do/station", {"line": "Barbara"})
        r = c.get("/kiosk/v/controls")
        self.assertContains(r, "QTY 580 – Goal 600")            # the filters-made chart's callout
        self.assertContains(r, "Filters made · this shift")
        self.assertNotContains(r, "<br>QTY")                     # the speed chart's callout is speed only
        g = filter_goal(self.sh, self.now)
        self.assertEqual([(m, round(x)) for _, m, x in g["series"]][-3:], [(580, 580), (580, 590), (580, 600)])


class NoMoGoalTests(FilterGoalTests.__bases__[0]):
    """Running with no MO is still production: the shift's goal is counted at the pleats per filter the machine
    reports; without them the kiosk says why there's no goal."""
    def setUp(self):
        FilterGoalTests.setUp(self)
        self.sh.mo, self.sh.mo_start = None, None
        self.sh.save()

    def minutes(self, n, units, start=0, **kw):
        FilterGoalTests.minutes(self, n, units, start, **kw)

    def test_the_machines_pleats_count_with_no_mo(self):
        self.minutes(58, 10, pleats=30)
        self.minutes(2, 0, start=58)                       # stopped (no pleats sent while stopped): still downtime
        g = filter_goal(self.sh, self.now)
        self.assertEqual((g["made"], g["goal"], g["moGoal"]), (580, 600, 0))

    def test_pleats_sent_last_shift_still_hold(self):
        """A machine that sends its pleats per filter only when it changes: a new shift starts with the last count."""
        PpmReading.objects.create(machine=self.m, line="Barbara", t=self.a - timedelta(hours=3), ppm=300, units=10, pleats=30)
        self.minutes(60, 10)                               # nothing sent this shift
        self.assertEqual(filter_goal(self.sh, self.now)["goal"], 600)

    def test_why_during_start_up(self):
        """The first minutes of a shift are start-up (planned time): no goal yet, and the kiosk says so, not 'scan an MO'."""
        from unittest import mock

        from django.utils import timezone

        from hmi.filtergoal import why_no_goal
        self.minutes(5, 10, pleats=30, planned=True)
        self.assertIsNone(filter_goal(self.sh, self.now))
        end = timezone.now() + timedelta(minutes=10)
        with mock.patch("hmi.engine.planned_for_tick", return_value=[(self.a, end, "Start-up")]):
            why = why_no_goal(self.sh)
        self.assertIn("Start-up until", why)
        self.assertIn("the goal starts counting then", why)
        self.assertNotIn("scan an MO", why)

    def test_running_in_start_up_counts_and_is_reported(self):
        """Running during start-up: those filters count towards the goal as normal, and the shift report says how
        many start-up minutes the line ran. A stopped start-up minute still isn't downtime or goal."""
        from hmi import startup
        from hmi.models import PlannedTime
        PlannedTime.objects.create(shift=self.sh, line="Barbara", start=self.a, end=self.a + timedelta(minutes=15), kind="Start-up")
        self.minutes(10, 10, pleats=30, planned=True)            # ran 10 of the 15 start-up minutes
        self.minutes(5, 0, start=10, planned=True)               # stopped for the rest: planned, not counted
        self.minutes(45, 10, start=15, pleats=30)
        g = filter_goal(self.sh, self.now)
        self.assertEqual((g["made"], g["goal"]), (550, 550))
        s = startup.summary(self.sh)
        self.assertEqual(s, {"ran": 10, "of": 15, "made": 100})
        self.assertIn("Ran 10 of the 15 start-up minutes, making 100 filters", startup.words(s))
        from django.utils import timezone

        from reports import engine as reports
        d = timezone.localdate(self.a)
        T = reports.report("plant", f"month:{d.year}-{d.month:02d}")["total"]
        self.assertGreaterEqual(T["runStart"], 10)                # the Reports page: minutes run during start-up

    def test_a_running_break_minute_still_isnt_counted(self):
        from hmi.models import PlannedTime
        PlannedTime.objects.create(shift=self.sh, line="Barbara", start=self.a, end=self.a + timedelta(minutes=10), kind="Break")
        self.minutes(10, 10, pleats=30, planned=True)
        self.minutes(50, 10, start=10, pleats=30)
        self.assertEqual(filter_goal(self.sh, self.now)["goal"], 500)

    def test_why_when_the_machine_never_sends_pleats(self):
        from hmi.filtergoal import why_no_goal
        self.minutes(10, 10)
        self.assertIn("Barbara doesn't send its pleats per filter", why_no_goal(self.sh))

    def test_why_when_there_is_no_goal(self):
        from django.test import Client

        from hmi.filtergoal import why_no_goal
        self.minutes(10, 10)                                # no pleats from the machine, no MO
        self.assertIsNone(filter_goal(self.sh, self.now))
        self.assertIn("No goal yet: scan an MO", why_no_goal(self.sh))
        c = Client(HTTP_HX_REQUEST="true")
        c.post("/kiosk/do/station", {"line": "Barbara"})
        self.assertContains(c.get("/kiosk/v/controls"), "No goal yet: scan an MO")


class ShiftReportChartsTests(FilterGoalTests.__bases__[0]):
    """Supervisor › shift report: the line rate and filters made charts, for reference."""
    def setUp(self):
        FilterGoalTests.setUp(self)

    def test_on_the_report(self):
        import json

        from django.test import Client
        FilterGoalTests.minutes(self, 58, 10)
        FilterGoalTests.minutes(self, 2, 0, start=58)
        ShiftRun.objects.filter(pk=self.sh.pk).update(active=False, end=self.now)
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "4444", "perm": "section.supervisor"}), content_type="application/json")
        r = c.get(f"/supervisor/log/{self.sh.pk}/")
        self.assertContains(r, "Line rate")
        self.assertContains(r, "Speed 0 – Goal 300")         # the last minute stopped
        self.assertContains(r, "QTY 580 – Goal 600")


class LostFiltersTests(TestCase):
    """Where the shortfall went: 10 stopped minutes at 10 a minute is 100 lost to downtime; 50 minutes running at
    8 instead of 10 is 100 lost to speed. Together: the goal less filters made."""
    def test_lost_to_downtime_and_to_speed(self):
        self.minutes(50, 8)
        self.minutes(10, 0, start=50)
        g = filter_goal(self.sh, self.now)
        self.assertEqual((g["lostDown"], g["lostSpeed"]), (100, 100))
        self.assertEqual(g["lostDown"] + g["lostSpeed"], g["goal"] - g["made"])
        self.assertEqual(g["lostWords"], "Lost 100 to downtime, 100 to speed")

    def test_faster_than_the_goal(self):
        self.minutes(50, 11)
        self.minutes(10, 0, start=50)
        g = filter_goal(self.sh, self.now)
        self.assertEqual((g["lostDown"], g["lostSpeed"]), (100, -50))
        self.assertEqual(g["lostWords"], "Lost 100 to downtime, 50 gained back by speed")

    setUp, minutes = FilterGoalTests.setUp, FilterGoalTests.minutes
