"""Maintenance like MaintainX: work orders as a list with the one picked beside it, the status board, procedures (fix
guides suggested on a work order and added as its checklist, with pass/fail and readings), a part's Details and Usage
history, parts readiness on PMs, and an asset's bill of materials."""
import json

from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from hmi import engine
from hmi.models import PMTask, Ticket
from maintenance import readiness
from maintenance.models import Asset, InventoryItem, InventoryMove, PMPart, Procedure, Reservation
from maintenance.procedures import for_ticket
from plant.demo import seed_demo
from plant.models import Person


class Base(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.ctx = engine.Ctx(user=Person.objects.get(pin="9999"))
        self.c = Client()
        self.c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        now = self.now = timezone.now()
        self.bander = Asset.objects.create(name="Bander", machine="Barbara", kind="machine", tag="BAR-M01")
        self.head = Asset.objects.create(name="Glue head", machine="Barbara", kind="assembly", parent=self.bander)
        self.t = Ticket.objects.create(t=now, by="J. Ortiz", machine="Barbara", line="Barbara", type="Air / pneumatics",
                                       notes="Fault E-204 on the panel", asset=self.head)

    def run_(self, name, **p):
        r = engine.execute(name, p, self.ctx)
        self.assertTrue(r["ok"], r)
        return r


class WorkOrders(Base):
    def test_list_panel_and_board(self):
        h = self.c.get(f"/maintenance/?tab=requests&wo={self.t.pk}").content.decode()
        self.assertIn('class="card wo-list"', h)
        self.assertIn(f'id="r{self.t.pk}"', h)   # the one picked, open beside the list
        p = self.c.get(f"/maintenance/?tab=requests&wo={self.t.pk}", HTTP_HX_REQUEST="true", HTTP_HX_TARGET="mt-wo").content.decode()
        self.assertNotIn("sv-tabs", p)   # just the panel
        self.assertIn("Fault E-204", p)
        b = self.c.get("/maintenance/?tab=board").content.decode()
        self.assertIn('data-col="In progress"', b)
        self.assertIn(f'data-card="{self.t.pk}"', b)
        r = self.c.post("/maintenance/do/ticketSet", {"id": self.t.pk, "status": "In progress", "back": "/maintenance/?tab=board"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Ticket.objects.get(pk=self.t.pk).status, "In progress")


class Procedures(Base):
    def test_fix_guide_suggested_added_and_worked(self):
        r = self.c.post("/maintenance/procedure", {"name": "Bander: air pressure low", "kind": "fix", "active": "1", "issues": ["Air / pneumatics"],
                                                   "codes": "E-204", "assets": [self.bander.pk],
                                                   "step_text": ["Lock out the bander", "Check the regulator", "Pressure at the head", "Leak test", ""],
                                                   "step_kind": ["note", "check", "reading", "passfail", "check"], "step_unit": ["", "", "psi", "", ""]})
        self.assertEqual(r.status_code, 302)
        p = Procedure.objects.get()
        self.assertEqual([s["kind"] for s in p.steps], ["note", "check", "reading", "passfail"])
        self.assertEqual(for_ticket(self.t)[0]["why"], "issue Air / pneumatics, this equipment, error E-204")
        other = Ticket.objects.create(t=self.now, by="x", machine="Salvatore", type="Pleater jam")
        self.assertEqual(for_ticket(other), [])
        h = self.c.get(f"/maintenance/?tab=requests&wo={self.t.pk}").content.decode()
        self.assertIn("Bander: air pressure low", h)
        self.run_("woProcedure", id=self.t.pk, proc=p.pk)
        self.assertFalse(engine.execute("woProcedure", {"id": self.t.pk, "proc": p.pk}, self.ctx)["ok"])   # once
        cl = Ticket.objects.get(pk=self.t.pk).checklist
        self.assertEqual([c["done"] for c in cl], [True, False, False, False])   # a note needs no tick
        self.run_("woCheck", id=self.t.pk, i=1, done="1")
        self.run_("woCheck", id=self.t.pk, i=2, value="78.5")
        self.assertFalse(engine.execute("woCheck", {"id": self.t.pk, "i": 2, "value": "lots"}, self.ctx)["ok"])
        r = self.run_("woCheck", id=self.t.pk, i=3, result="fail")
        self.assertIn("Failed", r["msg"])
        cl = Ticket.objects.get(pk=self.t.pk).checklist
        self.assertEqual((cl[2]["value"], cl[3]["result"], all(c["done"] for c in cl)), (78.5, "fail", True))
        h = self.c.get(f"/maintenance/?tab=requests&wo={self.t.pk}").content.decode()
        self.assertIn('value="78.5"', h)
        self.assertIn("Bander: air pressure low", h)
        self.assertIn("Repair guides", self.c.get(f"/maintenance/?tab=procedures&p={p.pk}").content.decode())


class Parts(Base):
    def test_details_usage_readiness_and_bom(self):
        belt = InventoryItem.objects.create(name="Drive belt", code="SP-00901", qty=3, min_qty=2, unit_cost=12.5, location="Bin 4")
        seal = InventoryItem.objects.create(name="Seal kit", code="SP-00902", qty=1)
        sensor = InventoryItem.objects.create(name="Pressure sensor", code="SP-00903", qty=0)
        belt.fit_assets.add(self.head)
        InventoryMove.objects.create(item=belt, kind="used", qty=2, machine="Barbara", asset=self.head, t=self.now, by="Sam")
        task = PMTask.objects.create(machine="Barbara", asset=self.bander, title="Rebuild the head", every=90, unit="days", created=self.now)
        for it, n in ((belt, 2), (seal, 1), (sensor, 1)):
            PMPart.objects.create(task=task, item=it, qty=n)
        other = Ticket.objects.create(t=self.now, by="x", machine="Salvatore", type="Other")
        Reservation.objects.create(item=seal, ticket=other, qty=1, t=self.now, by="x")   # the only seal is spoken for
        R = readiness.for_tasks([task])[task.pk]
        self.assertEqual([r["state"] for r in R["rows"]], ["ok", "out", "out"])
        self.assertEqual((R["ready"], R["total"]), (1, 3))
        h = self.c.get("/maintenance/?tab=pm").content.decode()
        self.assertIn("parts 1/3 ready", h)
        pm_wo = Ticket.objects.create(t=self.now, by="PM", machine="Barbara", type="PM · Rebuild the head", pm=task)
        h = self.c.get(f"/maintenance/?tab=requests&wo={pm_wo.pk}").content.decode()
        self.assertIn("1 of 3 ready", h)
        self.assertIn("Out of stock", h)
        d = self.c.get(f"/maintenance/?tab=inventory&part={belt.pk}").content.decode()
        self.assertIn("SP-00901", d)
        self.assertIn("Bill of materials".lower(), d.lower())
        self.assertIn("Rebuild the head", d)   # used by that PM
        u = self.c.get(f"/maintenance/?tab=inventory&part={belt.pk}&pt=usage").content.decode()
        self.assertIn("Sam", u)
        self.assertIn("Used, 30 days", u)
        a = self.c.get(f"/maintenance/?tab=assets&a={self.head.pk}&dt=parts").content.decode()
        self.assertIn("Spare parts for it", a)
        self.assertIn("SP-00901", a)
