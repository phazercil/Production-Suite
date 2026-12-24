"""A feature switched off in a filter's 3D design has no values for that filter, isn't on the operator's Part Info, and
its QC checks aren't asked. And the wall screen's charts share one time axis."""
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from datakiosk import screen
from hmi import engine, qc
from hmi.kscreen import filter_sheet
from hmi.models import PpmReading, QCCheck, ShiftRun
from instructions import formula
from plant.demo import seed_demo
from plant.models import FilterModel3D, Machine, Person, PlantSettings
from plant.util import part_spec
from quality import viewer

BAND = {"sb": 30, "bt": 1.5, "ob": 1, "ot": 1, "scored": False, "fx": 12, "fold": False, "ol": 9}
UI = {"side_c_on": True, "end_c_on": False, "c_tab": False, "c_glue": False, "c_ink": True, "s_orient": "up", "i_job": "4062HP"}


def design(ui=None, needs=(), **info):
    return {"info": {"eband": "EB-77", "sband": "SB-12", **info}, "needs": list(needs), "config": {
        "P": {"ph": 28, "pc": 28, "pp": 9.8, "mw": 200, "tf": 41, "gn": 6}, "ui": {**UI, **(ui or {})}, "foams": [],
        "groups": {"side": {"bands": [dict(BAND), dict(BAND)]}, "end": {"bands": [dict(BAND), dict(BAND)]}}}}


