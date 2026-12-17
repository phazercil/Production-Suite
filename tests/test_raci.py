"""Supervisor › RACI (supervisor/raci.py): tasks down the side, roles across; one A and at least one R a task."""
import json

from django.core.cache import cache
from django.test import Client, TestCase

from hmi import engine
from plant.demo import seed_demo
from plant.models import Person
from supervisor import raci


class Raci(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.admin = engine.Ctx(user=Person.objects.get(pin="9999"))

    def save(self, tasks, roles=("Operator", "Shift lead", "Maintenance"), ctx=None):
        return engine.execute("raciSave", {"roles": list(roles), "tasks": tasks}, ctx or self.admin)

    def test_rules(self):
        self.assertEqual(raci.get()["roles"], ["Operator", "Maintenance", "Shift lead", "Admin"])   # the suite's roles to start
        ok = {"area": "Production", "task": "Changeover", "cells": {"Operator": "R", "Shift lead": "A", "Maintenance": "C"}}
        self.assertTrue(self.save([ok, {"task": ""}])["ok"])   # a blank row is dropped
        self.assertEqual(raci.get()["tasks"], [ok])
        self.assertIn("2 roles are Accountable", self.save([{"task": "PM", "cells": {"Operator": "A", "Maintenance": "A/R"}}])["error"])
        self.assertIn("no one is Responsible", self.save([{"task": "PM", "cells": {"Maintenance": "A"}}])["error"])
        self.assertTrue(self.save([{"task": "PM", "cells": {"Maintenance": "A/R", "Operator": "I"}}])["ok"])
        self.assertIn("use R, A", self.save([{"task": "PM", "cells": {"Maintenance": "X"}}])["error"])
        self.assertFalse(self.save([ok], ctx=engine.Ctx(user=Person.objects.get(pin="1111")))["ok"])   # an operator can't change it

    def test_page(self):
        c = Client()
        c.post("/api/hmi/login", json.dumps({"pin": "9999"}), content_type="application/json")
        page = c.get("/supervisor/raci/").content.decode()
        self.assertIn("Each task needs exactly one A", page)
        post = {"n": "2", "roles": "Operator, Shift lead", "task_0": "Changeover", "area_0": "Production", "c_0_0": "R", "c_0_1": "A",
                "task_1": "", "c_1_0": "", "c_1_1": ""}
        r = c.post("/supervisor/raci/", post)
        self.assertEqual(r.status_code, 200)   # not saved: the page's columns were the 4 starting roles, so 2 roles now map by name
        r = c.post("/supervisor/raci/", {**post, "roles": "Operator, Maintenance, Shift lead, Admin", "c_0_2": "A", "c_0_1": ""})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(raci.get()["tasks"][0]["cells"], {"Operator": "R", "Shift lead": "A"})
        r = c.post("/supervisor/raci/", {**post, "n": "1", "roles": "Operator, Maintenance, Lead, Admin", "c_0_2": "A", "c_0_1": ""})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(raci.get()["tasks"][0]["cells"], {"Operator": "R", "Lead": "A"})   # renamed in place: the column keeps its letters
        self.assertIn("RACI", c.get("/supervisor/").content.decode())
