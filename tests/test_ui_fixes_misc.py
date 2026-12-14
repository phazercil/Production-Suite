"""UI fixes, December 2026 review: work order links open the work order picked (wo=<id>), the Completed tab's empty
message when showing cancelled requests, the Work instructions list (search, tabs, drafts of approved ones), and
pages with no inline script handlers (the pages' Content-Security-Policy blocks them)."""
import json
import re
from pathlib import Path

from django.conf import settings
from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from hmi import engine
from hmi.models import Ticket
from instructions.models import Instruction
from maintenance.models import Asset
from plant.demo import seed_demo
from plant.models import Person

TPL = Path(settings.BASE_DIR) / "templates"


def admin_client():
    c = Client()
    c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
    return c


class WorkOrderLinks(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.c = admin_client()
        self.asset = Asset.objects.create(name="Bander", machine="Barbara", kind="machine", tag="BAR-M01")
        self.t = Ticket.objects.create(t=timezone.now(), by="J. Ortiz", machine="Barbara", line="Barbara", type="Air / pneumatics",
                                       notes="Fault E-204", asset=self.asset)

    def test_asset_work_orders_link_by_wo(self):
        h = self.c.get(f"/maintenance/?tab=assets&a={self.asset.pk}").content.decode()
        self.assertIn(f"wo={self.t.pk}", h)
        self.assertNotIn(f"#r{self.t.pk}\"", h)

    def test_the_link_opens_that_work_order(self):
        Ticket.objects.create(t=timezone.now(), by="Test", machine="Barbara", line="Barbara", type="Other request", notes="Not this one")
        h = self.c.get(f"/maintenance/?tab=requests&wo={self.t.pk}").content.decode()
        self.assertIn(f'id="r{self.t.pk}"', h)

    def test_no_template_links_a_work_order_by_anchor(self):
        for f in [*(TPL / "maintenance").glob("*.html"), TPL / "sensors" / "page.html"]:
            self.assertNotRegex(f.read_text(), r"\?tab=[^\"#]*#r\{\{", f.name)

    def test_completed_tab_with_no_cancelled_requests(self):
        Ticket.all_objects.filter(status="Cancelled").delete()
        h = self.c.get("/maintenance/?tab=done&show=cancelled").content.decode()
        self.assertIn("No cancelled requests.", h)
        self.assertNotIn("Nothing completed in the last 30 days", h)


class WorkInstructionsList(TestCase):
    def setUp(self):
        seed_demo(reset=True)
        self.lead = Person.objects.filter(role="lead").first()
        self.admin = Person.objects.get(pin="9999")
        self.c = admin_client()

    def ex(self, name, user, **p):
        r = engine.execute(name, p, engine.Ctx(user=user))
        self.assertTrue(r["ok"], r)
        return r

    def approved(self, title):
        x = Instruction.objects.get(pk=self.ex("wiCreate", self.lead, title=title)["data"]["id"])
        self.ex("wiSave", self.lead, id=x.pk, steps=[{"text": "x"}], change_note="x")
        self.ex("wiApprove", self.admin, id=x.pk)
        return x

    def test_a_search_with_no_matches_says_so(self):
        self.approved("Knife change")
        h = self.c.get("/instructions/?q=ZZQnothing").content.decode()
        self.assertIn("No instructions in effect match this search and these filters.", h)
        self.assertNotIn("No work instructions yet", h)
        h = self.c.get("/instructions/?show=drafts&q=ZZQnothing").content.decode()
        self.assertIn("No drafts match this search and these filters.", h)

    def test_the_tabs_keep_the_search_and_filters(self):
        h = self.c.get("/instructions/?q=Knife&kind=changeover").content.decode()
        self.assertIn('href="?show=drafts&amp;q=Knife&amp;kind=changeover"', h)
        self.assertIn('href="?show=effect&amp;q=Knife&amp;kind=changeover"', h)

    def test_drafts_include_a_change_to_one_in_effect(self):
        x = self.approved("Glue bead setup")
        self.ex("wiDraft", self.lead, id=x.pk)
        h = self.c.get("/instructions/?show=drafts").content.decode()
        self.assertIn("Glue bead setup", h)
        self.assertIn("Glue bead setup", self.c.get("/instructions/").content.decode())   # still in effect too


class NoInlineHandlers(TestCase):
    def test_pages_bind_their_controls_in_script_files(self):
        pk = (TPL / "packkiosk" / "page.html").read_text()
        self.assertNotIn("onchange=", pk)
        self.assertIn('class="sv-filter" method="get" id="pk-find"', pk)   # supervisor.js submits it when Show changes
        q = (TPL / "quality" / "page.html").read_text()
        self.assertNotRegex(q, r"\son(click|change)=")
        self.assertTrue(re.search(r'id="sv-print">Print<', q))   # supervisor.js binds #sv-print to print
