"""The four gaps from the design review (docs/design-review.md): Admin › Audit log, what changed between work
instruction revisions (and a draft from an old one), due dates on the scheduler board, and Pending requests with
line down first and several changed at once."""
import csv
import io
import json

from django.test import Client, TestCase
from django.utils import timezone

from hmi import engine
from hmi.models import AuditLog, Person, Ticket
from instructions import diff
from instructions.models import Instruction, Revision
from plant.demo import seed_demo


def login(pin):
    c = Client()
    c.get("/maintenance/")
    c.post("/api/hmi/login", json.dumps({"pin": pin}), content_type="application/json")
    return c


class AuditLogPage(TestCase):
    def setUp(self):
        seed_demo(reset=True)
        self.admin = Person.objects.get(pin="9999")

    def test_kinds_page_filters_and_csv(self):
        AuditLog.objects.all().delete()
        assert engine.execute("ruleSet", {"k": "stopPpm", "v": 6}, engine.Ctx(user=self.admin))["ok"]
        assert engine.execute("wiCreate", {"title": "Glue station", "kind": "changeover"}, engine.Ctx(user=self.admin))["ok"]
        rule = AuditLog.objects.get(what__startswith="Rule stopPpm")
        self.assertEqual((rule.action, rule.kind, rule.by), ("ruleSet", "Settings", self.admin.name))
        self.assertEqual(AuditLog.objects.get(what__contains="Glue station").kind, "Work instructions")
        self.assertEqual(engine.audit_kind("permRole"), "People & permissions")
        self.assertEqual(engine.audit_kind("ticketSet"), "Maintenance")
        self.assertEqual(engine.audit_kind(""), "Other")
        c = login("9999")
        h = c.get("/kiosk/v/admin", {"tab": "audit"}).content.decode()
        self.assertIn("Rule stopPpm set to 6", h)
        self.assertIn("Glue station", h)
        h = c.get("/kiosk/v/admin", {"tab": "audit", "kind": "Settings"}).content.decode()
        self.assertIn("Rule stopPpm", h)
        self.assertNotIn("Glue station", h)
        self.assertIn("Nothing matches these filters", c.get("/kiosk/v/admin", {"tab": "audit", "q": "zzzz"}).content.decode())
        r = c.get("/admin/audit.csv", {"kind": "Work instructions"})
        rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
        self.assertEqual(rows[0], ["When", "Who", "Kind", "What", "Action"])
        self.assertEqual([x[2] for x in rows[1:]], ["Work instructions"])
        self.assertEqual(login("1111").get("/admin/audit.csv").status_code, 403)   # an operator


class RevisionChanges(TestCase):
    def test_compare_and_draft_from_an_old_revision(self):
        seed_demo(reset=True)
        now = timezone.now()
        x = Instruction.objects.create(doc_no="WI-500", title="Pleater", created=now, created_by="t")
        v1 = Revision.objects.create(instruction=x, rev=1, status="obsolete", author="t", created=now, updated=now, params=[{"name": "Helix #", "target": "24"}],
                                     steps=[{"id": "a", "text": "Lock out"}, {"id": "b", "text": "Set the helix"}, {"id": "c", "text": "Run a test piece"}])
        Revision.objects.create(instruction=x, rev=2, status="approved", author="t", created=now, updated=now, params=[{"name": "Helix #", "target": "26"}],
                                steps=[{"id": "a", "text": "Lock out"}, {"id": "b", "text": "Set the helix and check it"}, {"id": "d", "text": "Clean the knife"}])
        ch = diff.compare(v1, x.current())
        self.assertEqual(ch["counts"], {"added": 1, "removed": 1, "changed": 1, "moved": 0})
        self.assertEqual(ch["params"], [{"kind": "changed", "name": "Helix #", "was": "24", "now": "26"}])
        b = next(s for s in ch["steps"] if s["kind"] == "changed")
        self.assertEqual([(w["op"], w["t"]) for w in b["text"]], [("=", "Set the helix"), ("+", " and check it")])
        c = login("9999")
        h = c.get(f"/instructions/{x.pk}/").content.decode()
        self.assertIn("What changed · rev 1 → rev 2", h)
        self.assertIn("<ins> and check it</ins>", h)
        self.assertIn("Start a draft from rev 1", h)
        c.post("/instructions/do/wiDraft", {"id": x.pk, "from_rev": "1"})
        self.assertEqual([s["text"] for s in x.draft().steps], ["Lock out", "Set the helix", "Run a test piece"])
        self.assertIn("What changed · rev 2 → rev 3", c.get(f"/instructions/{x.pk}/?view=1").content.decode())   # the approver's view


class SchedulerDue(TestCase):
    def test_board_draws_due_markers(self):
        js = open("static/scheduler/scheduler.js").read()
        self.assertIn('class="duemark', js)
        self.assertIn("${dues}", js)

    def test_totals_are_right_as_soon_as_the_board_is_drawn(self):
        """The board is drawn with the totals of everything loaded; they're put right for what's on screen in the same
        step, not on a timer, or they flicker on every click."""
        js = open("static/scheduler/scheduler.js").read()
        body = js[js.index("function onBoardScroll(first){"):]
        self.assertLess(body.index("if(first)updateTotals(t0,t1);"), body.index("setTimeout("))


class PendingBulk(TestCase):
    def test_line_down_first_and_several_at_once(self):
        seed_demo(reset=True)
        now = timezone.now()
        Ticket.objects.all().delete()
        a = Ticket.objects.create(t=now, machine="Barbara", by="T", type="Test one", priority="Medium")
        b = Ticket.objects.create(t=now, machine="Barbara", by="T", type="Test two", priority="Medium")
        d = Ticket.objects.create(t=now, machine="Salvatore", by="T", type="Knife broke", priority="High")
        c = login("9999")
        h = c.get("/maintenance/?tab=requests").content.decode()
        self.assertLess(h.index("Line down · high priority"), h.index("Knife broke"))
        self.assertLess(h.index("Knife broke"), h.index("Other requests"))
        self.assertIn('form="mt-bulk" data-mt-pick', h)
        r = c.post("/maintenance/do/ticketBulk", {"id": [a.pk, b.pk], "status": "Cancelled", "note": "tests", "back": "/maintenance/?tab=requests"})
        self.assertIn("2+requests+set+to+Cancelled", r["Location"])
        self.assertEqual(sorted(Ticket.all_objects.filter(status="Cancelled").values_list("pk", flat=True)), sorted([a.pk, b.pk]))
        self.assertEqual(Ticket.objects.get(pk=d.pk).status, "Open")
        self.assertIn("err=", c.post("/maintenance/do/ticketBulk", {"status": "Closed", "back": "/maintenance/"})["Location"])
