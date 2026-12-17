"""The shift goal bar: filters made against the goal so far, on the kiosk and on every line of the Live Production Board."""
from unittest import mock

from django.template.loader import render_to_string
from django.test import TestCase

from hmi.kscreen import goal_bar


class GoalBar(TestCase):
    def test_numbers(self):
        self.assertIsNone(goal_bar(None))
        self.assertIsNone(goal_bar({"made": 5, "goal": 0}))
        g = goal_bar({"made": 450, "goal": 600, "behind": 150})
        self.assertEqual((g["made"], g["goal"], g["behind"], g["pct"]), (450, 600, 150, 75.0))
        self.assertEqual(goal_bar({"made": 700, "goal": 600, "behind": 0})["pct"], 100.0)   # ahead: the bar is full

    def test_drawn(self):
        html = render_to_string("hmi/k/_goalbar.html", {"g": goal_bar({"made": 450, "goal": 600, "behind": 150})})
        self.assertIn("150 behind", html)
        self.assertIn('aria-valuenow="75"', html)
        self.assertIn("goalbar behind", html)
        self.assertIn("on goal", render_to_string("hmi/k/_goalbar.html", {"g": goal_bar({"made": 600, "goal": 600, "behind": 0})}))

    def test_on_the_board(self):
        from datetime import timedelta
        from django.utils import timezone
        from hmi.models import ShiftRun
        from plant.demo import seed_demo
        from plant.models import Machine
        seed_demo(reset=True)
        m = Machine.objects.get(name="Barbara")
        ShiftRun.objects.filter(machine=m, active=True).update(active=False)
        ShiftRun.objects.create(machine=m, line=m.name, shift_name="1st", user_name="Test", start=timezone.now() - timedelta(hours=1), active=True)
        from datakiosk.screen import line_card
        with mock.patch("hmi.filtergoal.filter_goal", return_value={"made": 90, "goal": 100, "behind": 10}):
            card = line_card("Barbara")
        self.assertEqual(card["goal"]["pct"], 90.0)
        html = render_to_string("datakiosk/_live.html", {"c": card})
        self.assertIn("Shift goal", html)
