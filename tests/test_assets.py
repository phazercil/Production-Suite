"""Maintenance › Assets: the equipment workspace. The tree's rules (no asset under itself or across machines),
taking out of service, retiring and deleting without losing history, calibration hold, meter health, and the
explorer, detail panel and form the page shows."""
import json
from datetime import timedelta

from django.db.models import ProtectedError
from django.test import Client, TestCase
from django.utils import timezone

from hmi import engine, pm
from hmi.models import PMTask, Ticket
from maintenance import assets, cmms
from maintenance.models import Asset, AssetEvent, Calibration, InventoryItem, Meter, MeterReading
from maintenance.views import schedule
from plant.demo import seed_demo
from plant.models import Machine, Person


class Base(TestCase):
    def setUp(self):
        seed_demo(reset=True)
        self.me = Person.objects.get(pin="9999")
        self.ctx = engine.Ctx(user=self.me)
        self.now = timezone.now()

    def run_(self, cmd_, **p):
        r = engine.execute(cmd_, p, self.ctx)
        self.assertTrue(r["ok"], r)
        return r

    def no(self, cmd_, **p):
        r = engine.execute(cmd_, p, self.ctx)
        self.assertFalse(r["ok"], r)
        return r["error"]

    def add(self, name, **p):
        return Asset.objects.get(pk=self.run_("assetSave", name=name, **p)["data"]["id"])

    def tree(self):
        self.p7 = self.add("P7 Pleater", kind="machine", machine="Barbara", tag="EQ-1", serial="MV-22871", make="Mec-Vil", model="P7")
        self.head = self.add("Pleater head", kind="assembly", parent=self.p7.pk)
        self.knife = self.add("Knife holder", kind="component", parent=self.head.pk, tag="EQ-3")
        self.oven = self.add("Curing oven", kind="machine", machine="Salvatore")


class Hierarchy(Base):
    def test_child_takes_its_parents_machine_without_one_picked(self):
        self.tree()
        self.assertEqual((self.head.machine, self.knife.machine, self.knife.parent), ("Barbara", "Barbara", self.head))

    def test_not_under_itself_or_anything_under_it(self):
        self.tree()
        self.assertIn("under itself", self.no("assetSave", id=self.p7.pk, name="P7 Pleater", machine="Barbara", parent=self.p7.pk))
        self.assertIn("can't go under it", self.no("assetSave", id=self.p7.pk, name="P7 Pleater", machine="Barbara", parent=self.knife.pk))
        self.assertIsNone(Asset.objects.get(pk=self.p7.pk).parent)

    def test_parent_on_another_machine_is_refused(self):
        self.tree()
        e = self.no("assetSave", name="Fan", machine="Barbara", parent=self.oven.pk)
        self.assertIn("has to be on Salvatore", e)
        self.assertFalse(Asset.objects.filter(name="Fan").exists())
        self.assertIn("has to be on Salvatore", self.no("assetSave", id=self.knife.pk, name="Knife holder", machine="Barbara", parent=self.oven.pk))

    def test_moving_an_asset_takes_what_is_under_it_along(self):
        self.tree()
        r = self.run_("assetSave", id=self.head.pk, name="Pleater head", kind="assembly", parent=self.oven.pk)   # edit its parent
        self.assertIn("moved to Salvatore", r["msg"])
        self.assertEqual({a.machine for a in Asset.objects.filter(pk__in=[self.head.pk, self.knife.pk])}, {"Salvatore"})
        self.assertEqual(Asset.objects.get(pk=self.p7.pk).machine, "Barbara")

    def test_duplicate_tag_and_bad_fields_are_said_by_field(self):
        self.tree()
        e, _, _ = cmms.asset_problems({"name": "", "machine": "Nowhere", "tag": "eq-1", "installed": "soon", "cal_every": "0"})
        self.assertEqual(set(e), {"name", "machine", "tag", "installed", "cal_every"})
        self.assertIn("already on P7 Pleater", e["tag"])
        self.run_("assetSave", id=self.p7.pk, name="P7", kind="machine", machine="Barbara", tag="EQ-1")   # its own tag is fine

    def test_records_already_wrong_are_shown_not_dropped_or_moved(self):
        self.tree()
        Asset.objects.filter(pk=self.knife.pk).update(parent=self.oven)            # across machines, from before the rule
        a = Asset.objects.create(name="Loop A", machine="Barbara")
        b = Asset.objects.create(name="Loop B", machine="Barbara", parent=a)
        Asset.objects.filter(pk=a.pk).update(parent=b)                             # a circle
        rows = {r["a"].name: r for r in cmms.asset_tree()}
        self.assertEqual(len(rows), Asset.objects.count())                         # every asset is still listed, once
        self.assertIn("which is on Salvatore", rows["Knife holder"]["problem"])
        self.assertTrue(any("circle" in rows[n]["problem"] for n in ("Loop A", "Loop B")))
        x = assets.explorer(self.now, schedule(self.now))
        barbara = next(g for g in x["groups"] if g["machine"] == "Barbara")
        self.assertIn("Knife holder", [n["a"].name for n in barbara["nodes"] if n["problem"]])
        self.assertEqual(cmms.history(a), [])                                      # and a circle doesn't hang the history

    def test_search_and_filters_keep_matches_in_their_place(self):
        self.tree()
        x = assets.explorer(self.now, schedule(self.now), q="eq-3")
        self.assertEqual(x["shown"], 1)
        top = x["groups"][0]["nodes"][0]
        self.assertEqual((top["a"].name, top["match"]), ("P7 Pleater", False))     # the way down to it stays, as context
        self.assertEqual(top["kids"][0]["kids"][0]["a"].name, "Knife holder")
        self.assertEqual([g["machine"] for g in x["groups"]], ["Barbara"])
        for q in ("mv-22871", "mec-vil", "p7"):                                    # serial, make, model
            self.assertEqual(assets.explorer(self.now, schedule(self.now), q=q)["shown"], 1, q)
        self.run_("assetSave", id=self.knife.pk, name="Knife holder", parent=self.head.pk, tag="EQ-3", status="out")
        self.run_("assetSave", id=self.oven.pk, name="Curing oven", kind="machine", machine="Salvatore", status="retired")
        names = lambda f: [n["a"].name for g in assets.explorer(self.now, schedule(self.now), flt=f)["groups"] for n in _flat(g["nodes"]) if n["match"]]   # noqa: E731
        self.assertEqual(names("out"), ["Knife holder"])
        self.assertEqual(names("retired"), ["Curing oven"])
        self.assertEqual(sorted(names("in")), ["P7 Pleater", "Pleater head"])


