"""Admin › Overview: the landing page, built from Health's checks (nothing made up), with quick actions by permission."""
import json

from django.core.cache import cache
from django.test import Client, TestCase

from plant.demo import seed_demo
from plant.models import Person


class AdminOverview(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)

    def client_as(self, pin):
        c = Client(HTTP_HX_REQUEST="true")
        c.post("/kiosk/do/login", {"pin": pin})
        return c

    def test_admin_opens_on_the_overview(self):
        c = self.client_as("9999")
        self.assertContains(c.get("/admin/"), "Admin")
        h = c.get("/kiosk/v/admin").content.decode()
        self.assertIn("Overview", h)
        self.assertIn("Minute ticker", h)
        self.assertIn("The minute ticker isn&#x27;t running", h)   # the demo has no ticker: said, not hidden
        self.assertIn("Back up now", h)
        self.assertIn("No database backup has been made yet.", h)
        self.assertIn('hx-push-url="/admin/backup/"', h)   # each problem links where it's fixed
        # a tab's own address still opens that tab, and /admin/ goes back to the overview
        c.get("/admin/rules/")
        self.assertIn("Show filter sizes in mm", c.get("/kiosk/v/admin").content.decode())
        c.get("/admin/")
        self.assertIn("Minute ticker", c.get("/kiosk/v/admin").content.decode())

    def test_quick_actions_follow_permissions(self):
        lead = Person.objects.filter(role="lead", active=True).exclude(pin="9999").first()
        if not lead:
            self.skipTest("no shift lead in the demo data")
        c = self.client_as(lead.pin)
        c.get("/admin/")
        h = c.get("/kiosk/v/admin").content.decode()
        if "Minute ticker" in h:   # leads may open Admin
            self.assertNotIn("Back up now", h)
            self.assertNotIn('hx-push-url="/admin/permissions/">Permissions</button>', h)

    def test_back_up_now(self):
        from unittest import mock

        from hmi.models import AuditLog
        from plant import dbbackup
        c = self.client_as("9999")
        with mock.patch.object(dbbackup, "make", return_value={"name": "suite-2026-11-30.db.gz", "size": 2_500_000}) as make:
            r = c.post("/kiosk/do/ovBackup")
        self.assertEqual(r.status_code, 200)
        make.assert_called_once()
        self.assertIn("suite-2026-11-30.db.gz", r.headers.get("HX-Trigger", "") + r.content.decode())
        self.assertIn("Backed up the database", AuditLog.objects.latest("id").what)
        op = self.client_as("1111")   # an operator can't
        with mock.patch.object(dbbackup, "make") as make:
            op.post("/kiosk/do/ovBackup")
        make.assert_not_called()
