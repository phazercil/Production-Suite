"""The high-priority bugs from the December 14, 2026 code check: each one stays fixed."""
import hashlib
import io
import json
import zipfile
from datetime import timedelta

from django.test import Client, TestCase
from django.utils import timezone

from hmi import engine
from hmi.models import MoRun, PMTask, ShiftRun
from maintenance import cmms
from maintenance.models import Meter
from packkiosk.models import PalletTag
from plant.demo import seed_demo
from plant.models import MO, Machine, Person, PlantSettings
from supervisor import s2k
from supervisor.models import HistoryEdit


class StateHidesEmployeeCodes(TestCase):
    """Paycom's employee code is the PIN by default, so the state that needs no login never carries it."""
    def setUp(self):
        seed_demo(reset=True)
        Person.objects.filter(pin="1111").update(source="paycom", eecode="E1234", dept="Pleating", position="Operator")

    def users(self, c):
        return {u["name"]: u for u in c.get("/api/hmi/state?force=1").json()["snap"]["users"]}

    def test_anonymous_state_has_no_codes(self):
        for u in self.users(Client()).values():
            self.assertNotIn("eecode", u)
            self.assertNotIn("pin", u)

    def test_team_managers_still_see_them(self):
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        op = Person.objects.get(pin="1111")
        self.assertEqual(self.users(c)[op.name]["eecode"], "E1234")


class RestoreDefaultsKeepsTheRest(TestCase):
    def test_only_lists_and_rules_go_back(self):
        seed_demo(reset=True)
        st = PlantSettings.load()
        st.config = {**st.config, "perms": {"roles": {"lead": ["x"]}}, "qcItems": [{"name": "Height"}], "inkjet": {"Barbara": {"on": True}}}
        st.save()
        r = engine.execute("configReset", {}, engine.Ctx(user=Person.objects.get(pin="9999")))
        self.assertTrue(r["ok"], r)
        cfg = PlantSettings.load().config
        self.assertEqual(cfg["perms"], {"roles": {"lead": ["x"]}})
        self.assertEqual(cfg["qcItems"], [{"name": "Height"}])
        self.assertEqual(cfg["inkjet"], {"Barbara": {"on": True}})


class UpdaterRereadIsChecked(TestCase):
    def test_a_file_changed_after_the_check_is_refused(self):
        from tools.updater import Run as Updater
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("app/tools/updater.py", b"swapped")
        m = {"files": {"app/tools/updater.py": hashlib.sha256(b"original").hexdigest()}}
        with zipfile.ZipFile(buf) as z, self.assertRaises(OSError):
            Updater.checked_read(z, "app/tools/updater.py", m)
        m["files"]["app/tools/updater.py"] = hashlib.sha256(b"swapped").hexdigest()
        with zipfile.ZipFile(buf) as z:
            self.assertEqual(Updater.checked_read(z, "app/tools/updater.py", m), b"swapped")


class S2KMarksOnlyWhatWasShown(TestCase):
    def test_a_pallet_tagged_after_the_download_stays_to_post(self):
        seed_demo(reset=True)
        MoRun.objects.all().delete()
        PalletTag.objects.all().delete()
        now = timezone.now()
        mo = MO.objects.filter(status="OPEN").first()
        PalletTag.objects.create(part=mo.part, mo=mo.number, line="Barbara", pallet_no=1, qty=100, t=now - timedelta(minutes=30), packed_by="x")
        win = (now - timedelta(days=1), now + timedelta(minutes=5))
        seen = set(s2k.shown(s2k.rows(*win)))
        self.assertTrue(seen)
        PalletTag.objects.create(part=mo.part, mo=mo.number, line="Barbara", pallet_no=2, qty=100, t=now - timedelta(minutes=1), packed_by="x")
        n, left = s2k.mark(s2k.rows(*win), "me", now, sent=seen)
        self.assertEqual((n, left), (len(seen), 1))
        self.assertEqual(len(s2k.shown(s2k.rows(*win))), 1)   # pallet 2 is still to post
        self.assertEqual(s2k.mark(s2k.rows(*win), "me", now, sent=set()), (0, 1))   # nothing shown: nothing marked


class SupervisorRunEdits(TestCase):
    def setUp(self):
        seed_demo(reset=True)
        self.lead = engine.Ctx(user=Person.objects.get(name="S. Lead"))
        self.mo = MO.objects.filter(status="OPEN").first()
        self.produced = self.mo.produced

    def run_on(self, line, qty=500):
        sh = ShiftRun.objects.filter(active=False).order_by("-start").first()
        return MoRun.objects.create(shift=sh, line=line, mo=self.mo.number, item=self.mo.part, qty=qty,
                                    start_time=sh.start, end_time=sh.start + timedelta(hours=1))

    def produced_now(self):
        return MO.objects.get(pk=self.mo.pk).produced

    def test_a_later_stage_run_doesnt_move_the_pleated_count(self):
        self.assertNotEqual(Machine.objects.get(name="William").stage, "s1")
        mr = self.run_on("William")
        r = engine.execute("histDelete", {"kind": "morun", "id": mr.pk}, self.lead)
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.produced_now(), self.produced)

    def test_a_paper_log_run_moves_nothing(self):
        mr = self.run_on("Barbara")
        HistoryEdit.objects.create(t=timezone.now(), by="x", kind="morun", obj_id=mr.pk, line="Barbara", field="Added from paper log", new="")
        self.assertTrue(engine.execute("histDelete", {"kind": "morun", "id": mr.pk}, self.lead)["ok"])
        self.assertEqual(self.produced_now(), self.produced)

    def test_a_stage_1_run_still_does(self):
        MO.objects.filter(pk=self.mo.pk).update(produced=1000)
        mr = self.run_on("Barbara", qty=400)
        self.assertTrue(engine.execute("histDelete", {"kind": "morun", "id": mr.pk}, self.lead)["ok"])
        self.assertEqual(self.produced_now(), 600)


class MeterPMsAfterAReset(TestCase):
    def test_a_counter_reset_from_machine_data_keeps_the_pm_coming_due(self):
        seed_demo(reset=True)
        ctx = engine.Ctx(user=Person.objects.get(pin="9999"))
        mt = Meter.objects.create(machine="Barbara", name="Knife cycles", unit="cycles", source="field", field="cyc", value=100000)
        r = engine.execute("pmSave", {"machine": "Barbara", "title": "Sharpen knife", "every": "5000", "unit": "meter", "meter": mt.pk}, ctx)
        self.assertTrue(r["ok"], r)
        task = PMTask.objects.get(pk=r["data"]["id"])
        barbara = Machine.objects.get(name="Barbara")
        now = timezone.now()
        cmms.meters_from_sample(barbara, {"cyc": 102000}, now)            # 2,000 used
        cmms.meters_from_sample(barbara, {"cyc": 0}, now + timedelta(minutes=1))   # the PLC's counter reset
        task.refresh_from_db()
        self.assertEqual(task.meter_at, -2000)   # still 3,000 to go: due at 3,000 on the new count
