"""Yes / no questions in work instructions: each answer carries on, goes to a later step, carries on in another
instruction or skips the rest; the kiosk shows the steps for the answers given, and only those count."""
import json

from django.core.cache import cache
from django.test import Client, TestCase

from hmi import engine
from hmi.models import ShiftRun
from instructions import formula
from instructions.models import Instruction
from plant.demo import seed_demo
from plant.models import Machine, Person

from .test_suite import no_planned_time

STEPS = [{"id": "s1", "text": "Lock out"},
         {"id": "q1", "ask": True, "text": "Is the helix worn?", "yes": "step:s4", "no": ""},
         {"id": "s3", "text": "Clean the helix"},
         {"id": "s4", "text": "Fit the helix"}]


class Filling(TestCase):
    def test_every_answer_kept_with_what_it_needs(self):
        out, _ = formula.fill_steps(STEPS, [], "X1")
        self.assertEqual([(s["text"], s.get("gate")) for s in out],
                         [("Lock out", None), ("Is the helix worn?", None), ("Fit the helix", [[1, "yes"]]),
                          ("Clean the helix", [[1, "no"]]), ("Fit the helix", [[1, "no"]])])
        self.assertEqual((out[1]["yesSays"], out[1]["noSays"]), ("go to step 4", "carry on"))
        self.assertEqual(out[2]["when"], "Yes to “Is the helix worn?”")
        self.assertEqual(formula.answered(out, {}), [0, 1])                 # nothing after an unanswered question
        self.assertEqual(formula.answered(out, {"1": "yes"}), [0, 1, 2])
        self.assertEqual(formula.answered(out, {"1": "no"}), [0, 1, 3, 4])

    def test_skip_the_rest(self):
        out, _ = formula.fill_steps([*STEPS[:1], {**STEPS[1], "yes": "end"}, *STEPS[2:]], [], "X1")
        self.assertEqual([out[i]["text"] for i in formula.answered(out, {"1": "yes"})], ["Lock out", "Is the helix worn?"])


class Kiosk(TestCase):
    def setUp(self):
        no_planned_time(self)
        cache.clear()
        seed_demo(reset=True)
        self.admin = Person.objects.get(pin="9999")
        self.lead = Person.objects.filter(role="lead").first()
        self.bar = Machine.objects.get(name="Barbara")
        self.c = Client()
        self.c.post("/api/hmi/login", json.dumps({"pin": "1111"}), content_type="application/json")
        self.cmd = lambda n, p: self.c.post("/api/hmi/cmd", json.dumps({"name": n, "p": p, "line": "Barbara"}), content_type="application/json").json()   # noqa: E731
        assert self.cmd("coOpen", {})["ok"]
        assert self.cmd("coEnd", {"rolls": 1, "checks": [True] * 10, "qty": 100, "scrap": 0})["ok"]

    def ex(self, name, user, **p):
        return engine.execute(name, p, engine.Ctx(user=user))

    def test_saving_and_the_changeover(self):
        r = self.ex("wiCreate", self.lead, title="Helix", kind="changeover", machines=[str(self.bar.pk)])
        x = Instruction.objects.get(pk=r["data"]["id"])
        bad = [dict(s) for s in STEPS]
        bad[1]["yes"] = "step:s1"   # a step above the question
        self.assertIn("If Yes: pick a step after the question", self.ex("wiSave", self.lead, id=x.pk, steps=bad, params=[])["error"])
        assert self.ex("wiSave", self.lead, id=x.pk, change_note="x", steps=STEPS, params=[])["ok"]
        self.assertTrue(x.draft().steps[1]["ask"])
        assert self.ex("wiApprove", self.admin, id=x.pk)["ok"]
        self.assertTrue(self.cmd("coPick", {"mo": "306785"})["ok"])
        sh = ShiftRun.objects.get(machine=self.bar, active=True)
        n0 = sum(1 for s in sh.co["steps"] if s.get("note"))   # special note cards come first
        q = n0 + 1
        h = self.c.get("/kiosk/m/changeover").content.decode()
        self.assertIn("Is the helix worn?", h)
        self.assertNotIn("Clean the helix", h)   # waits for the answer
        self.assertIn("coAnswer", h)
        for i in range(n0 + 1):
            self.cmd("coStep", {"i": i, "checked": True})
        self.assertFalse(self.cmd("coFinish", {})["ok"])   # the question isn't answered
        self.assertFalse(self.cmd("coAnswer", {"i": 0, "a": "yes"})["ok"] if not sh.co["steps"][0].get("ask") else False)
        r = self.c.post("/kiosk/do/coAnswer", {"i": q, "a": "no"})
        self.assertContains(r, "Clean the helix")
        sh.refresh_from_db()
        self.assertEqual(engine.co_counts(sh.co, sh.line), (n0 + 4, n0 + 2))
        self.assertTrue(self.cmd("coAnswer", {"i": q, "a": "yes"})["ok"])   # changed: only Fit the helix after it
        sh.refresh_from_db()
        self.assertEqual(engine.co_counts(sh.co, sh.line), (n0 + 3, n0 + 2))
        self.assertFalse(self.cmd("coFinish", {})["ok"])
        self.cmd("coStep", {"i": q + 1, "checked": True})
        self.assertTrue(self.cmd("coFinish", {})["ok"])

    def test_editor_posts_a_question(self):
        from django.http import QueryDict

        from instructions.views import editor_fields
        q = QueryDict(mutable=True)
        for k, vs in {"s_text": ["Lock out", "Worn?"], "s_caution": ["", ""], "s_card": ["", ""], "s_watch": ["", ""], "s_same": ["", ""],
                      "s_id": ["s1", "q1"], "s_ncases": ["0", "0"], "s_ask": ["", "1"], "s_yes": ["", "end"], "s_no": ["", "wi:WI-001"]}.items():
            q.setlist(k, vs)
        steps, _ = editor_fields(q)
        self.assertNotIn("ask", steps[0])
        self.assertEqual((steps[1]["ask"], steps[1]["yes"], steps[1]["no"]), (True, "end", "wi:WI-001"))