def _flat(nodes):
    for n in nodes:
        yield n
        yield from _flat(n["kids"])


class Lifecycle(Base):
    def test_out_of_service_and_retired_keep_the_history(self):
        self.tree()
        t = Ticket.objects.create(t=self.now, machine="Barbara", line="Barbara", by="op", type="Blade / cutter", asset=self.knife)
        self.run_("assetEvent", asset=self.knife.pk, kind="replaced", text="New holder")
        self.run_("assetSave", id=self.knife.pk, name="Knife holder", parent=self.head.pk, tag="EQ-3", status="out")
        k = Asset.objects.get(pk=self.knife.pk)
        self.assertEqual((k.state, k.active, k.retired), ("out", False, None))
        self.run_("assetSave", id=k.pk, name="Knife holder", parent=self.head.pk, tag="EQ-3", status="retired")
        k.refresh_from_db()
        self.assertEqual((k.state, k.retired), ("retired", timezone.localdate()))
        self.assertEqual(Ticket.objects.get(pk=t.pk).asset, k)
        texts = list(AssetEvent.objects.filter(asset=k).values_list("text", flat=True))
        self.assertIn("New holder", texts)
        self.assertIn("Taken out of service", texts)
        self.assertTrue(any(x.startswith("Retired") for x in texts))
        self.run_("assetSave", id=k.pk, name="Knife holder", parent=self.head.pk, tag="EQ-3", status="in")
        k.refresh_from_db()
        self.assertEqual((k.state, k.retired), ("in", None))

    def test_delete_is_refused_while_it_has_children_or_history(self):
        self.tree()
        self.assertIn("1 asset under it", self.no("assetDelete", id=self.head.pk))
        Ticket.objects.create(t=self.now, machine="Barbara", line="Barbara", by="op", type="Jam", asset=self.knife)
        self.run_("assetEvent", asset=self.knife.pk, kind="note", text="Checked")
        cal = Asset.objects.create(name="Caliper", machine="Barbara", kind="instrument", cal_every=30)
        self.run_("calRecord", asset=cal.pk, result="pass")
        e = self.no("assetDelete", id=self.knife.pk)
        self.assertIn("1 maintenance request", e)
        self.assertIn("1 history entry", e)
        self.assertIn("Out of service or Retired", e)
        self.assertIn("1 calibration", self.no("assetDelete", id=cal.pk))
        self.assertEqual(Asset.objects.count(), 5)
        self.assertEqual((Ticket.objects.count() > 0, AssetEvent.objects.filter(asset=self.knife).count(), Calibration.objects.count()), (True, 1, 1))

    def test_the_database_refuses_too(self):
        """Nothing under an asset, and none of its events or calibrations, goes with it if it's deleted another way."""
        self.tree()
        with self.assertRaises(ProtectedError):
            self.p7.delete()
        self.run_("assetEvent", asset=self.knife.pk, kind="note", text="Checked")
        with self.assertRaises(ProtectedError):
            Asset.objects.get(pk=self.knife.pk).delete()

    def test_one_added_by_mistake_can_be_deleted(self):
        a = self.add("Typo", machine="Barbara", installed="2026-01-05")   # only its own "added" event
        self.run_("assetDelete", id=a.pk)
        self.assertFalse(Asset.objects.filter(pk=a.pk).exists())