class Features(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.sh = ShiftRun.objects.select_related("mo", "machine").get(line="Barbara", active=True)
        self.part = self.sh.mo.part
        self.ctx = engine.Ctx(user=Person.objects.get(pin="9999"), line="Barbara")

    def filter(self, **kw):
        FilterModel3D.objects.filter(part=self.part).delete()
        cache.clear()
        return FilterModel3D.objects.create(pid=self.part, part=self.part, data=design(**kw))

    def keys(self, vals=None):
        return [i["key"] for i in qc.items_for_part("s1", self.part, vals=vals)]

    def test_what_is_off_has_no_values(self):
        x = self.filter()
        st, off = viewer.feature_state(x)
        self.assertEqual((st["side"], st["end"], st["tab"], st["ink"], st["foam"], st["score"], st["fold"]),
                         (True, False, False, True, False, False, False))
        v = formula.values_for(self.part)
        got = {n: v.get(formula._norm(n)) for n in ("End A height (mm)", "Pull tab free length (mm)", "Glue bead count", "End band material #",
                                                    "Side A height (mm)", "Side A score flap length (mm)", "Pull tab", "Side band material #")}
        self.assertEqual(got, {"End A height (mm)": None, "Pull tab free length (mm)": None, "Glue bead count": None, "End band material #": None,
                               "Side A height (mm)": 30, "Side A score flap length (mm)": None, "Pull tab": 0, "Side band material #": "SB-12"})
        x.refresh_from_db()
        self.assertEqual(x.data["config"]["P"]["tf"], 41)   # still in the design: it's back when the feature is switched on

    def test_part_info_lists_only_what_the_filter_has(self):
        self.filter()
        ok, sheet = filter_sheet(self.part)
        names = [n for g in sheet for n, _ in g["rows"]]
        self.assertTrue(ok)
        self.assertIn("Side A height (mm)", names)
        self.assertFalse([n for n in names if n.startswith(("End ", "Pull tab", "Glue bead", "Foam"))], names)
        self.assertIn(("Side bands", "Yes"), [r for g in sheet for r in g["rows"]])

    def test_not_known_leaves_nothing_out(self):
        x = self.filter(needs=["ui.end_c_on"])
        self.assertIsNone(viewer.feature_state(x)[0]["end"])
        self.assertEqual(formula.values_for(self.part)[formula._norm("End A height (mm)")], 30)
        FilterModel3D.objects.filter(pk=x.pk).update(data={"config": {}, "info": {}})
        self.assertEqual(viewer.feature_state(FilterModel3D.objects.get(pk=x.pk))[1], set())

    def test_the_asset_database_row_decides_first(self):
        d = design()
        d["db"] = {"row": {"pull_tab": "Yes", "side_bands": "No"}}
        st = viewer.feature_state(FilterModel3D(pid="Z", part="Z", data=d))[0]
        self.assertEqual((st["tab"], st["side"]), (True, False))

    def test_side_band_checks_only_with_side_bands(self):
        self.filter()
        self.assertIn("sbl", self.keys())
        self.filter(ui={"side_c_on": False})
        self.assertEqual(self.keys(), ["len", "wid", "ph", "glue", "cut", "scrap"])
        self.assertIsNone(part_spec(self.part)["sb"])
        self.assertIn("sbl", self.keys({"sbl": 1.2}))   # a saved check being changed keeps what it recorded
        FilterModel3D.objects.filter(part=self.part).delete()
        cache.clear()
        self.assertIn("sbl", self.keys())               # no 3D design: everything is asked

    def test_a_typed_side_band_height_isnt_used_without_side_bands(self):
        x = self.filter(ui={"side_c_on": False})
        x.spec = {"typed": {"sb": 1.1}}
        x.save()
        self.assertIsNone(part_spec(self.part)["sb"])

    def test_saving_a_check_doesnt_ask_for_what_isnt_there(self):
        self.filter(ui={"side_c_on": False})
        k = Client(HTTP_HX_REQUEST="true")
        k.post("/kiosk/do/station", {"line": "Barbara"})
        k.post("/api/hmi/login", '{"pin": "9999"}', content_type="application/json")
        form = k.get("/kiosk/m/qc").content.decode()
        self.assertNotIn("Side band height", form)
        self.assertIn("Pleat height", form)
        r = engine.execute("qcSave", {"line": "Barbara", "len": "10.8", "wid": "8", "ph": "1.1", "glue": "Pass", "cut": "Pass", "scrap": "0",
                                      "lateReason": "x"}, self.ctx)
        self.assertNotIn("error", r)
        self.assertNotIn("sbl", QCCheck.objects.order_by("-id").first().values)

    def test_own_checks_and_3d_measurements(self):
        ex = lambda n, p: self.assertNotIn("error", engine.execute(n, p, self.ctx))   # noqa: E731
        ex("qcItemAdd", {"stage": "s1", "type": "check", "label": "Pull tab stuck down"})
        ex("qcItemAdd", {"stage": "s1", "type": "fv", "var": "End A height (mm)", "minus": "1", "plus": "1"})
        n = len(qc.items_for("s1"))
        self.filter()
        self.assertEqual(self.keys()[-1:], ["c1"])        # the End A height isn't asked: no end bands
        ex("qcItemName", {"stage": "s1", "i": str(n - 2), "label": "Pull tab stuck down", "only": "tab"})
        self.assertNotIn("c1", self.keys())
        ex("qcItemMove", {"stage": "s1", "i": str(n - 2), "d": "-1"})
        self.assertNotIn("c1", self.keys())               # kept when the list is changed
        self.filter(ui={"c_tab": True, "end_c_on": True})
        self.assertIn("c1", self.keys())
        self.assertIn("f1", self.keys())
        self.assertIn("error", engine.execute("qcItemName", {"stage": "s1", "i": "0", "label": "", "only": "nope"}, self.ctx))
        self.assertIn("filters with pull tab only", " ".join(qc_log()))

    def test_the_setup_page_says_which_filters(self):
        c = Client()
        c.post("/api/hmi/login", '{"pin": "9999"}', content_type="application/json")
        page = c.get("/quality/?tab=checks").content.decode()
        self.assertIn("only filters with side bands", page)
        self.assertIn("With pull tab", page)


def qc_log():
    from hmi.models import AuditLog
    return [str(getattr(a, "what", a)) for a in AuditLog.objects.order_by("-id")[:5]]


class SharedAxis(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)

    def test_every_line_has_the_same_window_whenever_its_log_began(self):
        t = timezone.now()
        w = {"name": "1st", "s": t - timedelta(hours=5), "e": t + timedelta(hours=3), "noShift": False}
        PpmReading.objects.all().delete()
        m = Machine.objects.get(name="Salvatore")
        ShiftRun.objects.filter(line="Salvatore", active=True).update(start=t - timedelta(hours=1))   # its log began later
        PpmReading.objects.create(machine=m, line="Salvatore", t=t - timedelta(hours=4), ppm=120)
        with mock.patch("hmi.engine.machine_window", return_value=w), mock.patch.object(screen, "speed_chart", return_value="") as draw:
            for n in ("Barbara", "Salvatore"):
                screen.line_card(n)
        a, b = (c.kwargs for c in draw.call_args_list)
        self.assertEqual((a["start"], a["end"]), (b["start"], b["end"]))
        self.assertEqual((a["start"], a["end"]), (w["s"], w["e"]))
        self.assertEqual(len(draw.call_args_list[1].args[0]), 1)   # what it did before this log began is on the chart

    def test_different_shifts_and_no_shift(self):
        t = timezone.now()
        h = lambda n: t + timedelta(hours=n)   # noqa: E731
        on = lambda a, b: {"name": "x", "s": h(a), "e": h(b), "noShift": False}   # noqa: E731
        gap = {"name": "No shift", "s": h(-40), "e": h(20), "noShift": True}
        lines = Machine.objects.filter(Machine.kiosk_q(), active=True).count()
        with mock.patch("hmi.engine.machine_window", side_effect=([on(-5, 3), on(-1, 7)] + [gap] * 9)[:lines]):
            self.assertEqual(screen.chart_window(t), (h(-5), h(7)))
        with mock.patch("hmi.engine.machine_window", return_value=gap):
            self.assertEqual(screen.chart_window(t), (h(-8), t))
