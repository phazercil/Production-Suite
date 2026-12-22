"""Start of shift: the scanned MO shows its part number (big) with the MO under it; an unknown number says so."""
from django.core.cache import cache
from django.test import Client, TestCase

from plant.demo import seed_demo
from plant.models import MO


class StartShiftPart(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.c = Client(HTTP_HX_REQUEST="true")
        self.c.post("/kiosk/do/station", {"line": "Barbara"})
        self.mo = MO.objects.filter(status="OPEN").first()

    def test_scanned_mo_shows_its_part(self):
        r = self.c.get("/kiosk/r/coPick", {"line": "Barbara", "mo": self.mo.number})
        self.assertContains(r, f"<b>{self.mo.part}</b>", html=False)
        self.assertContains(r, f"MO {self.mo.floor_number}")

    def test_unknown_number_says_so(self):
        self.assertContains(self.c.get("/kiosk/r/coPick", {"line": "Barbara", "mo": "999999"}), "No open MO 999999 on file")

    def test_queue_chips_put_the_part_first(self):
        from hmi.models import ShiftRun
        ShiftRun.objects.filter(line="Barbara").update(active=False, active_machine=None)
        q = MO.objects.filter(line__name="Barbara", status="OPEN").order_by("seq").first()
        self.c.post("/kiosk/do/login", {"pin": "1111"})
        r = self.c.get("/kiosk/m/start", {"line": "Barbara"})
        self.assertContains(r, f"<b>{q.part}</b> <small>MO {q.floor_number}</small>", html=False)
