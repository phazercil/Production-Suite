"""Typing in several boxes while the first ones are still saving: what was typed stays (static/suite/thin.js, ux.js).
The behaviour itself is checked in a browser; these keep the rules from being dropped by accident."""
from pathlib import Path

from django.test import SimpleTestCase

ROOT = Path(__file__).resolve().parent.parent


class TypingKept(SimpleTestCase):
    def test_a_reply_never_moves_the_cursor_out_of_another_box(self):
        s = (ROOT / "static/suite/thin.js").read_text()
        self.assertIn("if (a !== k.el && typing(a)) return;", s)

    def test_a_refresh_asked_for_before_a_save_is_not_shown(self):
        self.assertIn("e.detail.xhr._saves !== saves", (ROOT / "static/suite/thin.js").read_text())

    def test_sorted_connection_rows_are_left_where_they_are(self):
        self.assertIn("if (moved) body.appendChild(r);", (ROOT / "static/suite/ux.js").read_text())

    def test_a_refused_dialog_keeps_what_was_filled_in(self):
        """End order with the rolls left blank: the ticks and the reason were wiped by the next refresh."""
        self.assertIn(r'/\.err$/.test(d.xhr.getResponseHeader("HX-Retarget")', (ROOT / "static/suite/thin.js").read_text())
