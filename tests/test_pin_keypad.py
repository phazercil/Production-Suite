"""The on-screen number pad: a PIN typed to sign in goes in at its last digit, but a PIN being set for someone
(Team › Add person, Edit) waits for the Add / Save button."""
import json

from django.core.cache import cache
from django.test import Client, TestCase

from plant.demo import seed_demo
from plant.models import Person


class PinKeypadTests(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.c = Client(HTTP_HX_REQUEST="true")
        self.c.post("/kiosk/do/station", {"line": "Barbara"})
        self.c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")

    def test_setting_a_pin_waits_for_save(self):
        r = self.c.get("/kiosk/m/addPerson").content.decode()
        self.assertIn('name="pin" data-autosubmit="off"', r)
        p = Person.objects.exclude(pin="9999").first()
        self.assertIn('name="pin" data-autosubmit="off"', self.c.get(f"/kiosk/m/editPerson?id={p.pk}").content.decode())

    def test_signing_in_still_goes_in_at_the_last_digit(self):
        self.assertNotIn("data-autosubmit", self.c.get("/kiosk/m/login").content.decode())
        self.assertIn('inp.dataset.autosubmit !== "off"', open("static/suite/ux.js").read())
