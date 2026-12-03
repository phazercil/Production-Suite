"""Only if it changes, with cases: what to say when some of the compared values change and others stay the same."""
import re
from django.test import TestCase

from instructions import formula


class _Now:
    def __init__(self, v):
        self.v = v

    def raw(self, name):
        return self.v.get(name)


class Cases(TestCase):
    def pick(self, step, now, old, monkey=None):
        orig = formula.same_value
        formula.same_value = lambda n, a, b: (a.raw(n) == b.raw(n)) if a.raw(n) is not None and b.raw(n) is not None else None
        try:
            return formula.changes_pick(step, _Now(now), _Now(old))
        finally:
            formula.same_value = orig

    step = {"watch": "Helix #, Screw #", "text": "Change both", "same": "",
            "cases": [{"same": "Screw #", "changed": "Helix #", "text": "Keep the screws, change the helix"},
                      {"same": "Helix #", "changed": "Screw #", "text": "Keep the helix, change the screws"}]}

    def test_cases(self):
        self.assertEqual(self.pick(self.step, {"Helix #": "24/32", "Screw #": "8.1"}, {"Helix #": "18/24", "Screw #": "8.1"}), "Keep the screws, change the helix")
        self.assertEqual(self.pick(self.step, {"Helix #": "24/32", "Screw #": "9.5"}, {"Helix #": "24/32", "Screw #": "8.1"}), "Keep the helix, change the screws")
        self.assertIsNone(self.pick(self.step, {"Helix #": "24/32", "Screw #": "9.5"}, {"Helix #": "18/24", "Screw #": "8.1"}))   # both change: its own text
        self.assertEqual(self.pick(self.step, {"Helix #": "1", "Screw #": "2"}, {"Helix #": "1", "Screw #": "2"}), "skip")         # nothing changes, no wording
        self.assertIsNone(self.pick(self.step, {"Helix #": "1"}, {"Helix #": "2", "Screw #": "2"}))   # not known: its own text

    def test_old_single_value_steps_still_work(self):
        step = {"watch": "Screw #", "text": "Swap", "same": "Leave them"}
        self.assertEqual(self.pick(step, {"Screw #": "8"}, {"Screw #": "8"}), "Leave them")
        self.assertIsNone(self.pick(step, {"Screw #": "9"}, {"Screw #": "8"}))

    def test_watch_names(self):
        self.assertEqual(formula.watch_names("[Helix #], {Screw #},  , Side A height (mm)"), ["Helix #", "Screw #", "Side A height (mm)"])

    def test_why(self):
        """The note under a step says which case fit, or that everything compared stayed the same."""
        def why(now, old):
            w = []
            orig = formula.same_value
            formula.same_value = lambda n, a, b: (a.raw(n) == b.raw(n)) if a.raw(n) is not None and b.raw(n) is not None else None
            try:
                formula.changes_pick({**self.step, "same": "Leave both"}, _Now(now), _Now(old), w)
            finally:
                formula.same_value = orig
            return w
        self.assertEqual(why({"Helix #": "24/32", "Screw #": "9.5"}, {"Helix #": "24/32", "Screw #": "8.1"}), ["case 2: Helix # stays the same and Screw # changes"])
        self.assertEqual(why({"Helix #": "1", "Screw #": "2"}, {"Helix #": "1", "Screw #": "2"}), ["Helix # and Screw # are all the same"])
        self.assertEqual(why({"Helix #": "1", "Screw #": "2"}, {"Helix #": "3", "Screw #": "4"}), [])   # its own text: no note
        self.assertEqual(formula._says(["Machine width"], "is the same", "are all the same"), "Machine width is the same")


