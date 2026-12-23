"""The practice plant (plant/practice.py): a copy of the live setup in its own database, where a screen can run shifts
and paperwork without touching the live records or reaching S2K, Paycom or email."""
import json
from unittest import mock

from django.apps import apps
from django.core.cache import cache
from django.test import Client, TestCase

from hmi import alerts, engine, integrations
from hmi.models import PpmReading, ShiftRun
from plant import practice
from plant.demo import seed_demo
from plant.models import MO, Machine, Person

from .test_suite import no_planned_time


class PracticePlant(TestCase):
    databases = {"default", "practice"}

    def setUp(self):
        no_planned_time(self)
        cache.clear()
        seed_demo(reset=True)
        mock.patch.object(practice, "ready", return_value=True).start()
        mock.patch.object(practice, "migrate").start()   # the test databases are already migrated
        mock.patch.object(practice, "touch").start()     # the in-use marker sits beside a real practice file
        self.addCleanup(mock.patch.stopall)
        practice.reset()

    def client_in_practice(self, pin="1111"):
        c = Client()
        c.cookies[practice.COOKIE] = "1"
        r = c.post("/api/hmi/login", json.dumps({"pin": pin}), content_type="application/json").json()
        self.assertTrue(r.get("ok", True), r)
        return c

    def test_reset_copies_the_setup_without_history(self):
        machines, people = Machine.objects.count(), Person.objects.count()
        open_mos = MO.objects.filter(status="OPEN").count()
        self.assertTrue(ShiftRun.objects.exists() and PpmReading.objects.exists())   # the live demo has history
        with practice.using():
            self.assertEqual(Machine.objects.count(), machines)
            self.assertEqual(Person.objects.count(), people)
            self.assertEqual(MO.objects.count(), open_mos)
            self.assertFalse(ShiftRun.objects.exists())
            self.assertFalse(PpmReading.objects.exists())
            self.assertEqual(set(Machine.objects.values_list("feed_type", flat=True)), {"demo"})

    def test_an_operator_runs_a_shift_in_practice_and_live_is_untouched(self):
        live_shifts = ShiftRun.objects.count()
        c = self.client_in_practice()
        cmd = lambda n, p: c.post("/api/hmi/cmd", json.dumps({"name": n, "p": p, "line": "Barbara"}), content_type="application/json").json()   # noqa: E731
        r = cmd("startShift", {"line": "Barbara", "safety": [True] * len(engine.config()["safety"])})
        self.assertTrue(r["ok"], r)
        self.assertTrue(cmd("noteAdd", {"text": "Practice note"})["ok"])
        self.assertEqual(ShiftRun.objects.count(), live_shifts)
        with practice.using():
            self.assertTrue(ShiftRun.objects.filter(machine__name="Barbara", active=True).exists())

    def test_every_page_shows_the_practice_banner(self):
        c = Client()
        self.assertNotContains(c.get("/maintenance/"), "PRACTICE PLANT")
        c.cookies[practice.COOKIE] = "1"
        self.assertContains(c.get("/maintenance/"), "PRACTICE PLANT")

    def test_nothing_leaves_the_plant_from_practice(self):
        self.assertEqual(practice.blocked("Email"), "")
        with practice.using():
            with self.assertRaisesMessage(alerts.AlertError, "switched off in the practice plant"):
                alerts.send_email(["a@example.com"], "x", "y")
            with self.assertRaisesMessage(alerts.AlertError, "switched off in the practice plant"):
                alerts.send_sms("+15550100", "x")
            with self.assertRaisesMessage(integrations.ConnError, "switched off in the practice plant"):
                integrations.get_json("http://192.168.1.5/feed")
            with self.assertRaisesMessage(integrations.ConnError, "switched off in the practice plant"):
                integrations.s2k_db_rows("select 1")

    def test_server_commands_and_addresses_are_refused_in_practice(self):
        admin = Person.objects.filter(role="admin").first()
        with practice.using():
            r = engine.execute("dataReset", {}, engine.Ctx(user=admin))
        self.assertFalse(r["ok"])
        self.assertIn("practice plant", r["error"])
        c = Client()
        c.cookies[practice.COOKIE] = "1"
        self.assertEqual(c.post("/api/updates/upload").status_code, 403)

    def test_a_screen_signed_out_meanwhile_is_sent_back_to_sign_in(self):
        """A lead or admin is signed out after the idle time while a page left open still shows the name: the switch
        goes back to that page, which opens the sign-in and says why, not a bare refusal."""
        c = Client()
        for path in ("/practice/on", "/practice/reset"):
            r = c.post(path, {"next": "/maintenance/?tab=windows"})
            self.assertEqual((r.status_code, r["Location"]), (302, "/maintenance/?tab=windows#practice-signin"))
            self.assertNotIn(practice.COOKIE, r.cookies)

    def test_only_leads_and_admins_open_practice_and_anyone_leaves(self):
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "1111"}), content_type="application/json")
        self.assertEqual(c.post("/practice/on", {"next": "/maintenance/"}).status_code, 403)
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        r = c.post("/practice/on", {"next": "/maintenance/"})
        self.assertEqual((r.status_code, r["Location"], r.cookies[practice.COOKIE].value), (302, "/maintenance/", "1"))
        r = c.post("/practice/off", {"next": "https://example.com/"})
        self.assertEqual((r["Location"], r.cookies[practice.COOKIE].value), ("/", ""))

    def test_the_ticker_runs_practice_machines_only_while_practice_is_in_use(self):
        from hmi import ticker
        seen = []
        with mock.patch.object(ticker, "tick_machines", side_effect=lambda *a, **k: seen.append(practice.on())), \
                mock.patch.object(ticker, "claim_lease", return_value=True):
            with mock.patch.object(practice, "in_use", return_value=False):
                practice.tick(None, "me")
            with mock.patch.object(practice, "in_use", return_value=True):
                practice.tick(None, "me")
        self.assertEqual(seen, [True])

    def test_an_update_brings_the_practice_file_up_to_date_once(self):
        practice.migrate.reset_mock()
        with mock.patch.object(practice, "_current", False), mock.patch.object(practice, "_pending", return_value=True):
            c = Client()
            c.cookies[practice.COOKIE] = "1"
            c.get("/maintenance/")
            c.get("/maintenance/")
        self.assertEqual(practice.migrate.call_count, 1)

    def test_skipped_log_tables_are_not_pointed_at(self):
        """Tables left out of the copy must have nothing pointing at them, or the copy would break its links."""
        for m in apps.get_models(include_auto_created=True):
            for f in m._meta.fields:
                if f.is_relation and f.related_model:
                    self.assertNotIn(f.related_model._meta.label, practice.SKIP, f"{m._meta.label}.{f.name}")
