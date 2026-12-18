"""Stops and error codes attached to a maintenance request on the kiosk (hmi/ticketstops.py)."""
import json
from datetime import timedelta

from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from hmi import engine
from hmi.models import Downtime, MachineError, ShiftRun, Ticket
from maintenance.cmms import ticket_down
from plant.demo import seed_demo

from .test_suite import no_planned_time


class TicketStops(TestCase):
    def setUp(self):
        no_planned_time(self)
        cache.clear()
        seed_demo(reset=True)
        self.c = Client()
        self.c.post("/api/hmi/login", json.dumps({"pin": "1111"}), content_type="application/json")
        self.cmd = lambda n, p: self.c.post("/api/hmi/cmd", json.dumps({"name": n, "p": p, "line": "Barbara"}), content_type="application/json").json()   # noqa: E731
        assert self.cmd("coOpen", {})["ok"]
        assert self.cmd("coEnd", {"rolls": 1, "checks": [True] * 10, "qty": 100, "scrap": 0})["ok"]
        self.sh = ShiftRun.objects.get(line="Barbara", active=True)
        now = timezone.now()
        self.d1 = Downtime.objects.create(shift=self.sh, line="Barbara", start_time=now - timedelta(minutes=50), end_time=now - timedelta(minutes=40), minutes=10)
        self.d2 = Downtime.objects.create(shift=self.sh, line="Barbara", start_time=now - timedelta(minutes=30), end_time=now - timedelta(minutes=25),
                                          minutes=5, reason="Jam or misfeed")
        MachineError.objects.create(line="Barbara", start=now - timedelta(minutes=48), end=now - timedelta(minutes=45), code="E-204", source="feed")
        MachineError.objects.create(line="Barbara", start=now - timedelta(minutes=10), code="E-310", source="feed")   # showing now

    def test_attached_stops_and_codes(self):
        page = self.c.get("/kiosk/m/ticket").content.decode()
        self.assertIn(f'name="stop" value="{self.d1.pk}"', page)
        self.assertIn("E-204", page)
        r = self.cmd("ticketAdd", {"machine": "Barbara", "type": "Mechanical", "priority": "High", "notes": "jams", "stops": [str(self.d1.pk), str(self.d2.pk)]})
        self.assertTrue(r["ok"], r)
        self.assertIn("2 stops", r["msg"])
        t = Ticket.objects.get(pk=r["data"]["id"])
        self.assertEqual(t.codes, ["E-204"])
        self.d1.refresh_from_db()
        self.d2.refresh_from_db()
        self.assertEqual((self.d1.ticket_id, self.d2.ticket_id), (t.pk, t.pk))
        self.assertEqual(self.d1.reason, "Maintenance")   # had none: Mechanical isn't a downtime reason, Maintenance is
        self.assertEqual(self.d2.reason, "Jam or misfeed")   # kept
        self.assertGreaterEqual(round(ticket_down(t, timezone.now())), 15)   # its stops, whole, though they began before it was sent
        page = self.c.get("/kiosk/m/ticket").content.decode()
        self.assertIn(f"on ticket #{t.pk}", page)   # can't go on a second one

    def test_the_stop_going_on_now(self):
        self.sh.stop_start = timezone.now() - timedelta(minutes=12)
        self.sh.save(update_fields=["stop_start"])
        r = self.cmd("ticketAdd", {"machine": "Barbara", "type": "Electrical", "priority": "High", "notes": "", "stops": ["now"]})
        self.assertTrue(r["ok"], r)
        t = Ticket.objects.get(pk=r["data"]["id"])
        self.assertEqual((t.stop_from, t.codes), (self.sh.stop_start, ["E-310"]))
        engine.close_stop(self.sh, timezone.now())   # the line runs again
        d = Downtime.objects.get(shift=self.sh, ticket=t)
        self.assertEqual(d.start_time, t.stop_from)
