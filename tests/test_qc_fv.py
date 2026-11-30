"""QC check items: a value from the filter's 3D library (with a tolerance in mm), and a name on every item."""
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone

from hmi import engine, qc
from hmi.models import ShiftRun
from plant.demo import seed_demo
from plant.models import FilterModel3D, Person, PlantSettings

from .test_filter_viewer import doc


class QcFromThe3dLibrary(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.lead = Person.objects.get(pin="9999")
        self.sh = ShiftRun.objects.get(line="Barbara", active=True)
        FilterModel3D.objects.create(pid=self.sh.mo.part, part=self.sh.mo.part, data=doc(self.sh.mo.part, ph=28))

    def cmd(self, c, p):
        return engine.execute(c, p, engine.Ctx(user=self.lead, line="Barbara", t=timezone.now()))

    def var(self):
        names = [n for n, _ in qc.fv_choices()]
        return next(n for n in names if n.lower().startswith("pleat height"))

    def test_add_and_judge_against_the_filters_value(self):
        v = self.var()
        self.assertFalse(self.cmd("qcItemAdd", {"stage": "s1", "type": "fv", "var": v, "minus": "", "plus": "1"})["ok"])
        r = self.cmd("qcItemAdd", {"stage": "s1", "type": "fv", "var": v, "label": "Pleat height (3D)", "minus": "0.5", "plus": "1"})
        self.assertTrue(r["ok"], r)
        it = [i for i in qc.items_for("s1") if i["type"] == "fv"][0]
        self.assertEqual((it["label"], it["minus"], it["plus"]), ("Pleat height (3D)", 0.5, 1.0))
        part = {"key": "X", "item": self.sh.mo.part}
        self.assertEqual(qc.target(it, part), 28.0)
        self.assertTrue(qc.item_ok(it, 28.9, part))
        self.assertFalse(qc.item_ok(it, 27.4, part))
        self.assertEqual(qc.judge([it], {it["key"]: 27.4}, part)[1], [it["key"]])
        self.assertIsNone(qc.item_ok(it, 30, {"key": "ZZ", "item": "ZZ999"}))   # not in the library: not judged
        self.assertEqual(qc.fmt_fv_tol(it), "+1 / −0.5 mm")

    def test_names(self):
        self.assertTrue(self.cmd("qcItemName", {"stage": "s1", "i": 0, "label": "Overall length (L)"})["ok"])
        it = qc.items_for("s1")[0]
        self.assertEqual((it["key"], it["label"], it["std"]), ("len", "Overall length (L)", "Length"))
        self.assertTrue(self.cmd("qcItemMove", {"stage": "s1", "i": 0, "d": 1})["ok"])   # the name stays with it
        self.assertEqual(qc.items_for("s1")[1]["label"], "Overall length (L)")
        self.assertTrue(self.cmd("qcItemName", {"stage": "s1", "i": 1, "label": ""})["ok"])   # back to its own name
        self.assertEqual(qc.items_for("s1")[1]["label"], "Length")
        self.assertNotIn("label", [x for x in PlantSettings.load().config["qcItems"]["s1"] if x["key"] == "len"][0])
