"""Kiosk and board charts: the goal callout and the efficiency sit in a strip above the plot, not on the data.
Speed efficiency = average running speed this shift ÷ goal (stopped minutes are downtime, not slow running).
Filters efficiency = filters made ÷ goal so far."""
from datetime import timedelta

from django.test import SimpleTestCase
from django.utils import timezone

from suite import svg


class ChartEfficiencyTests(SimpleTestCase):
    def setUp(self):
        self.a = timezone.now().replace(second=0, microsecond=0) - timedelta(hours=2)
        self.kw = dict(start=self.a, end=self.a + timedelta(hours=8), now=self.a + timedelta(minutes=4))

    def test_speed_running_minutes_against_the_goal(self):
        pts = [(self.a + timedelta(minutes=i), v) for i, v in enumerate([160, 0, 0, 200])]
        html = svg.speed_chart(pts, 200, **self.kw)
        self.assertIn('class="chartbox has-head"', html)
        self.assertIn("Speed 200 – Goal 200", html)
        self.assertIn("Efficiency <b>90%</b>", html)          # (160 + 200) / 2 / 200
        self.assertLess(html.index("c-head"), html.index('class="plot"'))

    def test_no_goal_no_strip(self):
        pts = [(self.a + timedelta(minutes=1), 150)]
        self.assertNotIn("c-head", svg.speed_chart(pts, None, **self.kw))

    def test_filters_made_against_the_goal(self):
        ser = [(self.a + timedelta(minutes=i), m, g) for i, m, g in [(1, 10, 10), (2, 18, 20), (3, 30, 40)]]
        html = svg.count_chart(ser, **self.kw)
        self.assertIn("QTY 30 – Goal 40", html)
        self.assertIn("Efficiency <b>75%</b>", html)
