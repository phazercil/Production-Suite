"""A filter's production stages (3D viewer › Production stages): each band, foam strip and other part is added at a
stage, so the filter's size as it leaves Stage 1 isn't the finished filter's. The server reads the stages as the viewer
does, works the size out per stage, and QC on a machine judges against the size at that machine's stage."""
from django.test import TestCase

from hmi import engine, qc
from hmi.models import QCCheck
from plant import specs
from plant.models import FilterModel3D
from plant.util import part_spec, viewer_stage
from quality import viewer


def filt(part, needs=(), side=True, end=True, foams=(), stages=None, typed=None, **P):
    P = {"pc": 40, "pp": 6.0, "mw": 200.0, "ph": 30.0, **P}
    band = {"sb": 25.4, "bt": 1.5, "ob": 1.0, "ot": 2.0}
    cfg = {"P": P, "ui": {"side_c_on": side, "end_c_on": end}, "foams": list(foams),
           "groups": {"side": {"bands": [band, band]}, "end": {"bands": [dict(band, ot=4.0), dict(band, ot=4.0)]}}}
    if stages is not None:
        cfg["stages"] = stages
    return FilterModel3D.objects.create(pid=part, part=part, spec={"typed": typed} if typed else {},
                                        data={"info": {}, "needs": list(needs), "config": cfg})


class Stages(TestCase):
    def test_a_filter_with_no_stages_has_the_default(self):
        for saved in (None, {}, {"names": ["Stage 1"], "a": {"side": 1, "end": 1}}, {"names": [" "], "a": {}}):
            with self.subTest(saved=saved):
                st = viewer.stages({"stages": saved} if saved is not None else {})
                self.assertEqual(st["names"], ["Stage 1", "Stage 2"])
                self.assertEqual((st["a"]["side"], st["a"]["end"], st["a"]["tab"], st["a"]["ink"]), (1, 2, 2, 1))

    def test_saved_stages_are_read_as_the_viewer_reads_them(self):
        st = viewer.stages({"stages": {"names": ["Pleat", "", "Band", "Pack"], "a": {"side": 2, "end": "3", "tab": 9, "glue": 0}}})
        self.assertEqual(st["names"], ["Pleat", "Band", "Pack"])                    # a blank name is dropped
        self.assertEqual((st["a"]["side"], st["a"]["end"], st["a"]["tab"], st["a"]["glue"]), (2, 3, 3, 1))   # kept inside the list
        self.assertEqual(st["a"]["efold"], 2)                                       # not saved: the default's
        one = viewer.stages({"stages": {"names": ["Stage 1"], "a": {"end": 2}}})    # one stage, but something moved: kept
        self.assertEqual((one["names"], one["a"]["end"]), (["Stage 1"], 1))


    def test_a_change_of_stage_is_recorded_with_the_design(self):
        old = {"config": {"foams": [{"where": "all", "t": 5}]}}
        self.assertEqual(viewer.stage_changes(old, {"config": {"foams": [{"where": "all", "t": 5, "stage": 1}], "stages": viewer.STAGE_DEFAULT}}), [])
        new = {"config": {"foams": [{"where": "all", "t": 5, "stage": 3}],
                          "stages": {"names": ["Pleat", "Band", "Foam"], "a": {**viewer.STAGE_DEFAULT["a"], "tab": 3}}}}
        self.assertEqual(viewer.stage_changes(old, new), ["Production stages Stage 1, Stage 2 → Pleat, Band, Foam",
                                                          "Pull tab added at stage 2 → 3", "Foam 1 added at stage 1 → 3"])


