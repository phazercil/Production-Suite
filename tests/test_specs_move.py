"""Parts & specs moved onto the filters in the Filter catalog (plant/specs.py, migration plant 0030)."""
import importlib
from types import SimpleNamespace as NS

from django.core.cache import cache
from django.test import TestCase

from plant import specs
from plant.demo import seed_demo
from plant.models import FilterModel3D
from plant.util import part_spec

from .test_filter_viewer import doc

mig = importlib.import_module("plant.migrations.0030_specs_into_filter_library")


def row(key, **kw):
    base = dict(pleats=None, len=None, wid=None, ph=None, sb=None, tol=None, speed=None, hand=[], extra={}, rev="A", media="", drawing_url="")
    return NS(key=key, **{**base, **kw})


class MoveRules(TestCase):
    """The migration's rules, on rows as the old table had them."""

    def test_a_filter_with_a_design_keeps_only_what_was_typed(self):
        sp, rev, url = mig.row_spec(row("MG1", pleats=40, len=9.5, wid=8.0, tol=0.06, hand=["wid"], speed=30,
                                        extra={"speedBy": {"Barbara": 24}, "plan": {"s2": 400}, "x1": 0.75}, rev="C",
                                        media="Carbon", drawing_url="https://d/x.pdf"), True, True)
        self.assertEqual(sp, {"typed": {"wid": 8.0}, "tol": 0.06, "mediaOld": "Carbon", "speed": 30, "speedBy": {"Barbara": 24},
                              "plan": {"s2": 400}, "extra": {"x1": 0.75}})
        self.assertEqual((rev, url), ("C", "https://d/x.pdf"))

    def test_asset_database_dimensions_are_kept_as_its_copy(self):
        sp, _, _ = mig.row_spec(row("MG1", pleats=40, len=9.5, wid=8.0, hand=["wid"], extra={"x1": 0.75}), True, False)
        self.assertEqual((sp["typed"], sp["db"]), ({"wid": 8.0}, {"pleats": 40, "len": 9.5, "x1": 0.75}))

    def test_a_part_with_no_filter_keeps_everything_as_typed(self):
        sp, _, _ = mig.row_spec(row("ZZ1", pleats=40, len=9.5, media="Carbon"), False, True)
        self.assertEqual(sp, {"typed": {"pleats": 40, "len": 9.5}, "media": "Carbon"})

    def test_two_rows_of_one_filter_first_wins_and_the_other_is_kept_to_check(self):
        into = {}
        mig.merge(into, {"speed": 30, "typed": {"wid": 8.0}}, "MG7001")
        mig.merge(into, {"speed": 25, "typed": {"wid": 8.0, "ph": 1.1}}, "MG7002")
        self.assertEqual((into["speed"], into["typed"]), (30, {"wid": 8.0, "ph": 1.1}))
        self.assertEqual(into["conflicts"], [{"key": "MG7002", "what": "speed", "value": 25}])


class OnTheFilter(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)

    def test_sizes_come_from_the_design_and_typed_values_fill_the_gaps(self):
        d = doc("AQ7")
        d.setdefault("info", {})["cust"] = "MG7001, 2MG7002"
        d["needs"] = ["P.mw"]   # its media width isn't a real value yet
        x = FilterModel3D.objects.create(pid="AQ7", part="AQ7", data=d)
        specs.save(x, typed={"wid": 8.5, "pleats": 99}, tol=0.05)
        for k in ("AQ7", "MG7001", "2MG7002"):
            s = part_spec(k)
            self.assertEqual(s["wid"], 8.5)                       # typed: the design has none
            self.assertNotEqual(s["pleats"], 99)                  # the design's own value wins
            self.assertEqual(s["tol"], 0.05)
        self.assertEqual(specs.get("AQ7").hand, ["wid"])

    def test_a_part_with_no_design_is_not_a_library_filter(self):
        specs.put("ZZ1", pleats=40, len=9.5)
        self.assertEqual((part_spec("ZZ1")["pleats"], part_spec("1ZZ1")["len"]), (40, 9.5))
        self.assertFalse(FilterModel3D.designs.filter(part="ZZ1").exists())
        from quality.viewer import find
        self.assertIsNone(find("ZZ1"))

    def test_saving_its_design_takes_over_the_typed_values(self):
        specs.put("MG7001", pleats=40, tol=0.05, speed=30)
        d = doc("AQ7")
        d.setdefault("info", {})["cust"] = "MG7001"
        x = FilterModel3D.objects.create(pid="AQ7", part="AQ7", data=d)
        self.assertTrue(specs.adopt(x))
        x.refresh_from_db()
        self.assertEqual((x.spec["tol"], x.spec["speed"], x.spec["typed"]), (0.05, 30, {"pleats": 40}))
        self.assertFalse(FilterModel3D.objects.filter(spec__noDesign=True, part="MG7001").exists())
        self.assertEqual(specs.get("MG7001").x.pk, x.pk)
