"""The engine's commands live in hmi/commands/: every module there is loaded with the engine, so its commands are registered."""
import sys
from pathlib import Path

from django.test import SimpleTestCase

from hmi import engine


class CommandModulesTests(SimpleTestCase):
    def test_every_command_module_is_loaded(self):
        for f in sorted((Path(engine.__file__).parent / "commands").glob("*.py")):
            if f.stem != "__init__":
                self.assertIn(f"hmi.commands.{f.stem}", sys.modules, f"hmi/engine.py doesn't import hmi/commands/{f.stem}.py")

    def test_core_commands_are_registered(self):
        for name in ("startShift", "coEnd", "moClose", "qcSave", "partsSave", "importMOs", "lineSet", "shiftAdd",
                     "settingSet", "connSave", "srcSave", "listDel"):
            self.assertIn(name, engine.CMD)