class SizeByStage(TestCase):
    def test_end_bands_at_stage_2_are_not_in_the_stage_1_length(self):
        x = filt("MG1")
        final, s1 = viewer.dims(x), viewer.dims(x, 1)
        self.assertEqual((final["olen"], final["wid"], final["hgt"]), (243, 203, 35))
        self.assertEqual((s1["olen"], s1["wid"], s1["hgt"], s1["sb"]), (240, 203, 33, 25.4))   # side bands only
        self.assertEqual(viewer.dims(x, 2)["olen"], 243)

    def test_side_bands_and_foam_follow_their_own_stage(self):
        x = filt("MG2", stages={"names": ["Pleat", "Band", "Foam"], "a": {"side": 2, "end": 2}},
                 foams=[{"where": "side0", "t": 5, "stage": 3}, {"where": "end0", "t": 4}])
        s1, s2 = viewer.dims(x, 1), viewer.dims(x, 2)
        self.assertEqual((s1["olen"], s1["wid"], s1["sb"], s1["side_on"]), (244, 200, None, False))   # bare pack + the stage 1 foam
        self.assertEqual((s2["olen"], s2["wid"], s2["sb"]), (247, 203, 25.4))
        self.assertEqual(viewer.dims(x)["wid"], 208)

    def test_a_value_to_review_only_blocks_the_stages_it_is_part_of(self):
        x = filt("MG3", needs=["band.end.0.bt", "foam.0.t"], foams=[{"where": "all", "t": 5, "stage": 2}])
        self.assertEqual((viewer.dims(x)["olen"], viewer.dims(x)["wid"]), (None, None))
        self.assertEqual((viewer.dims(x, 1)["olen"], viewer.dims(x, 1)["wid"]), (240, 203))

    def test_stage_sizes_lists_only_the_stages_that_differ(self):
        self.assertEqual([n for n, *_ in viewer.stage_sizes(filt("MG4"))], [1])
        self.assertEqual(viewer.stage_sizes(filt("MG5", end=False)), [])             # nothing added after stage 1 changes the size
        three = filt("MG6", stages={"names": ["A", "B", "C"], "a": {"side": 1, "end": 2}})
        (n, name, d, same), = viewer.stage_sizes(three)                            # stage 2 is already the finished size
        self.assertEqual((n, name, d["olen"], sorted(same)), (1, "A", 240, ["sb", "wid"]))


class SpecAtAStage(TestCase):
    def test_machine_stages_map_to_the_filters_stages_by_order(self):
        self.assertEqual([viewer_stage(s, 3) for s in ("s1", "eb", "ac", "gb", "pk", "", None)], [1, 2, None, None, None, None, None])
        self.assertEqual(viewer_stage("s1", 1), None)                               # a one-stage filter is finished at stage 1

    def test_the_lookup_gives_the_size_at_the_machines_stage(self):
        filt("MG7")
        final, s1 = part_spec("MG7"), part_spec("MG7", stage="s1")
        self.assertEqual((final["len"], final["stage"]), (round(243 / 25.4, 4), None))
        self.assertEqual((s1["len"], s1["wid"], s1["sb"], s1["stage"], s1["stageName"]), (round(240 / 25.4, 4), final["wid"], 1.0, 1, "Stage 1"))
        self.assertEqual(s1["stageMm"]["olen"], 240)
        for stage in ("eb", "ac", "pk"):                                            # at or past the filter's last stage: finished
            self.assertEqual((part_spec("MG7", stage=stage)["len"], part_spec("MG7", stage=stage)["stage"]), (final["len"], None))
        self.assertEqual(part_spec("NOPE", stage="s1")["stage"], None)
        filt("MG7B", end=False)                                                     # same size at stage 1, but its pull tab comes later
        same = part_spec("MG7B", stage="s1")
        self.assertEqual((same["stage"], same["len"], "stageMm" in same), (1, round(240 / 25.4, 4), False))

    def test_a_hand_typed_size_is_the_finished_filters_only(self):
        filt("MG8", needs=["P.pp"], typed={"len": 9.5, "wid": 7.9})                  # pitch not entered: length typed by hand
        final, s1 = part_spec("MG8"), part_spec("MG8", stage="s1")
        self.assertEqual((final["len"], final["wid"]), (9.5, round(203 / 25.4, 4)))
        self.assertEqual(s1["len"], None)                                           # end bands come later: not the typed finished length
        self.assertEqual(s1["wid"], final["wid"])                                   # built the same at stage 1

    def test_sizes_from_the_asset_database_have_no_stages(self):
        x = filt("MG9")
        specs.save(x, db={"len": 9.6, "wid": 8.0})
        from unittest import mock
        with mock.patch("plant.specs.from_library", return_value=False):
            s1 = part_spec("MG9", stage="s1")
        self.assertEqual((s1["len"], s1["stage"], "stageMm" in s1), (9.6, 1, False))   # the model's stage, the database's size


