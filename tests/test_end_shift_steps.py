"""End shift in four steps: finish logging downtime, the roll the MO was left off on (when it carries on), review the
shift report, issues or notes; then submit."""
from datetime import timedelta

from django.core.cache import cache
from django.test import Client, TestCase

from hmi.models import Downtime, RollTag, ShiftRun
from plant.demo import seed_demo
from plant.models import PlantSettings


class EndShiftSteps(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        st = PlantSettings.load()
        st.config["rules"]["rollPhotos"] = 0
        st.save()
        cache.clear()
        self.c = Client(HTTP_HX_REQUEST="true")
        self.c.post("/kiosk/do/station", {"line": "Barbara"})
        self.c.post("/kiosk/do/login", {"pin": "9999"})
        self.sh = ShiftRun.objects.get(line="Barbara", active=True)
        Downtime.objects.filter(shift=self.sh).update(reason="Jam or misfeed")
        t = self.sh.start + timedelta(minutes=30)
        self.d = Downtime.objects.create(shift=self.sh, line="Barbara", start_time=t, end_time=t + timedelta(minutes=12), minutes=12)
        RollTag.objects.create(shift=self.sh, line="Barbara", t=t, roll="R-5521", by="test")

    def test_dialog_has_the_four_steps(self):
        r = self.c.get("/kiosk/m/end")
        for step in ("1. Finish logging downtime", "2. The roll you left off on", "3. Review your shift report", "4. Issues or notes"):
            self.assertContains(r, step)
        self.assertContains(r, f'name="dtr_{self.d.pk}"')          # the stop without a reason, with a reason picker
        self.assertContains(r, 'value="R-5521"')                   # the roll on the machine, offered
        self.assertContains(r, "Submit shift report and end shift")

    def test_submit_saves_reasons_roll_and_notes(self):
        r = self.c.post("/kiosk/do/endShift", {"rolls": "1", f"dtr_{self.d.pk}": "Jam or misfeed", "endRoll": "R-5522",
                                               "issues": "Glue head dripping"})
        self.assertEqual(r.status_code, 200)
        sh = ShiftRun.objects.get(pk=self.sh.pk)
        self.assertFalse(sh.active)
        self.assertEqual(sh.end_roll, "R-5522")
        self.assertEqual(sh.end_issues, "Glue head dripping")
        self.assertEqual(Downtime.objects.get(pk=self.d.pk).reason, "Jam or misfeed")
        rep = self.c.get("/kiosk/v/end-of-shift")
        self.assertContains(rep, "Roll left off on:</b> R-5522")

    def test_the_roll_is_asked_when_the_mo_carries_on(self):
        r = self.c.post("/kiosk/do/endShift", {"rolls": "1", "issues": ""})
        self.assertContains(r, "Enter the roll you left off on")
        self.assertTrue(ShiftRun.objects.get(pk=self.sh.pk).active)

    def test_no_roll_question_without_an_mo(self):
        ShiftRun.objects.filter(pk=self.sh.pk).update(mo=None)
        r = self.c.get("/kiosk/m/end")
        self.assertContains(r, "No MO is running, so there's no roll to pass on.")
        self.assertNotContains(r, 'name="endRoll"')

    def test_a_stop_from_another_shift_is_not_changed(self):
        other = Downtime.objects.create(line="Barbara", start_time=self.d.start_time, end_time=self.d.end_time, minutes=12)
        self.c.post("/kiosk/do/endShift", {"rolls": "1", "endRoll": "R1", f"dtr_{other.pk}": "Jam or misfeed", "issues": ""})
        self.assertIsNone(Downtime.objects.get(pk=other.pk).reason)
