"""Work instructions: only on machines with an asset, brought up by a machine error code, tools and consumables from
Inventory, Maintenance instructions the operator does or asks Maintenance for, and instructions on a timer."""
import json
from datetime import timedelta

from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from hmi import engine
from hmi.models import MachineError, ShiftRun, Ticket
from instructions.cmds import due, for_errors, for_station, timed_for
from instructions.models import Done, Instruction
from maintenance.models import Asset, InventoryItem
from plant.demo import seed_demo
from plant.models import Machine, Person


class WiExtras(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.admin = Person.objects.get(pin="9999")
        self.lead = Person.objects.filter(role="lead").first()
        self.bar = Machine.objects.get(name="Barbara")
        self.sal = Machine.objects.get(name="Salvatore")
        self.sh = ShiftRun.objects.get(line="Barbara", active=True)
        self.part = self.sh.mo.part if self.sh.mo else ""
        self.brush = InventoryItem.objects.create(name="Nozzle brush", kind="tool")
        self.wash = InventoryItem.objects.create(name="Wash solution", kind="consumable", location="Cabinet 3")
        self.belt = InventoryItem.objects.create(name="Idler pulley", kind="part")

    def ex(self, name, user, **p):
        return engine.execute(name, p, engine.Ctx(user=user))

    def wi(self, kind="maintenance", **extra):
        r = self.ex("wiCreate", self.lead, title="Cleaning Inkjet", kind=kind, parts="", machines=[])
        x = Instruction.objects.get(pk=r["data"]["id"])
        self.assertTrue(self.ex("wiSave", self.lead, id=x.pk, change_note="First", steps=[{"text": "Cycle off the inkjet"}])["ok"])
        self.assertTrue(self.ex("wiApprove", self.admin, id=x.pk)["ok"])
        r = self.ex("wiMeta", self.lead, id=x.pk, title=x.title, kind=kind, parts="", machines=[], **extra)
        self.assertTrue(r["ok"], r)
        x.refresh_from_db()
        return x

    def test_saved_details(self):
        x = self.wi(assets="Glue Head", errors="1005, 1203", every="30", doer="request",
                    tools=[str(self.brush.pk), str(self.belt.pk)], consumables=[str(self.wash.pk)])
        self.assertEqual(x.extra, {"assets": ["Glue Head"], "errors": ["1005", "1203"], "every": 30, "doer": "request",
                                   "tools": [self.brush.pk], "consumables": [self.wash.pk]})     # a spare part isn't a tool
        self.assertIn("from 5 minutes", self.ex("wiMeta", self.lead, id=x.pk, title=x.title, kind=x.kind, machines=[], every="2")["error"])
        y = self.wi(kind="operation", doer="request")
        self.assertNotIn("doer", {k: v for k, v in y.extra.items() if v != "operator"})          # only Maintenance ones ask Maintenance

    def test_only_on_machines_with_the_asset(self):
        x = self.wi(assets="Glue Head")
        self.assertNotIn(x.pk, [d["x"].pk for d in for_station(self.bar, self.part)])
        Asset.objects.create(name="Glue head", machine="Barbara")                   # (any case)
        self.assertIn(x.pk, [d["x"].pk for d in for_station(self.bar, self.part)])
        self.assertNotIn(x.pk, [d["x"].pk for d in for_station(self.sal, self.part)])

    def test_brought_up_by_an_error(self):
        x = self.wi(errors="1005", doer="request")
        self.assertEqual(for_errors(self.bar, self.part, ["9"]), [])
        self.assertEqual([(h["x"].pk, h["codes"]) for h in for_errors(self.bar, self.part, ["1005"])], [(x.pk, ["1005"])])
        Machine.objects.filter(pk=self.bar.pk).update(error_src={"type": "feed", "field": "err"})
        MachineError.objects.create(machine=self.bar, line="Barbara", start=timezone.now(), code="1005", text="REPAIR OPEN", source="feed")
        k = Client(HTTP_HX_REQUEST="true")
        k.post("/kiosk/do/station", {"line": "Barbara"})
        k.post("/api/hmi/login", json.dumps({"pin": "1111"}), content_type="application/json")
        self.assertIn(f"Error 1005 on Barbara: see {x.doc_no} Cleaning Inkjet. Maintenance does it", k.get("/kiosk/m/alarms").content.decode())
        page = k.get("/kiosk/v/instructions").content.decode()
        self.assertIn("The machine is showing error 1005", page)
        self.assertIn("Request maintenance", page)
        k.post("/kiosk/do/wiRequest", {"id": x.pk, "codes": "1005"})
        t = Ticket.objects.latest("id")
        self.assertEqual((t.machine, t.type), ("Barbara", "Work instruction"))
        self.assertIn(f"{x.doc_no} Cleaning Inkjet (machine error 1005)", t.notes)

    def test_on_a_timer(self):
        x = self.wi(kind="operation", every="30")
        sh = ShiftRun.objects.get(pk=self.sh.pk)
        start = sh.start
        self.assertFalse(due(x, "Barbara", sh, start + timedelta(minutes=29))["due"])
        self.assertTrue(due(x, "Barbara", sh, start + timedelta(minutes=30))["due"])
        Done.objects.create(instruction=x, who="J", machine="Barbara", t=start + timedelta(minutes=31))
        d = due(x, "Barbara", sh, start + timedelta(minutes=45))
        self.assertEqual((d["due"], d["at"]), (False, start + timedelta(minutes=61)))
        self.assertEqual(timed_for(self.bar, self.part, sh, start + timedelta(minutes=62))[0]["x"].pk, x.pk)
        k = Client(HTTP_HX_REQUEST="true")
        k.post("/kiosk/do/station", {"line": "Barbara"})
        k.post("/api/hmi/login", json.dumps({"pin": "1111"}), content_type="application/json")
        k.post("/kiosk/do/wiDone", {"id": x.pk})
        self.assertEqual(Done.objects.filter(instruction=x, machine="Barbara").count(), 2)

    def test_tools_and_consumables_on_the_kiosk(self):
        self.wi(tools=[str(self.brush.pk)], consumables=[str(self.wash.pk)])
        k = Client(HTTP_HX_REQUEST="true")
        k.post("/kiosk/do/station", {"line": "Barbara"})
        page = k.get("/kiosk/v/instructions").content.decode()
        self.assertIn("<b>Tools:</b> Nozzle brush", page)
        self.assertIn("Wash solution (Cabinet 3)", page)

    def test_inventory_kinds(self):
        a = Client()
        a.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        a.post("/maintenance/do/itemSave", {"name": "Torque wrench", "kind": "tool", "unit": "each", "back": "/maintenance/?tab=inventory"})
        self.assertEqual(InventoryItem.objects.get(name="Torque wrench").kind, "tool")
        r = a.get("/maintenance/?tab=inventory&kind=tool").content.decode()
        self.assertIn("Torque wrench", r)
        self.assertNotIn("Idler pulley", r)
