"""Work instructions in a second language (instructions/translate.py) and comparing any two revisions."""
import json

from django.core.cache import cache
from django.test import Client, TestCase

from hmi import engine
from instructions import diff
from instructions.cmds import changeover_checklist
from instructions.models import Instruction
from plant.demo import seed_demo
from plant.models import Person, PlantSettings
from suite.templatetags.suite import wi_tr


class WiTranslate(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.lead = Person.objects.filter(role="lead").first()
        self.admin = Person.objects.get(pin="9999")
        x = self.ex("wiCreate", title="Knife change", kind="changeover", parts="", machines=[])
        self.x = Instruction.objects.get(pk=x["data"]["id"])

    def ex(self, name, user=None, **p):
        return engine.execute(name, p, engine.Ctx(user=user or self.lead))

    def lang(self, code):
        r = self.ex("settingSet", self.admin, k="wiLang", v=code)
        self.assertTrue(r["ok"], r)

    def test_setting(self):
        self.assertFalse(self.ex("settingSet", self.admin, k="wiLang", v="xx")["ok"])
        self.lang("es")
        self.assertEqual(PlantSettings.load().settings["wiLang"], "es")

    def test_needs_the_language_on(self):
        r = self.ex("wiSave", id=self.x.pk, steps=[{"text": "Change the knife", "tr": {"text": "Cambie la cuchilla"}}])
        self.assertIn("no second language is set", r["error"])

    def test_saved_filled_and_shown(self):
        self.lang("es")
        r = self.ex("wiSave", id=self.x.pk, params=[{"name": "Torque", "target": "12", "unit": "Nm"}],
                    steps=[{"text": "Tighten to {Torque}", "tr": {"text": "Apriete a {Torque}", "caution": "Filo <b>"}}, {"text": "Close the guard"}])
        self.assertTrue(r["ok"], r)
        rev = self.x.draft()
        self.assertEqual(rev.steps[0]["tr"], {"lang": "es", "text": "Apriete a {Torque}", "caution": "Filo <b>"})
        self.assertNotIn("tr", rev.steps[1])
        st = changeover_checklist(self.x, rev, "AQ1042")[0][0]
        self.assertEqual(st["tr"]["text"], "Apriete a 12 Nm")   # filled like the English
        html = str(wi_tr(st["tr"]))
        self.assertIn('lang="es"', html)
        self.assertIn("<p>Apriete a 12 Nm</p>", html)
        self.assertIn("Filo &lt;b&gt;", html)   # typed text is escaped
        self.lang("")
        self.assertEqual(wi_tr(st["tr"]), "")   # switched off: English only
        self.lang("vi")
        self.assertEqual(wi_tr(st["tr"]), "")   # a Spanish translation isn't shown as Vietnamese
        self.assertFalse(self.ex("wiSave", id=self.x.pk, steps=[{"text": "a", "tr": {"text": "{Nope}"}}])["ok"])   # checked like the English

    def test_compared(self):
        old = [{"id": "a", "text": "Change the knife", "tr": {"lang": "es", "text": "Cambie la cuchilla"}}]
        new = [{"id": "a", "text": "Change both knives", "tr": {"lang": "es", "text": "Cambie la cuchilla"}}]
        self.assertIn("translation not updated", diff.steps(old, new)[0]["also"])
        new[0]["tr"] = {"lang": "es", "text": "Cambie las dos cuchillas"}
        self.assertIn("translation", diff.steps(old, new)[0]["also"])
        self.assertNotIn("translation not updated", diff.steps(old, new)[0]["also"])

    def test_compare_any_two_revisions(self):
        for note, text in (("One", "Step one"), ("Two", "Step two"), ("Three", "Step three")):
            self.assertTrue(self.ex("wiSave", id=self.x.pk, change_note=note, steps=[{"id": "a", "text": text}])["ok"])
            self.assertTrue(self.ex("wiApprove", self.admin, id=self.x.pk)["ok"])
            if note != "Three":
                self.assertTrue(self.ex("wiDraft", id=self.x.pk)["ok"])
        c = Client()
        c.get("/quality/")
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        page = c.get(f"/instructions/{self.x.pk}/").content.decode()
        self.assertIn("rev 2 → rev 3", page)        # the approved one against the one it replaced
        self.assertIn("Compare with rev 3", page)
        page = c.get(f"/instructions/{self.x.pk}/?vs=1").content.decode()
        self.assertIn("rev 1 → rev 3", page)
        self.assertIn("one", page)
