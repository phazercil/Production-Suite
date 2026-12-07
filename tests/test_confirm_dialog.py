"""Admin's "Are you sure?" dialog: its button sends the action's values (hx-params names them; "none" sent nothing)."""
import html
import json
import re

from django.core.cache import cache
from django.test import Client, TestCase

from plant.demo import seed_demo
from plant.models import Machine


class ConfirmDialogTests(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.c = Client(HTTP_HX_REQUEST="true")
        self.c.post("/kiosk/do/login", {"pin": "9999"})

    def test_remove_machine_button_sends_its_values(self):
        h = self.c.get("/kiosk/m/confirm?a=run&k=lineDel&c=lineDel&id=Salvatore").content.decode()
        btn = re.search(r'<button[^>]*hx-post="/kiosk/do/run"[^>]*>', h).group(0)
        vals = json.loads(html.unescape(re.search(r"hx-vals='([^']*)'", btn).group(1)))
        params = re.search(r'hx-params="([^"]*)"', btn).group(1).split(",")
        self.assertEqual(vals, {"c": "lineDel", "id": "Salvatore"})
        self.assertEqual(sorted(params), ["c", "id"])
        self.c.post("/kiosk/do/run", {k: vals[k] for k in params}, HTTP_X_IN_MODAL="1")
        self.assertFalse(Machine.objects.filter(name="Salvatore").exists())
