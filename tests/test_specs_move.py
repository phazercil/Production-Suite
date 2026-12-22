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


class WhichFilter(TestCase):
    """A part number means a filter by its customer / OE numbers, then by a base number only one filter has. The
    part name in the library ("AQ1241-Particulate") is a label."""

    def setUp(self):
        cache.clear()
        seed_demo(reset=True)

        def filt(pid, base, cust, media, pleats):
            d = doc(pid)
            d["info"].update(base=base, cust=cust, mtype=media)
            d["config"]["P"]["pc"] = pleats
            return FilterModel3D.objects.create(pid=pid, part=pid, data=d)
        self.part = filt("AQ1241-Particulate", "AQ1241", "MG4090", "Particulate", 31)
        self.hepa = filt("AQ1241-HEPA", "AQ1241", "MG4090HP", "HEPA", 26)
        self.solo = filt("AQ1300-Carbon", "AQ1300", "MG5000", "Carbon", 40)

    def test_customer_number_then_unique_base(self):
        from quality.viewer import find
        self.assertEqual(find("MG4090").pk, self.part.pk)
        self.assertEqual(find("2MG4090HP").pk, self.hepa.pk)          # a stage prefix is the same filter
        self.assertEqual(find("AQ1300").pk, self.solo.pk)             # its base number: only one filter has it
        self.assertEqual((part_spec("MG4090")["pleats"], part_spec("MG4090HP")["pleats"], part_spec("AQ1300")["pleats"]), (31, 26, 40))
        self.assertEqual(find("AQ1241-HEPA").pk, self.hepa.pk)        # the part name still opens it

    def test_a_shared_base_number_picks_nothing(self):
        from quality.viewer import find
        self.assertIsNone(find("AQ1241"))
        self.assertEqual(sorted(x.pk for x in specs.shared("AQ1241")), sorted([self.part.pk, self.hepa.pk]))
        self.assertTrue(part_spec("AQ1241").get("estimated"))        # no sizes guessed from either

    def test_screens_name_a_filter_by_its_numbers(self):
        from hmi.recipes import part_for_recipe
        self.assertEqual(specs.label(self.part), "MG4090")
        self.assertEqual(part_for_recipe("AQ1300", "Barbara"), ("MG5000", "named"))
        self.assertEqual(part_for_recipe("AQ1241", "Barbara"), ("", "shared"))

    def test_the_line_display_names_both_when_the_recipe_is_a_shared_base(self):
        from django.test import Client
        from hmi.models import LineState, ShiftRun
        from plant.models import MO, Machine
        m = Machine.objects.get(name="Barbara")
        ShiftRun.objects.filter(machine=m).update(active=False, active_machine=None)
        MO.objects.filter(line=m).update(line=None, seq=0)
        from scheduler.models import Job
        Job.objects.filter(machine=m).delete()
        LineState.objects.update_or_create(machine=m, defaults={"feed": {"type": "demo", "recipe": "AQ1241"}})
        h = Client().get("/display/Barbara/").content.decode()
        self.assertIn("base number of more than one filter", h)
        self.assertIn("MG4090 (Particulate)", h)
        self.assertIn("MG4090HP (HEPA)", h)

    def test_the_viewer_opens_the_filter_the_number_means(self):
        import json

        from django.test import Client
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        r = c.post("/api/quality/fv/refresh", json.dumps({"part": "MG4090"}), content_type="application/json").json()
        self.assertEqual((r["id"], r["label"]), ("AQ1241-Particulate", "MG4090"))
        r = c.post("/api/quality/fv/refresh", json.dumps({"part": "AQ1241"}), content_type="application/json").json()
        self.assertEqual(sorted(x["label"] for x in r["shared"]), ["MG4090", "MG4090HP"])
