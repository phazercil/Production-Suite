"""Admin › Rules › Show filter sizes in mm: sizes are kept in inches; the operator screens show them in mm and QC
measurements are typed in mm."""
from django.core.cache import cache
from django.test import TestCase

from hmi import qc
from plant.models import PlantSettings


class DimsMm(TestCase):
    def set(self, on):
        s = PlantSettings.load()
        s.settings["dimsMm"] = on
        s.save()
        qc.mm_reset()
        cache.clear()

    def tearDown(self):
        qc.mm_reset()

    def test_off_is_inches(self):
        self.set(False)
        self.assertEqual(qc.shown(7.677), "7.68")
        self.assertEqual(qc.shown(7.677, 3), "7.677")
        self.assertEqual(qc.typed(7.68), 7.68)
        self.assertEqual(qc.fmt_tol("len", {"tol": 0.039}, {}), "±0.039")

    def test_on_is_mm(self):
        self.set(True)
        self.assertEqual(qc.shown(7.677), "195.0")
        self.assertEqual(qc.shown(7.677, 3), "195.00")
        self.assertAlmostEqual(qc.typed(195.0), 195.0 / 25.4)
        self.assertEqual(qc.fmt_tol("len", {"tol": 0.039}, {}), "±0.99")
        items = [{"key": "len", "label": "Length", "type": "measure", "spec": "len"}]
        self.assertAlmostEqual(qc.parse(items, {"len": "195"})["len"], 195 / 25.4)
        with self.assertRaisesMessage(ValueError, "in mm"):
            qc.parse(items, {"len": "x"})

    def test_setting_from_the_rules_page(self):
        from hmi import engine
        from plant.demo import seed_demo
        from plant.models import Person
        seed_demo(reset=True)
        r = engine.execute("settingSet", {"k": "dimsMm", "v": True}, engine.Ctx(user=Person.objects.get(pin="9999")))
        self.assertTrue(r["ok"], r)
        self.assertTrue(qc.mm_on())
