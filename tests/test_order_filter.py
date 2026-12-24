"""An order for a base number several filters share: a planner picks which one (plant.mofamily.pick_filter)."""
from hmi import recipes
from hmi.autolink import printed_for
from packkiosk import tags
from plant import mofamily
from plant.models import MO, FilterModel3D
from plant.util import part_spec
from scheduler.engine import load_world

from .test_scheduler_end_split import Base
from .test_scheduler_split import post


def design(pid, base, cust, **info):
    return FilterModel3D.objects.create(pid=pid, part=pid, data={"part": pid, "info": {"base": base, "cust": cust, **info}},
                                        spec={"typed": {"pleats": 25 if "Part" in pid else 40}})


class Pick(Base):
    def setUp(self):
        super().setUp()
        self.p, self.h = design("AQ8251-Particulate", "AQ8251", "MG8107"), design("AQ8251-HEPA", "AQ8251", "MG8107HP")
        self.o = MO.objects.create(number="399068", part="AQ8251", qty=3230, ops={"s1": True})

    def pick(self, pid):
        return post(self.c, "/api/scheduler/mo", {"id": self.o.pk, "filterPid": pid})

    def row(self):
        return load_world()["mos"][self.o.pk]

    def test_the_order_offers_the_filters_and_keeps_the_pick(self):
        self.assertIsNone(part_spec(self.o.part)["pleats"] if not part_spec(self.o.part).get("estimated") else None)
        self.assertEqual({f["pid"] for f in self.row()["filters"]}, {self.p.pid, self.h.pid})
        r = self.pick(self.p.pid)
        self.assertTrue(r["ok"], r)
        self.o.refresh_from_db()
        self.assertEqual((self.o.part, self.o.ordered_part, self.o.asked), ("AQ8251-PARTICULATE", "AQ8251", "AQ8251"))
        self.assertEqual(part_spec(self.o.part)["pleats"], 25)
        self.assertEqual([f["pid"] for f in self.row()["filters"] if f["on"]], [self.p.pid])
        self.assertTrue(self.pick(self.h.pid)["ok"])          # changed later
        self.o.refresh_from_db()
        self.assertEqual((self.o.part, self.o.ordered_part), ("AQ8251-HEPA", "AQ8251"))
        self.assertTrue(self.pick("")["ok"])                  # and taken back
        self.o.refresh_from_db()
        self.assertEqual((self.o.part, self.o.ordered_part), ("AQ8251", ""))

    def test_only_a_filter_that_has_the_number(self):
        x = design("AQ9000-P", "AQ9000", "MG9000")
        self.assertFalse(self.pick(x.pid)["ok"])
        self.o.refresh_from_db()
        self.assertEqual(self.o.part, "AQ8251")

    def test_the_stage_digit_stays_and_s2k_does_not_undo_it(self):
        MO.objects.filter(pk=self.o.pk).update(part="1AQ8251", source="s2k", base="399068", stage="s1")
        self.assertTrue(self.pick(self.p.pid)["ok"])
        mofamily.upsert([{"mo": "399068-001", "item": "1AQ8251", "qty": 3000}], "s2k")
        self.o.refresh_from_db()
        self.assertEqual((self.o.part, self.o.ordered_part, self.o.rev), ("1AQ8251-PARTICULATE", "1AQ8251", 1))

    def test_the_next_stage_mo_still_joins_the_order(self):
        MO.objects.filter(pk=self.o.pk).update(part="1AQ8251", source="s2k", base="399068", stage="s1")
        self.pick(self.p.pid)
        mofamily.upsert([{"mo": "399069", "item": "AQ8251", "qty": 3230}], "s2k")
        top = MO.objects.get(number="399069")
        self.o.refresh_from_db()
        self.assertEqual(self.o.parent, top)
        self.assertEqual((top.part.upper(), top.ordered_part), ("AQ8251-PARTICULATE", "AQ8251"))   # the pick goes with the order
        self.assertEqual(part_spec(top.part)["pleats"], 25)

    def test_print_tags_and_recipe_use_the_ordered_number(self):
        self.pick(self.p.pid)
        self.o.refresh_from_db()
        self.assertEqual(printed_for(self.o, "AQ8251 | LOT 1"), 2)
        self.assertEqual(tags.suggest(mo="399068")["part"], "AQ8251")
        self.assertTrue(recipes.recipe_ok(self.o.part, "Barbara", "AQ8251"))
        self.assertFalse(recipes.recipe_ok(self.o.part, "Barbara", "AQ1"))
