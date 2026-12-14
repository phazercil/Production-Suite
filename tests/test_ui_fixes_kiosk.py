"""UI review fixes on the Operator Kiosk, Line Display and the shared screen shell (December 2026): the Line Display keeps
refreshing, the changeover keeps a picked MO through refreshes, "Other…" reasons from the Downtime page close their
dialog, Call maintenance swaps its issue list in, Auto QC buttons follow the permission, Split is a real button and
every page carries the plant time zone for its clocks."""
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import Client, TestCase

from hmi import engine
from hmi.models import Downtime, ShiftRun
from plant.demo import seed_demo
from plant.models import Person
from plant.util import now

from .test_suite import no_planned_time


class KioskUIFixTests(TestCase):
    def setUp(self):
        no_planned_time(self)
        p = mock.patch.object(engine, "roll_over", side_effect=lambda sh, t: sh)
        p.start()
        self.addCleanup(p.stop)
        cache.clear()
        seed_demo(reset=True)
        self.sh = ShiftRun.objects.filter(line="Barbara", active=True).select_related("mo").first()

    def kiosk(self, pin):
        c = Client(HTTP_HX_REQUEST="true")
        c.post("/kiosk/do/station", {"line": "Barbara"})
        c.post("/kiosk/do/login", {"pin": pin})
        return c

    def stop(self):
        t = now() - timedelta(minutes=40)
        return Downtime.objects.create(shift=self.sh, line="Barbara", start_time=t, end_time=t + timedelta(minutes=10), minutes=10)

    # bug 2: the region keeps its own wrapper (and so its hx-get) when it refreshes
    def test_line_display_region_swaps_inside_its_wrapper(self):
        h = Client().get("/display/Barbara/").content.decode()
        i = h.index('id="ld-body"')
        tag = h[h.rindex("<", 0, i):h.index(">", i)]
        self.assertIn('hx-swap="innerHTML"', tag)
        self.assertIn("hx-get=", tag)

    # bug 4: a chip's MO stays in the dialog's own refresh address
    def test_changeover_refresh_keeps_the_picked_mo(self):
        lead = engine.Ctx(user=Person.objects.get(pin="4444"), line="Barbara")
        self.assertTrue(engine.execute("coOpen", {}, lead)["ok"])
        r = engine.execute("coEnd", {"rolls": 1, "qty": self.sh.mo_count, "checks": [True] * 10}, lead)
        self.assertTrue(r["ok"], r)
        c = self.kiosk("4444")
        h = c.get("/kiosk/m/changeover?refresh=1&mo=90210").content.decode()
        self.assertIn("/kiosk/m/changeover?refresh=1&amp;mo=90210", h)
        self.assertIn('value="90210"', h)
        h = c.get("/kiosk/m/changeover").content.decode()
        self.assertIn('hx-get="/kiosk/m/changeover?refresh=1"', h)   # nothing picked: the first queued MO, as before

    # bug 24: "Other…" from the Downtime page closes its dialog instead of opening the stop prompt
    def test_other_reason_from_downtime_page_closes_its_dialog(self):
        d = self.stop()
        c = self.kiosk("4444")
        h = c.post("/kiosk/do/downtimeSet", {"id": str(d.pk), "reason": "__other", "back": ""}).content.decode()
        self.assertIn('name="back" value=""', h)
        r = c.post("/kiosk/do/downtimeSet", {"id": str(d.pk), "reason": "Forklift in the way", "back": ""}, HTTP_X_IN_MODAL="1")
        self.assertIn("suite:closeModal", r["HX-Trigger"])
        self.assertNotIn("Why did the line stop", r.content.decode())
        self.assertEqual(Downtime.objects.get(pk=d.pk).reason, "Forklift in the way")

    def test_other_reason_from_the_stop_prompt_still_goes_back_to_it(self):
        d = self.stop()
        c = self.kiosk("4444")
        h = c.post("/kiosk/do/downtimeSet", {"id": str(d.pk), "reason": "__other", "back": "downPrompt"}).content.decode()
        self.assertIn('name="back" value="downPrompt"', h)

    # bug 12: the machine select puts the new issue list into the Issue select
    def test_ticket_machine_select_swaps_the_issue_list_in(self):
        h = self.kiosk("1111").get("/kiosk/m/ticket").content.decode()
        i = h.index('hx-get="/kiosk/r/ticketIssues"')
        tag = h[h.rindex("<", 0, i):h.index(">", i)]
        self.assertIn('hx-swap="innerHTML"', tag)

    # bug 26: the Auto QC buttons are off for someone who can't change them, like the select beside them
    def test_auto_qc_buttons_follow_the_permission(self):
        h = self.kiosk("1111").get("/kiosk/v/qc-log").content.decode()
        self.assertIn("needs the Day-to-day lists permission", h)   # the demo operator can't change them
        for v in ("1", "0"):
            i = h.index(f'"v:b": "{v}"')
            self.assertIn("disabled", h[i:h.index(">", i)])

    # bug 27: Split is a full-size button
    def test_split_is_a_button_you_can_hit(self):
        self.stop()
        h = self.kiosk("4444").get("/kiosk/v/downtime").content.decode()
        i = h.index("/kiosk/m/dsplit")
        self.assertIn('class="btn ghost sm"', h[h.rindex("<", 0, i):i])

    # bug 10: every page tells its clocks the plant's time zone
    def test_pages_carry_the_plant_time_zone(self):
        from django.conf import settings
        h = Client().get("/display/Barbara/?view=1").content.decode()
        self.assertIn(f'data-tz="{settings.TIME_ZONE}"', h[h.index("<body"):h.index(">", h.index("<body"))])
