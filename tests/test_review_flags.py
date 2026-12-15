"""Operator counts beside the machine's (End order, End shift), Supervisor › Review & approve, Supervisor › Red flags
and their limits in Quality › Quality report."""
import json
from datetime import timedelta

from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from hmi import engine
from hmi.models import ChangeoverPiece, Downtime, MoRun, ShiftRun
from plant.demo import seed_demo
from plant.models import Machine, Person


class ReviewFlagsTests(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        Machine.objects.filter(name="Barbara").update(feed_count_field="count", count_kind="lifetime")
        self.sh = ShiftRun.objects.get(line="Barbara", active=True)
        ShiftRun.objects.filter(pk=self.sh.pk).update(last_count=14300900, mo_count=120)
        self.lead = Person.objects.get(pin="9999")

    def cmd(self, c, p):
        return engine.execute(c, p, engine.Ctx(user=self.lead, line="Barbara", t=timezone.now()))

    def sup(self):
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        return c

    def test_end_order_keeps_the_machines_count(self):
        self.assertTrue(self.cmd("coOpen", {})["ok"])
        self.assertTrue(self.cmd("coEnd", {"checks": [True] * 20, "qty": 125, "rolls": "1"})["ok"])
        r = MoRun.objects.filter(shift=self.sh).latest("id")
        self.assertEqual((r.qty, r.machine_qty), (125, 120))

    def test_end_shift_asks_for_the_counter_then_review_and_approve(self):
        r = self.cmd("endShift", {"issues": "", "rolls": 1, "endRoll": "R1"})
        self.assertFalse(r["ok"])
        self.assertIn("counter reads now", r["error"])
        self.assertTrue(self.cmd("endShift", {"issues": "", "rolls": 1, "endRoll": "R1", "counter": "14,300,950"})["ok"])
        sh = ShiftRun.objects.get(pk=self.sh.pk)
        self.assertEqual((sh.op_counter, sh.log_counter), (14300950, 14300900))
        c = self.sup()
        h = c.get("/supervisor/?tab=review&line=Barbara").content.decode()
        self.assertIn("14,300,950", h)
        self.assertIn("(+50)", h)   # the operator's reading is 50 ahead of the machine data
        r = c.post("/supervisor/down-batch", {"back": "tab=review&line=Barbara", "ids": [sh.pk]})
        self.assertEqual(r.status_code, 302)
        sh.refresh_from_db()
        self.assertTrue(sh.approved_at and sh.approved_by)
        self.assertNotIn("14,300,950", c.get("/supervisor/?tab=review&line=Barbara").content.decode())   # off the waiting list
        self.assertIn("14,300,950", c.get("/supervisor/?tab=review&line=Barbara&result=done").content.decode())

    def test_red_flags_follow_the_limits(self):
        c = self.sup()
        self.assertIn("No red flag limits are set yet", c.get("/supervisor/?tab=flags").content.decode())
        r = c.post("/quality/", {"action": "flagLimitsSet", "downPct": "", "coMin": "45", "gapMin": "10"})
        self.assertEqual(r.status_code, 302)
        self.assertIn("Red flag limits", c.get("/quality/").content.decode())
        t = timezone.now() - timedelta(hours=2)
        Downtime.objects.create(shift=self.sh, line="Barbara", start_time=t, end_time=t + timedelta(minutes=5), minutes=5, reason="Jam")
        Downtime.objects.create(shift=self.sh, line="Barbara", start_time=t + timedelta(minutes=8), end_time=t + timedelta(minutes=12), minutes=4)
        ChangeoverPiece.objects.create(co_id="abc123", line="Barbara", start=t, end=t + timedelta(minutes=70), minutes=70, old_mo="1", new_mo="2")
        h = c.get("/supervisor/?tab=flags&line=Barbara").content.decode()
        self.assertIn("Stops close together", h)
        self.assertIn("ran 3 min between stops", h)
        self.assertIn("Long changeover", h)
        self.assertIn("70 min", h)
        self.assertNotIn("High downtime</span>", h)   # that limit is off
        self.assertFalse(c.post("/quality/", {"action": "flagLimitsSet", "downPct": "150"}).status_code == 302)   # over 100%


class QualityIssueTests(TestCase):
    """Submit quality issue: the run screen's button, a picture, the feature tapped on the model; listed in Quality ›
    Quality report and on the line's screen until Quality marks it reviewed."""
    def test_submit_list_and_review(self):
        import io

        from django.core.files.uploadedfile import SimpleUploadedFile
        from PIL import Image

        from hmi.models import QualityIssue
        cache.clear()
        seed_demo(reset=True)
        k = Client(HTTP_HX_REQUEST="true")
        k.post("/kiosk/do/station", {"line": "Barbara"})
        k.post("/kiosk/do/login", {"pin": "1111"})
        self.assertIn("Quality issue", k.get("/kiosk/v/controls").content.decode())
        h = k.get("/kiosk/m/qissue").content.decode()
        self.assertIn("pick=1", h)
        self.assertIn("Side band", h)
        buf = io.BytesIO()
        Image.new("RGB", (40, 30), (200, 30, 30)).save(buf, "PNG")
        bad = k.post("/kiosk/do/qualityIssue", {"issue": "", "feature": "Side band"})
        self.assertIn("Pick what&#x27;s wrong", bad.content.decode())
        k.post("/kiosk/do/qualityIssue", {"issue": "Side band defect", "feature": "Side band", "point": "12.5,3,-40",
                                          "notes": "lifting at the corner", "photo": SimpleUploadedFile("a.png", buf.getvalue(), "image/png")})
        q = QualityIssue.objects.get()
        self.assertEqual((q.line, q.issue, q.feature, q.point, q.photos.count()), ("Barbara", "Side band defect", "Side band", [12.5, 3.0, -40.0], 1))
        self.assertTrue(q.mo)
        self.assertIn("Side band defect · Side band (sent to Quality)", k.get("/kiosk/m/alarms").content.decode())   # the line's alarms
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        h = c.get("/quality/?kind=issue").content.decode()
        self.assertIn("Side band defect", h)
        self.assertIn(f"/api/hmi/quality-photo/{q.photos.get().pk}?size=thumb", h)
        self.assertEqual(c.get(f"/api/hmi/quality-photo/{q.photos.get().pk}")["Content-Type"], "image/jpeg")
        c.post("/quality/", {"action": "qualityIssueReview", "id": q.pk})
        q.refresh_from_db()
        self.assertTrue(q.reviewed_at)
        self.assertNotIn("sent to Quality", k.get("/kiosk/m/alarms").content.decode())

    def test_viewer_pick_mode(self):
        seed_demo(reset=True)
        c = Client()
        self.assertIn('"pick": true', c.get("/quality/viewer/app/?line=Barbara&view=1&embed=1&pick=1").content.decode())
        self.assertIn('"pick": false', c.get("/quality/viewer/app/?line=Barbara&view=1&embed=1").content.decode())
