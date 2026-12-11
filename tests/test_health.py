"""Server health on Admin › Overview."""
from django.test import TestCase


class ServerErrorsCardTests(TestCase):
    """Admin › Overview: '4 Errors!' and a Clear button."""
    def test_clear_and_wording(self):
        import time

        from django.core.cache import cache
        from django.test import Client

        from hmi import engine
        from plant.demo import seed_demo
        from plant.health import KEY
        from plant.models import Person
        seed_demo(reset=True)
        cache.delete(KEY)
        cache.set(KEY, [{"t": time.time(), "level": "ERROR", "msg": f"something broke {i}"} for i in range(4)])
        c = Client(HTTP_HX_REQUEST="true")
        c.post("/kiosk/do/login", {"pin": "9999"})
        r = c.get("/kiosk/v/admin?tab=overview")
        self.assertContains(r, "4 Errors!")
        self.assertContains(r, '"c": "errorsClear"')
        r = engine.execute("errorsClear", {}, engine.Ctx(user=Person.objects.filter(role="admin").first()))
        self.assertTrue(r["ok"], r)
        self.assertEqual(cache.get(KEY), [])
        self.assertFalse(engine.execute("errorsClear", {}, engine.Ctx(user=Person.objects.get(name="J. Ortiz")))["ok"])
