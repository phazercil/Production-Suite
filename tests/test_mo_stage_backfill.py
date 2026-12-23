"""MOs that were on file before orders went by stage: after an update they take the stage their part number says
(1MG… Stage 1, 2MG… end bands, MG… the finished part for packaging) and join their order, as a new MO does. And a
part number with a stage prefix means the same filter in the Filter catalog, at that stage."""
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone

from hmi.models import QCCheck
from plant import mofamily
from plant.demo import seed_demo
from plant.models import MO, Machine
from plant.util import part_spec
from scheduler.models import Job

from .test_viewer_stages import filt


def old(number, part, qty=239, **kw):
    """An MO as it was saved before orders went by stage: no stage, the stages every order used to get."""
    base, rev = mofamily.split_number(number)
    return MO.objects.create(number=number, base=base, rev=rev, part=part, qty=qty, status="OPEN", source=kw.pop("source", "s2k"),
                             ops={"s1": True, "eb": True}, **kw)


def stages(mo):
    mo.refresh_from_db()
    return sorted(k for k, v in (mo.ops or {}).items() if v)


class ClassifyOnFile(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)

    def test_each_mo_goes_to_the_stage_its_part_number_says(self):
        first, second, final = old("308625-003", "1MG3965", 839), old("306900-001", "2MG4026"), old("306556-005", "MG4091HP", 608)
        self.assertEqual(mofamily.classify_on_file(), (3, 0))
        self.assertEqual([(stages(m), m.stage) for m in (first, second, final)], [(["s1"], "s1"), (["eb"], "eb"), (["pk"], "pk")])
        self.assertEqual(mofamily.classify_on_file(), (0, 0))                          # done once

    def test_the_stage_mos_of_one_order_become_one_order(self):
        a, b, c = old("312151-030", "1MG4107HP", 5000), old("312152-030", "2MG4107HP", 5000), old("312153-030", "MG4107HP", 2500)
        self.assertEqual(mofamily.classify_on_file(), (3, 0))
        for m in (a, b, c):
            m.refresh_from_db()
        self.assertEqual((a.parent_id, b.parent_id, c.parent_id), (c.pk, c.pk, None))   # the finished part's MO is the order
        self.assertEqual((stages(c), c.stage_qty), (["eb", "pk", "s1"], {"s1": 5000, "eb": 5000, "pk": 2500}))

    def test_an_mo_already_started_is_left_as_it_stands(self):
        made, on_board, running = old("400001-001", "MG4001", produced=10), old("400011-001", "MG4002"), old("400021-001", "MG4003")
        bar = Machine.objects.get(name="Barbara")
        Job.objects.create(mo=on_board, op="s1", machine=bar, req_start=timezone.now())
        from hmi.models import ShiftRun
        sh = ShiftRun.objects.filter(machine=bar, active=True).first()
        ShiftRun.objects.filter(pk=sh.pk).update(mo=running)
        self.assertEqual(mofamily.classify_on_file(), (0, 3))
        self.assertEqual([(stages(m), m.stage) for m in (made, on_board, running)], [(["eb", "s1"], "")] * 3)

    def test_only_s2k_mos(self):
        typed, pending, s2k_like = old("500001", "MG5001", source="manual"), old("500011", "MG5002", source="pending"), old("500021-002", "MG5003", source="manual")
        self.assertEqual(mofamily.classify_on_file(), (1, 0))                          # the one numbered like an S2K MO
        for m in (typed, pending):
            m.refresh_from_db()
        self.assertEqual([m.stage for m in (typed, pending)], ["", ""])
        s2k_like.refresh_from_db()
        self.assertEqual(s2k_like.stage, "pk")

    def test_it_runs_before_a_pull_so_new_stage_mos_join_old_ones(self):
        o = old("600002-001", "2MG6001", 400)
        mofamily.upsert([{"mo": "600003-001", "item": "MG6001", "qty": 200}])
        o.refresh_from_db()
        new = MO.objects.get(number="600003-001")
        self.assertEqual((o.stage, o.parent_id, stages(new)), ("eb", new.pk, ["eb", "pk"]))

    def test_it_runs_after_an_updates_migrations(self):
        from django.apps import apps
        from django.db.models.signals import post_migrate
        o = old("700002-001", "2MG7001")
        post_migrate.send(sender=apps.get_app_config("plant"), app_config=apps.get_app_config("plant"), using="default", verbosity=0, interactive=False)
        o.refresh_from_db()
        self.assertEqual(o.stage, "eb")


class ThePartNumberNamesTheStage(TestCase):
    def test_a_stage_prefix_is_the_same_filter_at_that_stage(self):
        filt("MG4062")                                                              # end bands on, added at stage 2
        final, s1, s2 = part_spec("MG4062"), part_spec("1MG4062"), part_spec("2MG4062")
        self.assertEqual((s1["key"], s2["key"], final["key"]), ("MG4062",) * 3)
        self.assertEqual((s1["stage"], s1["len"]), (1, round(240 / 25.4, 4)))      # Stage 1: before the end bands
        self.assertEqual((s2["stage"], s2["len"], final["stage"], final["len"]), (None, round(243 / 25.4, 4), None, round(243 / 25.4, 4)))

    def test_a_machines_stage_comes_first(self):
        filt("MG4063")
        self.assertEqual(part_spec("MG4063", stage="s1")["stage"], 1)              # the finished part's number, on a pleater
        self.assertEqual(part_spec("1MG4063", stage="eb")["stage"], None)
        self.assertEqual(part_spec("1MG4063", stage="pk")["stage"], None)          # asked for the finished filter outright

    def test_a_check_saved_before_stages_stays_against_the_finished_filter(self):
        from hmi import qc
        filt("MG4064")
        self.assertEqual(qc.check_spec(QCCheck(item="1MG4064", line="Barbara", values={"len": 9.5}))["stage"], None)
        self.assertEqual(qc.check_spec(QCCheck(item="1MG4064", line="Barbara", values={"len": 9.5, "sizesAt": "s1"}))["stage"], 1)
