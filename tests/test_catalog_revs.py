"""Quality › Filter catalog (features, status, search data) and the 3D library's flags and design revisions."""
import json

from django.core.cache import cache
from django.test import Client, TestCase

from plant.demo import seed_demo
from plant.models import FilterModel3D, FilterRevision
from quality import views as qviews

from .test_filter_viewer import doc


class CatalogAndRevisions(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.c = Client()
        self.c.get("/quality/")
        self.c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")

    def post(self, path, body):
        return self.c.post(path, json.dumps(body), content_type="application/json", HTTP_X_CSRFTOKEN=self.c.cookies["csrftoken"].value)

    def test_design_change_makes_a_revision_with_what_changed(self):
        r = self.post("/api/quality/fv/parts/set", {"id": "AQ1", "data": doc("AQ1"), "flat": {"pleat_count": 28, "media_colour": "white"}}).json()
        self.assertTrue(r["ok"], r)
        x = FilterModel3D.objects.get(pid="AQ1")
        self.assertEqual((x.rev, FilterRevision.objects.filter(model=x).count()), (0, 1))   # added: rev 0
        # a display setting only: no revision
        self.post("/api/quality/fv/parts/set", {"id": "AQ1", "data": doc("AQ1"), "flat": {"pleat_count": 28, "media_colour": "carbon"}})
        self.assertEqual(FilterModel3D.objects.get(pid="AQ1").rev, 0)
        r = self.post("/api/quality/fv/parts/set", {"id": "AQ1", "data": doc("AQ1", pc=30), "flat": {"pleat_count": 30, "media_colour": "carbon"}}).json()
        self.assertEqual(r["rev"]["rev"], 1)
        self.assertEqual(r["rev"]["changes"], ["Pleat count 28 → 30"])
        self.assertTrue(self.post("/api/quality/fv/revisions/note", {"id": r["rev"]["id"], "note": "New drawing rev D"}).json()["ok"])
        revs = self.c.get("/api/quality/fv/revisions?id=AQ1").json()["revs"]
        self.assertEqual([(v["rev"], v["note"]) for v in revs], [(1, "New drawing rev D"), (0, "")])
        self.assertEqual(self.c.get("/api/quality/fv/parts").json()["docs"][0]["meta"]["rev"], 1)

    def test_flag_and_clear(self):
        FilterModel3D.objects.create(pid="AQ2", part="AQ2", data=doc("AQ2"))
        self.assertFalse(self.post("/api/quality/fv/parts/flag", {"id": "AQ2", "on": 1, "note": ""}).json()["ok"])
        r = self.post("/api/quality/fv/parts/flag", {"id": "AQ2", "on": 1, "note": "Pleat height should be 21"}).json()
        self.assertTrue(r["meta"]["flag"])
        self.assertEqual(r["status"], "review")   # flagged: needs review until the flag is cleared
        self.assertEqual([x for x in qviews.catalog()["cat"] if x["id"] == "AQ2"][0]["status"], "review")
        self.assertEqual(FilterModel3D.objects.get(pid="AQ2").flag_note, "Pleat height should be 21")
        r = self.post("/api/quality/fv/parts/flag", {"id": "AQ2", "on": 0}).json()
        self.assertTrue(r["ok"])
        self.assertEqual(r["status"], "complete")
        self.assertFalse(FilterModel3D.objects.get(pid="AQ2").flag)
        anon = Client()
        anon.get("/quality/")
        r = anon.post("/api/quality/fv/parts/flag", json.dumps({"id": "AQ2", "on": 1, "note": "x"}), content_type="application/json",
                      HTTP_X_CSRFTOKEN=anon.cookies["csrftoken"].value)
        self.assertEqual(r.status_code, 403)

    def test_features_and_status(self):
        d = doc("AQ3")
        d["foams"] = [{"where": "all"}]
        d["needs"] = ["P.ph"]
        x = FilterModel3D.objects.create(pid="AQ3", part="AQ3", data=d, flat={"glue_beads": "true", "glue_bead_count": 3, "pull_tab": "1", "side_a_scored": "true"})
        self.assertEqual(qviews.features(x), ["Foam", "Glue beads ×3", "Pull tab", "Scoring"])
        row = [r for r in qviews.catalog()["cat"] if r["id"] == "AQ3"][0]
        self.assertEqual(row["status"], "review")
        self.assertTrue(row["needs"])

    def test_catalog_page(self):
        FilterModel3D.objects.create(pid="AQ4", part="AQ4", data=doc("AQ4"), flag=True, flag_note="Check foam")
        h = self.c.get("/quality/?tab=parts&open=AQ4").content.decode()
        self.assertIn('id="fc-data"', h)
        self.assertIn("Check foam", h)
        self.assertIn('data-open="AQ4"', h)
        self.assertIn("quality/catalog.js", h)
        self.assertNotIn("What QC checks use", h)   # no second table: everything about a filter is on the filter
        self.assertIn("Parts with no 3D design yet", h)   # (the demo's parts have no filter in the catalog)

    def test_search_suggestions(self):
        """What the search box suggests as you type: the sizes catalog.js understands (with their range) and words."""
        import re
        FilterModel3D.objects.create(pid="AQ4", part="AQ4", data=doc("AQ4"), flag=True, flag_note="Check foam")
        h = qviews.catalog()["catHints"]
        keys = {k["k"]: k for k in h["keys"]}
        self.assertEqual(list(keys), ["pleats", "ph", "length", "width", "height", "sb", "rev"])
        js = open("static/quality/catalog.js").read()
        known = re.search(r"var KEYS = \{(.*?)\};", js, re.S).group(1)
        for k in keys:   # every suggested key is one the search understands
            self.assertRegex(known, rf"\b{k}: ")
        rows = qviews.catalog()["cat"]
        pl = [r["pleats"] for r in rows if r["pleats"] is not None]
        self.assertEqual((keys["pleats"]["min"], keys["pleats"]["max"]), (min(pl), max(pl)))
        words = {(w["kind"], w["t"]) for w in h["words"]}
        self.assertIn(("Has a flag", "flagged"), words)
        self.assertIn(("Part", "AQ4"), words)
        self.assertFalse([t for k, t in words if "×" in t])   # a feature's count (Glue beads ×3) isn't part of the word
        page = self.c.get("/quality/?tab=parts").content.decode()
        self.assertIn('id="fc-hints"', page)
        self.assertIn('aria-controls="fc-sug"', page)