class CalibrationHold(Base):
    def setUp(self):
        super().setUp()
        self.g = Asset.objects.create(name="Caliper #3", machine="Barbara", kind="instrument", cal_every=180)
        self.today = timezone.localdate()

    def state(self):
        self.g.refresh_from_db()
        return self.g.state, self.g.active, self.g.cal_hold, cmms.cal_state(self.g, self.today)

    def test_fail_holds_and_pass_lifts_it(self):
        self.run_("calRecord", asset=self.g.pk, result="fail", as_found="+0.12 mm")
        self.assertEqual(self.state(), ("hold", True, True, "fail"))
        self.run_("calRecord", asset=self.g.pk, result="pass")
        self.assertEqual(self.state(), ("in", True, False, "ok"))

    def test_pass_does_not_put_back_one_taken_out_of_service_for_another_reason(self):
        self.run_("assetSave", id=self.g.pk, name="Caliper #3", kind="instrument", machine="Barbara", cal_every="180", status="out")
        self.run_("calRecord", asset=self.g.pk, result="fail")
        self.assertEqual(self.state(), ("out", False, True, "fail"))     # the failure still shows, whatever its status
        r = self.run_("calRecord", asset=self.g.pk, result="adjusted")
        self.assertEqual(self.state(), ("out", False, False, "ok"))      # hold lifted; still out of service
        self.assertIn("stays out of service", r["msg"])

    def test_retired_instrument_stays_retired(self):
        self.run_("assetSave", id=self.g.pk, name="Caliper #3", kind="instrument", machine="Barbara", cal_every="180", status="retired")
        r = self.run_("calRecord", asset=self.g.pk, result="pass")
        self.assertEqual(self.state()[:3], ("retired", False, False))
        self.assertIn("stays retired", r["msg"])
        self.assertEqual(Calibration.objects.filter(asset=self.g).count(), 1)

    def test_an_older_record_entered_late_changes_nothing(self):
        self.run_("calRecord", asset=self.g.pk, result="pass")
        self.run_("calRecord", asset=self.g.pk, result="fail", day=str(self.today - timedelta(days=30)))
        self.assertEqual(self.state(), ("in", True, False, "ok"))

    def test_states(self):
        self.assertEqual(cmms.cal_state(self.g, self.today), "never")
        self.g.cal_last, self.g.cal_status = self.today - timedelta(days=170), "pass"
        self.assertEqual(cmms.cal_state(self.g, self.today), "soon")
        self.g.cal_last = self.today - timedelta(days=200)
        self.assertEqual(cmms.cal_state(self.g, self.today), "due")
        self.assertIsNone(cmms.cal_state(Asset(name="Motor", machine="Barbara"), self.today))