class CasesGoTo(TestCase):
    """Cases can be added and removed in the editor, and each can go on to a later step or carry on in another work
    instruction. Mistyped names in steps are corrected to the one meant."""
    def setUp(self):
        from django.utils import timezone

        from instructions.models import Instruction, Revision
        now = timezone.now()
        self.x = Instruction.objects.create(doc_no="WI-100", title="Helix change", created=now, created_by="t")
        self.y = Instruction.objects.create(doc_no="WI-200", title="Screw change", created=now, created_by="t")
        Revision.objects.create(instruction=self.y, rev=1, status="approved", author="t", created=now, updated=now,
                                steps=[{"id": "a", "text": "Pull the screws", "caution": "", "media": []},
                                       {"id": "b", "text": "Fit new screws", "caution": "", "media": []}])
        self.params = [{"name": "Helix #", "target": ""}, {"name": "Screw #", "target": ""}]

    def fill(self, steps, now, old):
        orig = formula.same_value
        formula.same_value = lambda n, a, b: {"Helix #": now["h"] == old["h"], "Screw #": now["s"] == old["s"]}.get(n)
        try:
            with __import__("unittest").mock.patch.object(formula.Filled, "resolved", [], create=True):
                return formula.fill_steps(steps, [], "NEW1", "OLD1")[0]
        finally:
            formula.same_value = orig

    def steps(self, go):
        return [{"id": "s1", "text": "Change both", "caution": "", "media": [], "watch": "Helix #, Screw #", "same": "",
                 "cases": [{"same": "Screw #", "changed": "Helix #", "text": "Keep the screws", "go": go}]},
                {"id": "s2", "text": "Two", "caution": "", "media": []}, {"id": "s3", "text": "Three", "caution": "", "media": []},
                {"id": "s4", "text": "Four", "caution": "", "media": []}]

    def test_editor_posts_any_number_of_cases(self):
        from django.http import QueryDict

        from instructions.views import editor_fields
        q = QueryDict(mutable=True)
        for k, vs in {"s_text": ["one", "two"], "s_caution": ["", ""], "s_card": ["", ""], "s_watch": ["Helix #", ""], "s_same": ["", ""],
                      "s_id": ["s1", "s9"], "s_ncases": ["3", "0"], "s_c_same": ["a", "b", "c"], "s_c_changed": ["x", "y", "z"],
                      "s_c_text": ["t1", "t2", "t3"], "s_c_go": ["", "step:s9", "wi:WI-200"]}.items():
            q.setlist(k, vs)
        steps, _ = editor_fields(q)
        self.assertEqual([len(s["cases"]) for s in steps], [3, 0])
        self.assertEqual([c["go"] for c in steps[0]["cases"]], ["", "step:s9", "wi:WI-200"])
        self.assertEqual(steps[1]["id"], "s9")

    def test_saving_checks_where_cases_go(self):
        from hmi.engine import Need
        from instructions.cmds import _clean_steps
        out = _clean_steps(self.steps("step:s3"), self.x, ["Helix #", "Screw #"])
        self.assertEqual([s["id"] for s in out], ["s1", "s2", "s3", "s4"])   # ids kept: "go to" follows a moved step
        self.assertEqual(out[0]["cases"][0]["go"], "step:s3")
        back = self.steps("step:s1")
        back[0], back[2] = back[2], back[0]   # the step it goes to moved above it
        with self.assertRaisesRegex(Need, "pick a step after this one"):
            _clean_steps(back, self.x, ["Helix #", "Screw #"])
        self.assertEqual(_clean_steps(self.steps("wi:wi-200"), self.x, ["Helix #", "Screw #"])[0]["cases"][0]["go"], "wi:WI-200")
        for bad in ("wi:WI-100", "wi:WI-999"):   # itself, or not there
            with self.assertRaisesRegex(Need, "isn't there"):
                _clean_steps(self.steps(bad), self.x, ["Helix #", "Screw #"])
        dup = self.steps("")
        dup[1]["id"] = "s1"
        self.assertEqual(len({s["id"] for s in _clean_steps(dup, self.x, ["Helix #", "Screw #"])}), 4)   # a copied id gets a new one

    def test_go_to_a_later_step(self):
        out = self.fill(self.steps("step:s4"), {"h": 2, "s": 1}, {"h": 1, "s": 1})
        self.assertEqual([s["text"] for s in out], ["Keep the screws", "Four"])
        self.assertEqual(out[0]["then"], "then on to step 4 (steps 2–3 left out)")
        # the case doesn't fit: every step, in order
        self.assertEqual([s["text"] for s in self.fill(self.steps("step:s4"), {"h": 2, "s": 2}, {"h": 1, "s": 1})], ["Change both", "Two", "Three", "Four"])

    def test_carry_on_in_another_instruction(self):
        out = self.fill(self.steps("wi:WI-200"), {"h": 2, "s": 1}, {"h": 1, "s": 1})
        self.assertEqual([s["text"] for s in out], ["Keep the screws", "Pull the screws", "Fit new screws"])
        self.assertEqual(out[1]["from"], "WI-200 · Screw change")
        self.assertIn("WI-200", out[0]["then"])

    def test_typos_in_names_are_corrected(self):
        from instructions.cmds import _clean_steps
        fixes = []
        out = _clean_steps([{"text": "Set the helix to {Hlix #} and the screws to {screw#:was}", "caution": "", "media": [],
                             "watch": "Helix#, Scerw #", "same": "",
                             "cases": [{"same": "Screw #", "changed": "helx #", "text": "Keep {Screw  #}"}]}], self.x, ["Helix #", "Screw #"], fixes)
        self.assertEqual(out[0]["text"], "Set the helix to {Helix #} and the screws to {Screw #:was}")
        self.assertEqual(out[0]["watch"], "Helix #, Screw #")
        self.assertEqual(out[0]["cases"][0]["changed"], "Helix #")
        self.assertIn(("Hlix #", "Helix #"), fixes)
        self.assertIsNone(formula.closest_name("Totally different", ["Helix #", "Screw #"]))   # never a wild guess
        self.assertIsNone(formula.closest_name("Foam ", ["Foam 1", "Foam 2"]))                # two equally close: left alone


