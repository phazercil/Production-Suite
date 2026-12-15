"""End of Shift report: the review summary worked out from the records (failed QC checks with no decision, stops
with no reason, unacknowledged notes, open maintenance requests), failed checks first, and the section jump list."""
import json
from datetime import timedelta

from django.core.cache import cache
from django.test import Client, TestCase

from hmi.models import Downtime, QCCheck, ShiftNote, ShiftRun, Ticket
from plant.demo import seed_demo


class ShiftReportReview(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.sh = ShiftRun.objects.get(line="Barbara", active=True)
        self.c = Client()
        self.c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")

    def page(self):
        return self.c.get(f"/supervisor/log/{self.sh.pk}/")

    def count(self, r, label):
        return [x["n"] for x in r.context["P"]["review"]["all"] if x["label"].startswith(label)][0]

    def test_counts_come_from_the_records(self):
        Downtime.objects.filter(shift=self.sh).update(reason="Jam or misfeed")
        Ticket.objects.filter(shift=self.sh).update(status="Closed")
        ShiftNote.objects.filter(shift=self.sh).update(acked_by="S. Lead")
        QCCheck.objects.filter(shift=self.sh, passed=False).update(review="approved")
        r = self.page()
        self.assertEqual(r.context["P"]["review"]["todo"], [])
        self.assertContains(r, "NOTHING TO REVIEW")
        d = Downtime.objects.filter(shift=self.sh).first()
        Downtime.objects.filter(pk=d.pk).update(reason="")
        ShiftNote.objects.create(shift=self.sh, t=self.sh.start + timedelta(minutes=5), line="Barbara", by="J. Ortiz", text="Glue pot running hot")
        r = self.page()
        self.assertContains(r, "NEEDS REVIEW")
        self.assertEqual(self.count(r, "Stop"), 1)
        self.assertEqual(self.count(r, "Operator note"), 1)
        self.assertEqual(self.count(r, "Maintenance request"), 0)
        self.assertContains(r, "Not acknowledged yet")
        self.assertContains(r, 'class="sv-flag"')                           # the stop with no reason is marked

    def test_failed_checks_first_and_undecided_counted(self):
        QCCheck.objects.filter(shift=self.sh).update(passed=True, review="")
        last = QCCheck.objects.filter(shift=self.sh).order_by("-t").first()
        QCCheck.objects.filter(pk=last.pk).update(passed=False, review="pending")
        r = self.page()
        self.assertEqual(r.context["P"]["qcList"][0].pk, last.pk)
        self.assertEqual(self.count(r, "Failed QC"), 1)
        QCCheck.objects.filter(pk=last.pk).update(review="disapproved")     # a decision either way clears it
        self.assertEqual(self.count(self.page(), "Failed QC"), 0)

    def test_sections_and_jump_list(self):
        r = self.page().content.decode()
        for sid in ("overview", "production", "downtime", "quality", "changeovers", "materials", "notes", "corrections"):
            self.assertIn(f'id="{sid}"', r)
            self.assertIn(f'href="#{sid}"', r)
        self.assertIn("No corrections: this log is as it was recorded.", r)
