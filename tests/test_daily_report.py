"""Admin › Alerts › Daily report: the plant chooses what goes in the daily email (sections, period, subject, a note);
it goes out as a formatted email with a plain-text copy, can be previewed, and a test can go to one address."""
import json
from unittest import mock

from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from hmi import alerts, digest, engine
from hmi.models import AlertContact
from plant.demo import seed_demo
from plant.models import Person


class DailyReportTests(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.ctx = engine.Ctx(user=Person.objects.get(pin="9999"))

    def save(self, **p):
        return engine.execute("digestSet", {"at": "06:30", "period": "last24", "subject": "", "note": "", **p}, self.ctx)

    def test_everything_by_default(self):
        subject, text, html = digest.render(timezone.now())
        self.assertTrue(subject.startswith("Plant report · "))
        for _, name, _ in digest.SECTIONS:
            self.assertIn(name, html)
            self.assertIn(name.upper(), text)

    def test_only_the_sections_chosen_with_subject_note_and_period(self):
        r = self.save(sections=["summary", "mos"], period="yesterday", subject="Night report", note="Inventory count Friday")
        self.assertTrue(r["ok"], r)
        subject, text, html = digest.render(timezone.now())
        self.assertTrue(subject.startswith("Night report · "))
        self.assertIn("Inventory count Friday", html)
        self.assertIn("MO runs", html)
        self.assertNotIn("Top downtime reasons", html)
        self.assertNotIn("Needs attention", html)
        y = timezone.localtime() - timezone.timedelta(days=1)
        self.assertIn(f"{y:%A %b %-d}", text)                      # yesterday, midnight to midnight
        self.assertEqual(digest.config()["at"], "06:30")

    def test_rules(self):
        self.assertIn("at least one section", self.save(sections=[])["error"])
        self.assertIn("period", self.save(sections=["summary"], period="never")["error"])
        self.assertIn("like 06:30", self.save(sections=["summary"], at="6.30pm")["error"])
        engine.execute("digestSet", {"at": "07:00"}, self.ctx)        # only the time: keeps what's in it
        self.save(sections=["lines"])
        engine.execute("digestSet", {"at": "08:00"}, self.ctx)
        self.assertEqual((digest.config()["at"], digest.config()["sections"]), ("08:00", ["lines"]))

    def test_sent_with_a_formatted_copy(self):
        AlertContact.objects.create(name="Lead", email="lead@plant.local", digest=True, down_after=0)
        self.save(sections=["summary"], at="00:00")
        jobs = alerts.digest_jobs(timezone.now(), list(AlertContact.objects.all()))
        self.assertEqual(len(jobs), 1)
        with mock.patch.object(alerts, "send_email") as send:
            alerts.deliver(*jobs[0])
        to, subject, text = send.call_args.args
        html = send.call_args.kwargs["html"]
        self.assertEqual(to, "lead@plant.local")
        self.assertIn("Plant summary", html)
        self.assertIn("PLANT SUMMARY", text)

    def test_test_send_to_one_address(self):
        with mock.patch.object(alerts, "send_email") as send:
            r = engine.execute("digestSend", {"to": "me@plant.local"}, self.ctx)
        self.assertTrue(r["ok"], r)
        self.assertEqual(send.call_args.args[0], "me@plant.local")
        self.assertIn("Type an email address", engine.execute("digestSend", {"to": "nope"}, self.ctx)["error"])

    def test_preview_needs_permission(self):
        c = Client()
        self.assertEqual(c.get("/alerts/report-preview").status_code, 403)
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        r = c.get("/alerts/report-preview")
        self.assertContains(r, "Plant summary")
        self.assertContains(c.get("/alerts/report-preview?text=1"), "Subject: Plant report")
