"""Bugs 9 to 16 from the December 14, 2026 code check: each one stays fixed."""
import re
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from django.core.cache import cache
from django.test import Client, TestCase

from hmi import engine
from hmi.models import QCCheck, ShiftRun
from plant import perms
from plant.demo import seed_demo
from plant.models import MO, Person, PlantSettings
from plant.util import strf

from .test_suite import no_planned_time

ALL = [True] * 10
ROOT = Path(__file__).resolve().parent.parent


class DateCodesWorkEverywhere(TestCase):
    """9. %-d and the like are glibc-only: Windows' Python refuses them, so the suite formats them itself."""

    def test_strf(self):
        d = datetime(2026, 3, 5, 7, 4)
        self.assertEqual(strf(d, "%a %b %-d %-I:%M %p %-m/%-d %-H"), "Thu Mar 5 7:04 AM 3/5 7")

    def test_no_dash_codes_left_in_the_code(self):
        bad = []
        for f in ROOT.rglob("*.py"):
            rel = f.relative_to(ROOT).as_posix()
            if rel.startswith((".venv/", "tests/", "plant/util.py")) or "/site-packages/" in rel:
                continue
            for n, line in enumerate(f.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                code = line.split("#", 1)[0]
                # strftime itself, or an f-string's format spec, given a %- code (strf() takes them)
                if re.search(r"strftime\([^)]*%-[dmIHMSjy]", code) or re.search(r"\{[^{}]*:[^{}]*%-[dmIHMSjy]", code):
                    bad.append(f"{rel}:{n}")
        self.assertEqual(bad, [])


class ExtraBreakLateInTheEvening(TestCase):
    """10. At 23:45 the suggested break is tomorrow at 00:30, and a one-day break already over is refused."""

    def setUp(self):
        no_planned_time(self)
        cache.clear()
        seed_demo(reset=True)

    def test_default_day_follows_the_time(self):
        from django.utils import timezone

        from plant.util import local
        late = local(timezone.now()).replace(hour=23, minute=45, second=0, microsecond=0)
        c = Client(HTTP_HX_REQUEST="true")
        c.post("/kiosk/do/login", {"pin": "4444"})
        with mock.patch("hmi.kscreen.now", return_value=late):
            html = c.get("/kiosk/m/extraBreak").content.decode()
        self.assertIn('value="00:30"', html)
        self.assertIn(f'value="{(late + timedelta(days=1)).date().isoformat()}"', html)
        self.assertIn(f'min="{late.date().isoformat()}"', html)   # today can still be picked

    def test_a_one_day_break_already_over_is_refused(self):
        from plant.util import local
        t = local(engine.now())
        if t.hour == 0 and t.minute < 2:
            self.skipTest("too close to midnight to have a past time today")
        past = (t - timedelta(minutes=1)).strftime("%H:%M")
        r = engine.execute("extraBreakAdd", {"label": "x", "start": past, "minutes": 15, "day": t.date().isoformat()},
                           engine.Ctx(user=Person.objects.get(pin="4444")))
        self.assertFalse(r["ok"])
        self.assertIn("already passed", r["error"])


class CommandPermissions(TestCase):
    """11. Every command's role is "user", "none" or a permission key, and Pull MOs now needs Change the schedule."""

    def test_roles_are_known(self):
        for name, role in engine.ROLE.items():
            self.assertTrue(role in ("user", "none") or role in perms.PERMS, f"{name}: {role}")
        self.assertEqual(engine.ROLE["s2kPull"], "schedule.edit")

    def test_operator_cannot_pull(self):
        seed_demo(reset=True)
        r = engine.execute("s2kPull", {}, engine.Ctx(user=Person.objects.get(pin="1111")))
        self.assertFalse(r["ok"])
        self.assertEqual(r.get("perm"), "schedule.edit")


class ChangeoverBase(TestCase):
    def setUp(self):
        no_planned_time(self)
        p = mock.patch.object(engine, "roll_over", side_effect=lambda sh, t: sh)
        p.start()
        self.addCleanup(p.stop)
        cache.clear()
        seed_demo(reset=True)
        self.sh = ShiftRun.objects.filter(line="Barbara", active=True).select_related("mo").first()
        self.lead = engine.Ctx(user=Person.objects.get(pin="4444"), line="Barbara")
        self.op = engine.Ctx(user=Person.objects.get(pin="1111"), line="Barbara")
        self.assertTrue(engine.execute("coOpen", {}, self.op)["ok"])
        r = engine.execute("coEnd", {"rolls": 1, "qty": self.sh.mo_count, "checks": ALL}, self.op)
        self.assertTrue(r["ok"], r)
        self.next = MO.objects.filter(status="OPEN", line__name="Barbara").exclude(pk=self.sh.mo_id).first()

    def sh_now(self):
        return ShiftRun.objects.get(pk=self.sh.pk)

    def set_co(self, **kw):
        sh = self.sh_now()
        sh.co = {**sh.co, **kw}
        sh.save(update_fields=["co"])


class ForceEndKeepsTheCount(ChangeoverBase):
    """12. Filters counted before the MO was picked go to it when a supervisor force-ends the changeover."""

    def test_pending_goes_to_the_new_mo(self):
        self.assertTrue(engine.execute("coPick", {"mo": self.next.number}, self.op)["ok"])
        before = MO.objects.get(pk=self.next.pk).produced
        self.set_co(pending=40)
        r = engine.execute("coForceEnd", {"why": "operator went home", "run": True}, self.lead)
        self.assertTrue(r["ok"], r)
        sh = self.sh_now()
        self.assertEqual((sh.mo_id, sh.mo_count), (self.next.pk, 40))
        self.assertEqual(MO.objects.get(pk=self.next.pk).produced, before + 40)


class BackClearsTheCount(ChangeoverBase):
    """13. Back from a picked MO doesn't carry its count to the next MO picked."""

    def test_back_drops_made(self):
        self.assertTrue(engine.execute("coPick", {"mo": self.next.number}, self.op)["ok"])
        self.set_co(made=20)
        self.assertTrue(engine.execute("coBack", {}, self.op)["ok"])
        self.assertNotIn("made", self.sh_now().co)


class EndShiftPassesOverARanChangeover(ChangeoverBase):
    """14. End shift once the machine has run on the changeover (only Finish left) passes it over."""

    def test_ran_changeover_is_passed_over(self):
        self.assertTrue(engine.execute("coPick", {"mo": self.next.number}, self.op)["ok"])
        self.set_co(ranAt=engine.ms(engine.now()))
        ShiftRun.objects.filter(pk=self.sh.pk).update(state="running")
        r = engine.execute("endShift", {"issues": ""}, self.op)
        self.assertTrue(r["ok"], r)
        self.assertIn("passed over", r["msg"])


class QCDuringChangeover(ChangeoverBase):
    """16. A QC check done while setting up is saved on the MO being set up."""

    def test_check_is_on_the_new_mo(self):
        self.assertTrue(engine.execute("coPick", {"mo": self.next.number}, self.op)["ok"])
        sp = engine.spec_for(self.next.part)
        good = {"len": sp["len"], "wid": sp["wid"], "ph": sp["ph"], "sbl": sp["sb"], "sbr": sp["sb"], "glue": "Pass", "cut": "Pass",
                "scrap": "0", "lateReason": "x"}
        r = engine.execute("qcSave", good, self.op)
        self.assertTrue(r["ok"], r)
        self.assertEqual(QCCheck.objects.latest("id").mo, self.next.number)


class RenameMovesSettings(TestCase):
    """15. Renaming a machine moves its own checklists, inkjet set-up and target."""

    def test_settings_follow_the_name(self):
        seed_demo(reset=True)
        st = PlantSettings.load()
        st.config = {**st.config, "machineLists": {"coSteps": {"Barbara": ["Own step"]}}, "inkjet": {"Barbara": {"on": True}},
                     "targets": {"Barbara": {"mode": "fixed", "fpm": 9}}}
        st.save()
        engine.rename_machine_records("Barbara", "Barbara P7")
        c = PlantSettings.load().config
        self.assertEqual(c["machineLists"]["coSteps"], {"Barbara P7": ["Own step"]})
        self.assertEqual(c["inkjet"], {"Barbara P7": {"on": True}})
        self.assertEqual(c["targets"], {"Barbara P7": {"mode": "fixed", "fpm": 9}})
