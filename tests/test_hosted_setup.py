"""Plant setup kept with the people who use it, not in Admin (suite/hosted.py): Machines, Machine parameters and
Maintenance lists in Maintenance, Downtime reasons and Rules in Supervisor, Setup checks in Quality, the Machine
schedule in Planning. Admin keeps the connections; its old addresses lead to the new ones."""
import json

from django.core.cache import cache
from django.test import Client, TestCase

from plant.demo import seed_demo
from suite import hosted


class Hosted(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.c = Client()
        self.c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")

    def test_each_page_and_its_panel(self):
        for addr, (tab, mode, _, title) in hosted.PAGES.items():
            r = self.c.get(addr)
            self.assertEqual(r.status_code, 200, addr)
            page = r.content.decode()
            self.assertIn(f'hx-get="/kiosk/v/setup?tab={tab}"', page)
            if mode != "shifts":
                self.assertIn(f'href="{addr}" aria-current="page"', page, addr)   # its section's tab bar, this tab marked
            panel = self.c.get(f"/kiosk/v/setup?tab={tab}", HTTP_HX_REQUEST="true")
            self.assertEqual(panel.status_code, 200, tab)
            self.assertNotIn("adm-side", panel.content.decode())                   # no Admin around it

    def test_the_machine_schedule_page_is_the_plant_calendar(self):
        """Shifts are edited on the Plant Calendar, so the page that only showed them is gone; its addresses go there."""
        self.assertNotIn("Machine schedule", self.c.get("/scheduler/").content.decode())
        for old in ("/scheduler/shifts/", "/admin/shifts/", "/admin/?tab=shifts"):
            r = self.c.get(old)
            self.assertEqual((r.status_code, r["Location"]), (302, "/schedule/"), old)

    def test_admin_keeps_connections_and_sends_the_rest_on(self):
        nav = self.c.get("/kiosk/v/admin?tab=overview", HTTP_HX_REQUEST="true").content.decode()
        for tab in hosted.WHERE:
            self.assertNotIn(f'data-adm-item="{tab}"', nav)
        self.assertIn('data-adm-item="connections"', nav)
        r = self.c.get("/admin/machines/")
        self.assertEqual((r.status_code, r["Location"]), (302, "/maintenance/machine-setup/"))
        self.assertEqual(self.c.get("/admin/?tab=rules")["Location"], "/supervisor/rules/")
        self.assertEqual(self.c.get("/kiosk/v/setup?tab=connections", HTTP_HX_REQUEST="true").status_code, 404)

    def test_view_only_without_the_permission(self):
        op = Client()
        op.post("/api/hmi/login", json.dumps({"pin": "1111"}), content_type="application/json")
        r = op.get("/kiosk/v/setup?tab=reasons", HTTP_HX_REQUEST="true").content.decode()
        self.assertIn("View only", r)
