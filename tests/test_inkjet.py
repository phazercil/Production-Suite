"""The inkjet: read from the database its data goes into (set up per line in Admin › Machines), shown on the line's
kiosk, and checked against the running MO's filter (3D viewer: Print job name, Orientation); a mismatch asks the
operator to check, and Verified (logged) clears it until something changes."""
import json
from unittest import mock

from django.core.cache import cache
from django.test import Client, TestCase

from hmi import engine, inkjet
from hmi.models import AuditLog, ShiftRun
from plant.demo import seed_demo
from plant.models import FilterModel3D, Person

ROW = {"msg": "AQ1042 12/08/26 MADE IN USA", "job_name": "AQ1042", "orientation": "1", "prints": 1520, "ink_pct": 62, "makeup_pct": 9,
       "state": "Printing", "fault_code": ""}


def fake(row):
    return lambda db, table, want, order, key="", val="", where=None: ({c: row.get(c) for c in want} | {order: "2026-12-08 11:00"}, "2026-12-08 11:00")


class InkjetTests(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.admin = engine.Ctx(user=Person.objects.get(pin="9999"))
        self.sh = ShiftRun.objects.get(line="Barbara", active=True)
        part = self.sh.mo.part
        FilterModel3D.objects.create(pid=part.upper(), part=part, data={"config": {"ui": {"c_ink": True, "i_job": "AQ1042", "s_orient": "up"}}})
        r = engine.execute("inkjetSet", {"m": "Barbara", "db": "machines", "table": "inkjet_log", "order": "ts", "col_message": "msg",
                                         "col_job": "job_name", "col_orient": "orientation", "col_count": "prints", "col_ink": "ink_pct",
                                         "col_makeup": "makeup_pct", "col_status": "state", "col_fault": "fault_code",
                                         "up": "0, Normal", "down": "1, Inverted", "low": "15"}, self.admin)
        self.assertTrue(r["ok"], r)
        self.patch = mock.patch("hmi.machinedata.latest_row", side_effect=fake(dict(ROW)))
        self.patch.start()
        cache.delete("inkjet:Barbara")

    def tearDown(self):
        self.patch.stop()

    def test_the_label_number_against_the_order(self):
        """The label has no letters in front; the letters at the end have to match (1247 isn't AQ1247C)."""
        def wrong(printed, part, job=""):
            FilterModel3D.objects.filter(pid=mo.part.upper()).delete()
            FilterModel3D.objects.filter(pid="INKTEST").delete()
            FilterModel3D.objects.create(pid="INKTEST", part=part, data={"config": {"ui": {"c_ink": True, "i_job": job}}})
            mo.part = part
            cache.clear()
            self.patch.stop()
            self.patch = mock.patch("hmi.machinedata.latest_row", side_effect=fake({**ROW, "job_name": printed, "orientation": ""}))
            self.patch.start()
            return [(p["printed"], p["wanted"]) for p in inkjet.check("Barbara", engine.config(), mo)]
        mo = ShiftRun.objects.get(pk=self.sh.pk).mo
        self.assertEqual(wrong("1247C", "AQ1247C"), [])
        self.assertEqual(wrong("1247C", "AQ1247C", job="AQ1247C"), [])      # the job name set with its letters
        self.assertEqual(wrong("1247", "AQ1247C"), [("1247", "1247C")])
        self.assertEqual(wrong("1247C", "AQ1247"), [("1247C", "1247")])
        self.assertEqual(wrong("1247", "AQ1247C", job="AQ1247C"), [("1247", "AQ1247C")])
        self.assertEqual(wrong("LOGO JOB", "AQ1247C"), [])                  # not a part number, and none set: nothing to say

    def test_set_up_rules(self):
        self.assertFalse(engine.execute("inkjetSet", {"m": "Barbara", "table": "x", "order": "ts"}, self.admin)["ok"])   # no columns
        self.assertFalse(engine.execute("inkjetSet", {"m": "Barbara", "table": "x", "order": "ts", "col_orient": "o"}, self.admin)["ok"])   # up/down values
        self.assertEqual(engine.config()["inkjet"]["Barbara"]["cols"]["job"], "job_name")

    def test_reading_check_and_verify(self):
        r = inkjet.read("Barbara", engine.config(), fresh=True)
        self.assertEqual((r["ok"], r["orient"], r["lowInk"], r["lowMakeup"]), (True, "down", False, True))
        sh = ShiftRun.objects.get(pk=self.sh.pk)
        problems = inkjet.check("Barbara", engine.config(), sh.mo)
        self.assertEqual(problems, [{"what": "Print orientation", "printed": "Upside down", "wanted": "Right side up"}])   # job matches
        c = Client(HTTP_HX_REQUEST="true")
        c.post("/kiosk/do/station", {"line": "Barbara"})
        c.post("/kiosk/do/login", {"pin": "1111"})
        h = c.get("/kiosk/v/controls").content.decode()
        self.assertIn("The inkjet doesn't match the filter", h)
        self.assertIn("AQ1042 12/08/26 MADE IN USA", h)
        self.assertIn("Makeup", h)
        c.post("/kiosk/do/inkjetVerify")                                    # the operator can't
        self.assertTrue(inkjet.needs_check("Barbara", engine.config(), sh.mo))
        self.assertContains(c.get("/kiosk/m/inkverify"), "a supervisor has to confirm it")
        self.assertContains(c.post("/kiosk/do/supStart", {"pin": "4444", "next": "inkverify"}), "It's right: confirm")
        c.post("/kiosk/do/inkjetVerify")
        self.assertTrue(AuditLog.objects.filter(what__startswith="Inkjet check on Barbara confirmed by S. Lead (operator: J. Ortiz)").exists())
        self.assertEqual(inkjet.needs_check("Barbara", engine.config(), sh.mo), [])   # verified: cleared
        h = c.get("/kiosk/v/controls").content.decode()
        self.assertNotIn("The inkjet doesn't match the filter", h)
        # the job changes on the printer: asked again
        self.patch.stop()
        self.patch = mock.patch("hmi.machinedata.latest_row", side_effect=fake({**ROW, "job_name": "AQ2000"}))
        self.patch.start()
        cache.delete("inkjet:Barbara")
        self.assertEqual([p["what"] for p in inkjet.needs_check("Barbara", engine.config(), sh.mo)], ["Print job", "Print orientation"])

    def test_admin_section(self):
        c = Client(HTTP_HX_REQUEST="true")
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        with mock.patch("hmi.machinedata.tables", return_value=["inkjet_log"]), mock.patch("hmi.machinedata.columns", return_value=["ts", "msg"]):
            h = c.get("/kiosk/v/admin?tab=machines").content.decode()
        self.assertIn("Inkjet", h)
        self.assertIn('"c": "inkjetSet"', h)
        self.assertIn("READING", h)
