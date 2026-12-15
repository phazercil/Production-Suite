"""Connector builder, tidier: a machine's box shows its wired and needed inputs with the rest folded under "more
inputs", belt inputs only on a belt line, a filter's rows in its input's own line; the Mec-Vil alarm rows wired to the
Current error inputs move to the Alarm inputs; and a line with belt inputs wired but its goal still from pleats says so."""
import importlib
from datetime import timedelta
from unittest import mock

from django.apps import apps
from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from hmi import connector, kadmin
from hmi.filtergoal import why_no_goal
from hmi.models import MachineError, ShiftRun
from plant.demo import seed_demo
from plant.models import Machine

from .test_connector import SCHEMA

WIRED = {"db": "machines", "table": "pleater_log", "orderCol": "logged_at", "fields": {"filterMm": "ppm", "gap": "ppm"},
         "slotWhere": {"errCode": [{"col": "machine", "val": "JSR_alarm_on"}], "errText": [{"col": "machine", "val": "JSR_alarm_text"}],
                       "filterMm": [{"col": "machine", "val": "JSR_filter_mm"}], "gap": [{"col": "machine", "val": "JSR_gap_mm"}]}}


class Tidy(TestCase):
    def setUp(self):
        cache.clear()
        kadmin._tables_cache.clear()
        seed_demo(reset=True)
        self.jsr = Machine.objects.get(name="Barbara")
        Machine.objects.filter(pk=self.jsr.pk).update(
            feed_type="db", feed_ppm_field="ppm", feed_src=dict(WIRED),
            error_src={"type": "feed", "field": "ppm", "textField": "ppm"})
        self.jsr.refresh_from_db()
        self.sal = Machine.objects.get(name="Salvatore")
        Machine.objects.filter(pk=self.sal.pk).update(feed_type="db", feed_ppm_field="ppm", feed_src={"db": "machines", "table": "pleater_log", "orderCol": "id"})

    def box(self, m):
        return next(g for g in connector.groups() if g["key"] == f"m:{m.pk}")

    def test_inputs_folded_and_belt_ones_only_on_a_belt_line(self):
        g = self.box(self.sal)
        keys = [s["k"] for s in g["slots"]]
        self.assertFalse(connector.BELT_SLOTS & set(keys))                     # a pleater: no belt inputs
        shown = [s["k"] for s in g["slots"] if not s["more"]]
        self.assertEqual(shown, ["orderCol", "ppm"])                            # wired and needed
        self.assertEqual(g["moreN"], len(keys) - 2)
        g = self.box(self.jsr)
        self.assertTrue({"filterMm", "gap"} <= {s["k"] for s in g["slots"]})   # wired ones stay, belt or not
        self.assertNotIn("made", {s["k"] for s in g["slots"]})
        src = dict(self.jsr.feed_src, belt={"on": True})
        Machine.objects.filter(pk=self.jsr.pk).update(feed_src=src)
        self.assertTrue(connector.BELT_SLOTS <= {s["k"] for s in self.box(self.jsr)["slots"]})

    def test_page_shows_the_fold(self):
        cl = Client(HTTP_HX_REQUEST="true")
        cl.post("/kiosk/do/login", {"pin": "9999"})
        with mock.patch.object(connector, "ready_dbs", return_value=["machines"]), \
                mock.patch.object(connector.integrations, "schema", return_value=SCHEMA), \
                mock.patch.object(kadmin, "tables", return_value={"err": "", "ready": True, "tables": SCHEMA["tables"]}):
            r = cl.get("/kiosk/v/admin?tab=connector&cpage=machines").content.decode()
        self.assertIn('<details class="smore"><summary>', r)
        self.assertIn("more inputs you can wire", r)
        self.assertIn("Current error code (a column that always holds it)", r)

    def test_alarm_rows_move_from_the_error_inputs(self):
        MachineError.objects.create(machine=self.jsr, line=self.jsr.name, start=timezone.now() - timedelta(hours=1), code="1005", source="feed")
        move = importlib.import_module("hmi.migrations.0038_alarm_wires_from_error_inputs").move
        move(apps, None)
        m = Machine.objects.get(pk=self.jsr.pk)
        self.assertEqual(m.error_src, {})
        self.assertEqual((m.feed_src["fields"]["alarmOn"], m.feed_src["fields"]["alarmText"]), ("ppm", "ppm"))
        self.assertEqual(m.feed_src["slotWhere"]["alarmOn"], [{"col": "machine", "val": "JSR_alarm_on"}])
        self.assertNotIn("errCode", m.feed_src["slotWhere"])
        self.assertNotIn("errText", m.feed_src["slotWhere"])
        self.assertFalse(MachineError.objects.filter(machine=m, source="feed", end__isnull=True).exists())
        # a current-error tag of another name stays where it is
        Machine.objects.filter(pk=self.sal.pk).update(error_src={"type": "feed", "field": "ppm"},
                                                      feed_src={"slotWhere": {"errCode": [{"col": "machine", "val": "SAL_fault"}]}})
        move(apps, None)
        self.assertEqual(Machine.objects.get(pk=self.sal.pk).error_src["field"], "ppm")

    def test_goal_message_points_at_the_belt_setting(self):
        sh = ShiftRun.objects.get(line=self.jsr.name, active=True)
        ShiftRun.objects.filter(pk=sh.pk).update(mo=None)
        self.assertIn("set Goal worked out from to Belt", why_no_goal(ShiftRun.objects.get(pk=sh.pk)))
