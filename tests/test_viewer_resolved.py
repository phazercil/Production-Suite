"""QC uses the sizes the 3D viewer shows: a filter's row from the asset database is laid over its saved design the
viewer's way (quality.viewer.resolved) before the sizes are worked out (dims) and copied into Parts & specs."""
from django.core.cache import cache
from django.test import TestCase

from hmi import engine
from hmi.commands.parts import pull_specs_3d
from plant.demo import seed_demo
from plant.models import FilterModel3D, PartSpec, Person
from quality.viewer import dims, resolved

from .test_filter_viewer import doc


class ResolvedDesign(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        d = doc("AQ8", mw=215)
        d["needs"] = ["P.mw"]   # a default the viewer still flags for review
        d["config"]["groups"] = {"side": {"bands": [{"bt": 1.5, "ob": 1, "ot": 1, "sb": 30}]}}
        self.x = FilterModel3D.objects.create(pid="AQ8", part="AQ8", data=d)

    def test_without_a_row_the_saved_design(self):
        self.assertEqual(resolved(self.x), self.x.data)
        self.assertEqual((dims(self.x)["pleats"], dims(self.x)["wid"]), (28, None))   # media width still flagged

    def test_the_row_wins_as_in_the_viewer(self):
        self.x.data = {**self.x.data, "db": {"row": {"pleat_count": "30", "media_width_mm": "8.5", "side_a_thickness_mm": "0.1", "uom": "in"}, "t": 1}}
        self.x.save()
        d = dims(self.x)
        self.assertEqual(d["pleats"], 30)
        self.assertEqual(d["len"], 30 * 9.8)
        self.assertAlmostEqual(d["wid"], 215.9 + 2.54 + 1.5)   # 8.5 in media; side A 0.1 in; side B as saved (the row set a band)
        self.assertEqual(self.x.data["config"]["P"]["pc"], 28)   # the saved design isn't changed
        pull_specs_3d("AQ8", engine.Ctx(user=Person.objects.get(pin="9999")))
        ps = PartSpec.objects.get(key="AQ8")
        self.assertEqual(ps.pleats, 30)   # what QC checks against is what the viewer shows

    def test_a_bad_cell_is_skipped(self):
        self.x.data = {**self.x.data, "db": {"row": {"pleat_count": "lots", "pleat_height_mm": "30"}, "t": 1}}
        self.x.save()
        self.assertEqual((dims(self.x)["pleats"], dims(self.x)["ph"]), (28, 30))
