"""Safety signs on a work instruction step (instructions/signs.py): kept with the step, compared between revisions,
and drawn on the kiosk and in the editor."""
from django.core.cache import cache
from django.template.loader import render_to_string
from django.test import TestCase

from hmi import engine
from instructions import diff, signs
from instructions.cmds import changeover_checklist
from instructions.models import Instruction
from plant.demo import seed_demo
from plant.models import Person
from suite.templatetags.suite import wi_signs


class WiSigns(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.lead = Person.objects.filter(role="lead").first()

    def ex(self, name, **p):
        return engine.execute(name, p, engine.Ctx(user=self.lead))

    def test_clean(self):
        self.assertEqual(signs.clean(["pinch", "GLOVES", "nope", "pinch"]), ["gloves", "pinch"])   # known ones, once, in order
        self.assertEqual(signs.clean(None), [])

    def test_saved_with_the_step_and_compared(self):
        x = Instruction.objects.get(pk=self.ex("wiCreate", title="Knife change", kind="changeover", parts="", machines=[])["data"]["id"])
        self.assertTrue(self.ex("wiSave", id=x.pk, steps=[{"text": "Change the knife", "signs": ["blade", "gloves", "bogus"]},
                                                          {"text": "Close the guard"}])["ok"])
        r = x.draft()
        self.assertEqual(r.steps[0]["signs"], ["gloves", "blade"])
        self.assertNotIn("signs", r.steps[1])
        steps = changeover_checklist(x, r)[0]
        self.assertIn("blade", str(steps))   # carried to the kiosk's changeover steps
        old = [{"id": "a", "text": "Change the knife", "caution": "", "media": []}]
        new = [{"id": "a", "text": "Change the knife", "caution": "", "media": [], "signs": ["blade"]}]
        self.assertIn("safety signs", str(diff.steps(old, new)))

    def test_drawn(self):
        html = str(wi_signs(["hot", "lockout"]))
        self.assertEqual(html.count("<svg"), 2)
        self.assertIn("Hot surface", html)
        self.assertIn("wi-sign-must", html)
        self.assertEqual(wi_signs([]), "")
        page = render_to_string("instructions/_edit_step.html", {"s": {"text": "x", "signs": ["ears"]}, "i": 2, "signChoices": signs.choices()})
        self.assertIn('name="s_signs_2" value="ears" data-wi-sign checked', page)

    def test_mark_up_offered_on_photos_only(self):
        from types import SimpleNamespace as N
        media = [N(pk=7, kind="image", name="guard.jpg"), N(pk=8, kind="video", name="clip.mp4")]
        page = render_to_string("instructions/_edit_step.html", {"s": {"text": "x", "media": [7]}, "i": 0, "media": media, "signChoices": []})
        self.assertIn('data-wi-markup="/instructions/media/7"', page)
        self.assertNotIn('data-wi-markup="/instructions/media/8"', page)   # a video can't be marked up