class QCAtTheMachinesStage(TestCase):
    def setUp(self):
        specs.save(filt("MGQ1"), tol=0.03)

    def _spec(self, stage):
        return {**engine.spec_for("MGQ1", stage), "item": "MGQ1"}

    def test_a_pleater_judges_the_length_before_the_end_bands(self):
        items = [i for i in qc.items_for("s1") if i["key"] == "len"]
        at_s1 = round(240 / 25.4, 4)
        self.assertEqual(qc.judge(items, {"len": at_s1}, self._spec("s1")), (True, []))
        self.assertEqual(qc.judge(items, {"len": at_s1}, self._spec("eb")), (False, ["len"]))    # the finished length there
        self.assertEqual(qc.judge(items, {"len": at_s1}, self._spec(None)), (False, ["len"]))

    def test_a_3d_library_size_is_the_stages_too(self):
        it = {"key": "x", "type": "fv", "var": "Overall length (mm)", "plus": 0.5, "minus": 0.5}
        self.assertEqual((qc.target(it, self._spec("s1")), qc.target(it, self._spec(None))), (240, 243))
        it = {"key": "y", "type": "fv", "var": "Pleat count", "plus": 0, "minus": 0}
        self.assertEqual(qc.target(it, self._spec("s1")), 40)                        # not a size: the filter's own value

    def test_a_saved_check_remembers_the_stage_it_was_judged_at(self):
        new = QCCheck(item="MGQ1", line="Barbara", values={"len": 9.45, "sizesAt": "s1"})
        old = QCCheck(item="MGQ1", line="Barbara", values={"len": 9.45})            # saved before sizes went by stage
        self.assertEqual(qc.check_spec(new)["stage"], 1)
        self.assertEqual((qc.check_spec(old)["stage"], qc.check_spec(old)["len"]), (None, round(243 / 25.4, 4)))


class OnTheFloor(TestCase):
    """A pleater's kiosk checks and shows the filter as it leaves Stage 1; the viewer page is told that stage."""

    def setUp(self):
        from django.core.cache import cache
        from django.test import Client

        from hmi.models import ShiftRun
        from plant.demo import seed_demo

        from .test_suite import no_planned_time
        no_planned_time(self)
        cache.clear()
        seed_demo(reset=True)
        self.sh = ShiftRun.objects.filter(line="Barbara", active=True).select_related("mo").first()
        self.part = self.sh.mo.part
        x = filt(self.part)                 # the running part gets a 3D design: end bands on, added at stage 2
        specs.adopt(x)
        specs.save(x, tol=0.03)
        self.c = Client(HTTP_HX_REQUEST="true")
        self.c.post("/kiosk/do/station", {"line": "Barbara"})
        self.c.post("/kiosk/do/login", {"pin": "1111"})

    def test_the_qc_check_is_judged_and_kept_at_stage_1(self):
        self.assertContains(self.c.get("/kiosk/m/qc"), "as it leaves Stage 1 (stage 1 of 2), not the finished filter")
        at_s1 = round(240 / 25.4, 3)
        good = {"len": at_s1, "wid": round(203 / 25.4, 3), "ph": round(30 / 25.4, 3), "sbl": 1.0, "sbr": 1.0, "glue": "Pass", "cut": "Pass"}
        self.c.post("/kiosk/do/qcSave", {"lateReason": "test", **good})
        q = QCCheck.objects.filter(shift=self.sh).latest("id")
        self.assertEqual((q.passed, q.fails, q.values["sizesAt"]), (True, [], "s1"))
        self.c.post("/kiosk/do/qcSave", {"lateReason": "test", **good, "len": round(243 / 25.4, 3)})   # the finished length fails here
        self.assertEqual(QCCheck.objects.filter(shift=self.sh).latest("id").fails, ["len"])

    def test_part_info_shows_the_stage_and_tells_the_model(self):
        r = self.c.get("/kiosk/v/part-info")
        self.assertContains(r, "at=Barbara")
        self.assertContains(r, f"These sizes are {self.part} as it leaves Stage 1")

    def test_the_viewer_is_told_the_machines_stage(self):
        import json

        from plant.models import Machine

        def stage(**body):
            return self.c.post("/api/quality/fv/refresh", json.dumps({"part": self.part, **body}), content_type="application/json").json()["stage"]
        self.assertEqual((stage(at="Barbara"), stage(line="Barbara"), stage()), (1, 1, None))
        Machine.objects.filter(name="Salvatore").update(stage="eb")
        self.assertIsNone(stage(at="Salvatore"))                                    # the filter's last stage: the finished filter
