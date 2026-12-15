"""Admin › Machine parameters: each machine's own settings for its operators (target, limits, unit; numbers or
formulas on the filter's data), shown on its kiosk and used in work instructions as [Machine · Name] /
{Machine · Name}, worked out for the machine the instruction is shown on."""
import json

from django.core.cache import cache
from django.test import Client, TestCase

from hmi import engine
from hmi.machineparams import for_screen, params_of
from instructions.formula import fill_text, on_machine, resolve_params, values_for, variables
from plant.demo import seed_demo
from plant.models import Person


class MachineParams(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.admin = engine.Ctx(user=Person.objects.get(pin="9999"))

    def save(self, machine, rows):
        return engine.execute("machineParamsSave", {"machine": machine, "rows": rows}, self.admin)

    def test_save_check_and_show(self):
        r = self.save("Barbara", [{"name": "Glue temperature", "target": "350", "min": "340", "max": "360", "unit": "°F", "desc": "Hot melt tank"},
                                  {"name": ""}])
        self.assertTrue(r["ok"], r)
        self.assertEqual([p["name"] for p in params_of("Barbara")], ["Glue temperature"])
        self.assertEqual(params_of("Salvatore"), [])
        self.assertFalse(self.save("Barbara", [{"name": "A", "target": "5", "min": "6"}])["ok"])          # target below the minimum
        self.assertFalse(self.save("Barbara", [{"name": "A"}, {"name": "a"}])["ok"])                      # same name twice
        self.assertFalse(engine.execute("machineParamsSave", {"machine": "Barbara", "rows": []}, engine.Ctx(user=Person.objects.get(pin="1111")))["ok"])
        p = for_screen("Barbara", "")[0]
        self.assertEqual((p["target"], p["min"], p["max"], p["unit"]), ("350", "340", "360", "°F"))

    def test_in_work_instructions(self):
        self.save("Barbara", [{"name": "Glue temperature", "target": "350", "unit": "°F"}])
        self.save("Salvatore", [{"name": "Glue temperature", "target": "330", "unit": "°F"}])
        self.assertIn("Machine · Glue temperature", [v["name"] for v in variables()])
        params = [{"name": "Tank", "target": "[Machine · Glue temperature] + 10"}]
        with on_machine("Barbara"):
            self.assertEqual(resolve_params(params, "")[0]["target"], "360")
            self.assertEqual(values_for("")["machine · glue temperature"], 350)
        with on_machine("Salvatore"):
            self.assertEqual(resolve_params(params, "")[0]["target"], "340")
        self.assertTrue(resolve_params(params, "")[0]["missing"])                     # no machine: not known, never guessed
        from instructions.formula import fill_steps
        with on_machine("Salvatore"):
            steps, _ = fill_steps([{"id": "a", "text": "Set the tank to {Machine · Glue temperature}"}], [], "")
        self.assertEqual(steps[0]["text"], "Set the tank to 330 °F")

    def test_admin_tab_and_kiosk(self):
        self.save("Barbara", [{"name": "Glue temperature", "target": "350", "unit": "°F", "desc": "Hot melt tank"}])
        a = Client(HTTP_HX_REQUEST="true")
        a.post("/kiosk/do/login", {"pin": "9999"})
        r = a.get("/kiosk/v/admin?tab=machineparams").content.decode()
        self.assertIn("Machine parameters", r)
        self.assertIn('value="Glue temperature"', r)
        r = a.post("/kiosk/do/machineParamsSave", {"machine": "Barbara", "name": ["Glue temperature", "Line speed"], "target": ["350", "300"],
                                                   "min": ["", ""], "max": ["", ""], "unit": ["°F", "P/m"], "desc": ["", ""]})
        self.assertEqual([p["name"] for p in params_of("Barbara")], ["Glue temperature", "Line speed"])
        k = Client(HTTP_HX_REQUEST="true")
        k.post("/kiosk/do/station", {"line": "Barbara"})
        page = k.get("/kiosk/v/controls").content.decode()
        self.assertIn("Machine parameters · Barbara", page)
        self.assertIn("350 °F", page)


class LiveValues(TestCase):
    """A parameter's actual value, wired in Admin › Connector builder (one input per parameter on the machine's box),
    shown beside the target, marked when it's outside the limits."""
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        engine.execute("machineParamsSave", {"machine": "Barbara", "rows": [
            {"name": "Glue temperature", "target": "350", "min": "340", "max": "360", "unit": "°F"}]}, engine.Ctx(user=Person.objects.get(pin="9999")))

    def test_input_per_parameter_and_value_on_screen(self):
        from hmi import connector, machinedata
        from plant.models import Machine
        box = next(g for g in connector.groups() if g["title"] == "Barbara")
        self.assertIn(("mp:glue_temperature", "Parameter: Glue temperature"), [(s["k"], s["label"]) for s in box["slots"]])
        self.assertIn("mp:glue_temperature", box["filterable"])
        self.assertEqual(connector.clean_slot_where({"mp:glue_temperature": [{"col": "tag", "val": "BARB_glue"}]}),
                         {"mp:glue_temperature": [{"col": "tag", "val": "BARB_glue"}]})
        m = Machine.objects.get(name="Barbara")
        Machine.objects.filter(pk=m.pk).update(feed_type="db", feed_ppm_field="ppm", feed_src={"fields": {"mp:glue_temperature": "value"}})
        self.assertEqual(machinedata.slot_fields(Machine.objects.get(pk=m.pk))["mp:glue_temperature"], "value")
        p = for_screen("Barbara", "", {"mp:glue_temperature": 365.0})[0]
        self.assertEqual((p["actual"], p["off"]), ("365", "high"))
        self.assertEqual(for_screen("Barbara", "", {"mp:glue_temperature": "350"})[0]["off"], "")
        self.assertIsNone(for_screen("Barbara", "", {})[0]["actual"])