class Meters(Base):
    def test_manual_readings_history_and_reset(self):
        m = Meter.objects.create(machine="Barbara", name="Knife cycles")
        self.assertEqual(assets.meter_state(m, self.now)[1], "No reading yet")
        self.assertFalse(assets.meter_row(m, self.now)["has"])              # nothing read: not shown as 0
        for v in ("100", "250"):
            self.run_("meterRead", id=m.pk, value=v)
        self.run_("meterRead", id=m.pk, value="10", reset="1")
        m.refresh_from_db()
        d = assets.meter_detail(m, self.now, schedule(self.now))
        self.assertEqual([(x["r"].value, x["r"].reset, x["delta"]) for x in d["rows"]], [(10, True, None), (250, False, 150), (100, False, None)])
        self.assertEqual(len(d["resets"]), 1)
        self.assertEqual((d["badge"], d["chart"]["n"]), ("ok", 3))
        Meter.objects.filter(pk=m.pk).update(read_at=self.now - timedelta(days=45))
        self.assertEqual(assets.meter_state(Meter.objects.get(pk=m.pk), self.now)[1], "Stale")

    def test_automatic_meter_never_takes_a_bad_or_missing_value_as_zero(self):
        m = Meter.objects.create(machine="Barbara", name="Glue hours", source="field", field="glueHrs")
        barbara = Machine.objects.get(name="Barbara")
        self.assertEqual(assets.meter_state(m, self.now)[1], "No reading yet")
        cmms.meters_from_sample(barbara, {"glueHrs": 12.5}, self.now)
        m.refresh_from_db()
        self.assertEqual((m.value, m.fault, m.checked_at, assets.meter_state(m, self.now)[0]), (12.5, "", self.now, "ok"))
        cmms.meters_from_sample(barbara, {"glueHrs": "n/a"}, self.now + timedelta(minutes=1))
        m.refresh_from_db()
        self.assertEqual((m.value, m.fault, assets.meter_state(m, self.now)[1]), (12.5, "invalid", "Invalid reading"))
        cmms.meters_from_sample(barbara, {"other": 1}, self.now + timedelta(minutes=2))
        m.refresh_from_db()
        self.assertEqual((m.value, m.fault, assets.meter_state(m, self.now)[1]), (12.5, "missing", "Field missing"))
        cmms.meters_from_sample(barbara, {"glueHrs": 12.5}, self.now + timedelta(minutes=3))   # back, same number: seen again
        m.refresh_from_db()
        self.assertEqual((m.fault, m.checked_at, m.read_at), ("", self.now + timedelta(minutes=3), self.now))
        self.assertEqual(assets.meter_state(m, self.now + timedelta(hours=2))[1], "No data from the machine")
        self.assertEqual(MeterReading.objects.filter(meter=m).count(), 1)

    def test_pm_on_a_meter_still_comes_due_and_shows_on_the_meter(self):
        m = Meter.objects.create(machine="Barbara", name="Knife cycles", value=1000)
        task = PMTask.objects.get(pk=self.run_("pmSave", machine="Barbara", title="Sharpen knife", every="5000", unit="meter", meter=m.pk)["data"]["id"])
        self.run_("meterRead", id=m.pk, value="4000")
        self.assertNotIn(task.pk, [t.pm_id for t in pm.check(self.now)])
        self.run_("meterRead", id=m.pk, value="6500")
        self.assertIn(task.pk, [t.pm_id for t in pm.check(self.now)])
        d = assets.meter_detail(Meter.objects.get(pk=m.pk), self.now, schedule(self.now))
        self.assertEqual([(r["task"].title, r["state"]) for r in d["pms"]], [("Sharpen knife", "open")])


