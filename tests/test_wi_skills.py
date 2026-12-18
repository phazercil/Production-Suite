"""Skills and certifications (instructions/skills.py): who holds what on a day, the kiosk's warning, and the rule that
only certified people sign steps off."""
import json
from datetime import date, timedelta

from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from hmi import engine
from instructions import skills
from instructions.models import Instruction, PersonSkill, Skill
from plant.demo import seed_demo
from plant.models import Machine, Person

from .test_suite import no_planned_time


class Skills(TestCase):
    def setUp(self):
        no_planned_time(self)
        cache.clear()
        seed_demo(reset=True)
        self.admin = Person.objects.get(pin="9999")
        self.lead = Person.objects.filter(role="lead").first()
        self.op = Person.objects.get(pin="1111")
        self.bar = Machine.objects.get(name="Barbara")

    def ex(self, command, user=None, **p):
        return engine.execute(command, p, engine.Ctx(user=user or self.lead))

    def skill(self, name="Knife change", days=""):
        self.assertTrue(self.ex("skillSave", name=name, valid_days=days)["ok"])
        return Skill.objects.get(name=name)

    def test_holding_a_skill(self):
        s = self.skill(days="30")
        self.assertFalse(self.ex("skillSave", name="knife CHANGE")["ok"])   # one of each name
        self.assertFalse(self.ex("skillGrant", self.op, skill=s.pk, person=self.op.pk)["ok"])   # operators can't certify
        r = self.ex("skillGrant", skill=s.pk, person=self.op.pk, since="2026-01-01")
        self.assertTrue(r["ok"], r)
        c = PersonSkill.objects.get()
        self.assertEqual(c.expires, date(2026, 1, 31))   # the skill's 30 days
        self.assertTrue(skills.held(self.op, s, date(2026, 1, 15)))
        self.assertFalse(skills.held(self.op, s, date(2026, 2, 1)))
        self.assertFalse(skills.held(self.op, s, date(2025, 12, 31)))
        self.assertEqual(skills.missing(self.op, [s], timezone.now())[0]["why"], "ran out 1/31/2026")
        self.ex("skillGrant", skill=s.pk, person=self.op.pk, expires="")   # again from today, 30 days
        self.assertEqual(skills.missing(self.op, [s], timezone.now()), [])
        latest = PersonSkill.objects.order_by("-since").first()
        self.assertTrue(self.ex("skillRevoke", id=latest.pk)["ok"])
        latest.refresh_from_db()
        self.assertIsNotNone(latest.revoked)   # kept, with when and who
        self.assertEqual(skills.missing(self.op, [s], timezone.now()), [{"skill": "Knife change", "why": "ran out 1/31/2026"}])   # back to the one before
        self.assertTrue(skills.held(self.op, s, timezone.localdate() - timedelta(days=1)) is None)

    def test_kiosk_warns_and_the_rule_blocks(self):
        s = self.skill()
        r = self.ex("wiCreate", title="Glue check", kind="operation", parts="", machines=[str(self.bar.pk)])
        x = Instruction.objects.get(pk=r["data"]["id"])
        self.assertTrue(self.ex("wiMeta", id=x.pk, title=x.title, kind=x.kind, every="30", skills=[str(s.pk), "999"])["ok"])
        x.refresh_from_db()
        self.assertEqual(x.extra["skills"], [s.pk])
        self.assertTrue(self.ex("wiSave", id=x.pk, change_note="First", steps=[{"id": "t", "text": "Check the glue", "cap": {"kind": "number", "label": "Glue temperature"}}])["ok"])
        self.assertTrue(self.ex("wiApprove", self.admin, id=x.pk)["ok"])
        self.assertIn("isn't certified for Knife change (not certified)", skills.warning(x, self.op, timezone.now()))
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "1111"}), content_type="application/json")
        cmd = lambda n, p: c.post("/api/hmi/cmd", json.dumps({"name": n, "p": p, "line": "Barbara"}), content_type="application/json").json()   # noqa: E731
        self.assertTrue(cmd("wiCapture", {"id": x.pk, "step": "t", "value": "180"})["ok"])   # rule off: only a warning
        self.assertTrue(self.ex("ruleSet", self.admin, k="skillsBlock", v=1)["ok"])
        r = cmd("wiCapture", {"id": x.pk, "step": "t", "value": "181"})
        self.assertIn("isn't certified for Knife change", r["error"])
        self.assertIn("isn't certified", cmd("wiDone", {"id": x.pk})["error"])
        self.ex("skillGrant", skill=s.pk, person=self.op.pk)
        self.assertTrue(cmd("wiCapture", {"id": x.pk, "step": "t", "value": "182"})["ok"])

    def test_page(self):
        s = self.skill()
        self.ex("skillGrant", skill=s.pk, person=self.op.pk, expires=(timezone.localdate() + timedelta(days=5)).isoformat())
        c = Client()
        c.get("/quality/")
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        page = c.get("/instructions/skills/").content.decode()
        self.assertIn("Knife change", page)
        self.assertIn(self.op.name, page)
        self.assertIn('pill warn', page)   # runs out within 30 days
