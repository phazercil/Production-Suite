"""The Labor Budget page is one generated HTML file with its script inline (labor/build.py, labor/suite_patches.py).
`node --check` in CI only sees .js files, so a patch that breaks the page's script went unnoticed once: this parses
every inline script of the page as it is served."""
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from django.test import TestCase

from plant.demo import seed_demo

from .test_labor_sync import lead


class LaborPageScripts(TestCase):
    def test_every_inline_script_of_the_served_page_parses(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node isn't installed here (CI has it)")
        seed_demo(reset=True)
        html = lead().get("/labor/").content.decode()
        scripts = [(m.group(1), m.group(2)) for m in re.finditer(r"<script([^>]*)>(.*?)</script>", html, re.S)
                   if "src=" not in m.group(1) and "json" not in m.group(1) and m.group(2).strip()]
        self.assertTrue(scripts, "the page has its script inline")
        with tempfile.TemporaryDirectory() as d:
            for i, (attrs, body) in enumerate(scripts):
                f = Path(d) / f"s{i}.{'mjs' if 'module' in attrs else 'js'}"
                f.write_text(body)
                r = subprocess.run([node, "--check", str(f)], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, f"inline script {i} of the Labor Budget page doesn't parse: {r.stderr.strip()[-300:]}")