class Pages(Base):
    def setUp(self):
        super().setUp()
        self.tree()
        self.c = Client()
        self.c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")

    def test_explorer_counts_and_detail_tabs(self):
        it = InventoryItem.objects.create(name="Blade", qty=5, unit_cost=40.0)
        t = Ticket.objects.create(t=self.now, machine="Barbara", line="Barbara", by="op", type="Blade / cutter", asset=self.knife, assigned="K. Patel")
        self.run_("itemUse", ticket=t.pk, item=it.pk, qty="2")
        self.run_("assetEvent", asset=self.knife.pk, kind="rebuilt", text="New bushings")
        self.run_("pmSave", machine="Barbara", title="Grease holder", every="30", unit="days", asset=self.knife.pk)
        g = Asset.objects.create(name="Caliper", machine="Barbara", kind="instrument", cal_every=30, tag="CAL-1")
        self.run_("calRecord", asset=g.pk, result="fail", cert="L-881", as_found="+0.2")
        r = self.c.get("/maintenance/assets/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual({k: r.context["X"]["counts"][k] for k in ("total", "in", "out", "open", "cal")}, {"total": 5, "in": 4, "out": 1, "open": 1, "cal": 1})
        self.assertContains(r, "Pick an asset on the left")
        base = f"/maintenance/assets/?a={self.knife.pk}"
        self.assertContains(self.c.get(base), "EQ-3")                                        # overview
        self.assertContains(self.c.get(base + "&dt=work"), "K. Patel")
        self.assertContains(self.c.get(base + "&dt=work"), "$80.00")
        self.assertContains(self.c.get(base + "&dt=pm"), "Grease holder")
        self.assertContains(self.c.get(base + "&dt=parts"), "Blade")
        self.assertContains(self.c.get(base + "&dt=events"), "New bushings")
        d = self.c.get(f"/maintenance/assets/?a={self.p7.pk}").context["D"]                  # a parent counts what's under it
        self.assertEqual((d["nOpen"], d["kids"], len(d["parts"])), (1, 2, 1))
        cal = self.c.get(f"/maintenance/assets/?a={g.pk}&dt=cal")
        for text in ("Failed · on calibration hold", "L-881", "+0.2", "must not be used"):
            self.assertContains(cal, text)

    def test_picking_an_asset_or_searching_sends_only_that_panel(self):
        r = self.c.get(f"/maintenance/assets/?a={self.knife.pk}", headers={"HX-Target": "mt-detail"})
        self.assertContains(r, f'data-asset="{self.knife.pk}"')
        self.assertNotContains(r, "<html")
        r = self.c.get("/maintenance/assets/?q=oven", headers={"HX-Target": "mt-explorer"})
        self.assertContains(r, "Curing oven")
        self.assertNotContains(r, "Knife holder")
        self.assertContains(self.c.get("/maintenance/assets/?q=zzz"), "No asset matches")

    def test_form_keeps_what_was_typed_and_asks_before_retiring(self):
        r = self.c.post("/maintenance/asset-form", {"id": self.knife.pk, "name": "", "parent": self.oven.pk, "machine": "Barbara", "serial": "KH-1"})
        self.assertContains(r, "Name the asset.")
        self.assertContains(r, "has to be on Salvatore")
        self.assertContains(r, 'value="KH-1"')
        self.assertEqual(Asset.objects.get(pk=self.knife.pk).serial, "")
        p = {"id": self.knife.pk, "name": "Knife holder", "parent": self.head.pk, "tag": "EQ-3", "status": "retired"}
        self.assertContains(self.c.post("/maintenance/asset-form", p), "Tick the box below to confirm")
        self.assertEqual(Asset.objects.get(pk=self.knife.pk).state, "in")
        r = self.c.post("/maintenance/asset-form", {**p, "confirm": "1"})
        self.assertEqual(r.status_code, 204)
        self.assertIn(f"a={self.knife.pk}", r["HX-Redirect"])
        self.assertEqual(Asset.objects.get(pk=self.knife.pk).state, "retired")
        new = self.c.get(f"/maintenance/asset-form?parent={self.head.pk}")                    # Add under it: no machine to pick
        self.assertEqual((new.context["v"]["parent"], new.context["v"]["machine"]), (self.head.pk, ""))
        opts = [pk for xs in self.c.get(f"/maintenance/asset-form?id={self.p7.pk}").context["parents"].values() for pk, _ in xs]
        self.assertEqual(opts, [self.oven.pk])                                               # not itself or what's under it

    def test_blocked_delete_says_why_and_keeps_everything(self):
        r = self.c.post("/maintenance/do/assetDelete", {"id": self.head.pk, "back": f"/maintenance/?tab=assets&a={self.head.pk}"}, follow=True)
        self.assertContains(r, "can&#x27;t be deleted")
        self.assertTrue(Asset.objects.filter(pk=self.knife.pk).exists())

    def test_permissions(self):
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "1111"}), content_type="application/json")   # an operator
        self.assertNotEqual(c.post("/maintenance/asset-form", {"name": "X", "machine": "Barbara"}).status_code, 204)
        self.assertFalse(Asset.objects.filter(name="X").exists())
        op = engine.Ctx(user=Person.objects.get(pin="1111"))
        for name in ("assetSave", "assetDelete", "calRecord"):
            self.assertFalse(engine.execute(name, {"id": self.oven.pk, "asset": self.oven.pk, "name": "X", "machine": "Barbara", "result": "pass"}, op)["ok"], name)

    def test_meters_page(self):
        m = Meter.objects.create(machine="Barbara", name="Knife cycles", asset=self.knife)
        Meter.objects.create(machine="Salvatore", name="Door cycles")
        r = self.c.get("/maintenance/meters/")
        self.assertContains(r, "no reading")
        self.assertContains(r, "Door cycles")
        self.assertNotContains(self.c.get("/maintenance/meters/?q=knife"), "Door cycles")
        self.run_("meterRead", id=m.pk, value="120")
        r = self.c.get(f"/maintenance/meters/?m={m.pk}")
        self.assertContains(r, "Reading history")
        self.assertContains(r, "120 cycles")
