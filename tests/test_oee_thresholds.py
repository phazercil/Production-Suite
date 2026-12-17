"""Rules › OEE shown green at / OEE shown red below: how OEE is coloured in Reports and on the wall screen."""
from django.core.cache import cache
from django.test import TestCase

from plant.demo import seed_demo
from plant.models import PlantSettings
from reports.engine import oee_level, oee_parts


class OeeThresholds(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)

    def rules(self, **kw):
        st = PlantSettings.load()
        cfg = st.config
        cfg["rules"] = {**cfg["rules"], **kw}
        st.config = cfg
        st.save()
        cache.clear()

    def test_levels(self):
        self.assertEqual([oee_level(v) for v in (80, 75, 60, 55, 54.9, None)], ["ok", "ok", "warn", "warn", "bad", ""])   # the defaults
        self.rules(oeeGood=85, oeeRed=65)
        self.assertEqual([oee_level(v) for v in (85, 70, 64)], ["ok", "warn", "bad"])

    def test_reports_carry_it(self):
        x = {"units": 100, "scrap": 0, "uptime": 50.0, "run": 60, "ppmAvg": 100, "rated": 200}
        p = oee_parts(x)
        self.assertEqual(p["oeeLevel"], oee_level(p["oee"]))