class RefusedSaveKeepsWork(TestCase):
    """A save that's refused (a name that can't be found) shows the editor again with everything as typed."""
    def test_nothing_lost(self):
        import json as J

        from django.test import Client
        from django.utils import timezone

        from instructions.models import Instruction, Revision
        from plant.demo import seed_demo
        seed_demo(reset=True)
        now = timezone.now()
        x = Instruction.objects.create(doc_no="WI-300", title="Old title", created=now, created_by="t")
        Revision.objects.create(instruction=x, rev=1, status="draft", author="t", created=now, updated=now,
                                steps=[{"id": "s1", "text": "Saved step", "caution": "", "media": []}])
        c = Client()
        c.get("/instructions/")
        c.post("/api/hmi/login", J.dumps({"pin": "9999"}), content_type="application/json")
        r = c.post("/instructions/do/wiSaveAll", {
            "id": x.pk, "title": "New title I typed", "kind": "changeover", "change_note": "my note",
            "s_text": ["First step I typed", "Use {Something nobody has}"], "s_caution": ["", ""], "s_card": ["", ""],
            "s_watch": ["", ""], "s_same": ["", ""], "s_id": ["s1", "s2"], "s_ncases": ["0", "0"],
            "p_name": ["Helix #"], "p_desc": [""], "p_target": [""], "p_min": [""], "p_max": [""], "p_unit": [""]})
        self.assertEqual(r.status_code, 200)
        h = r.content.decode()
        for typed in ("First step I typed", "{Something nobody has}", "New title I typed", "my note", 'value="Helix #"', "Nothing was saved", "data-wi-unsaved"):
            self.assertIn(typed, h)
        x.refresh_from_db()
        self.assertEqual((x.title, x.draft().steps[0]["text"]), ("Old title", "Saved step"))   # nothing saved


class EditorPage(TestCase):
    """The editor's variable list down the left (drag and drop) and Also read suggestions."""
    def test_page(self):
        import json as J

        from django.test import Client
        from django.utils import timezone

        from instructions.models import Instruction, Revision
        from plant.demo import seed_demo
        seed_demo(reset=True)
        now = timezone.now()
        x = Instruction.objects.create(doc_no="WI-400", title="Pleater", created=now, created_by="t")
        y = Instruction.objects.create(doc_no="WI-401", title="Glue station", created=now, created_by="t")
        Revision.objects.create(instruction=y, rev=1, status="approved", author="t", created=now, updated=now, steps=[])
        Instruction.objects.create(doc_no="WI-402", title="Only a draft", created=now, created_by="t")
        Revision.objects.create(instruction=x, rev=1, status="draft", author="t", created=now, updated=now, steps=[])
        c = Client()
        c.get("/quality/")
        c.post("/api/hmi/login", J.dumps({"pin": "9999"}), content_type="application/json")
        h = c.get(f"/instructions/{x.pk}/").content.decode()
        self.assertIn("data-wi-ins-side", h)
        self.assertIn('draggable="true"', h)
        self.assertNotIn("data-wi-ins-open", h)   # no pop-up in the editor: the list is always there
        self.assertIn("data-wi-docs", h)
        docs = J.loads(re.search(r'<script id="wi-docs" type="application/json">(.*?)</script>', h, re.S).group(1))
        self.assertIn({"doc": "WI-401", "title": "Glue station", "kind": "changeover"}, docs)
        self.assertNotIn("WI-402", [d["doc"] for d in docs])   # suggested only once in effect
        self.assertIn("data-wi-docs", c.get("/instructions/").content.decode())   # the New dialog too
