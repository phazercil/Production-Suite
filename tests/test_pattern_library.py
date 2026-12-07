"""The pattern library (/patterns/, a development tool): every pattern in templates/patterns renders from its sample
data, and the library is off when the package isn't installed (the plant servers)."""
import unittest
from pathlib import Path

from django.conf import settings
from django.test import TestCase

try:
    import pattern_library  # noqa: F401
    HAVE = True
except ImportError:
    HAVE = False

PATTERNS = sorted(p.relative_to(Path(settings.BASE_DIR) / "templates").as_posix()
                  for p in (Path(settings.BASE_DIR) / "templates" / "patterns").rglob("*.html") if p.name != "base.html")


class Library(TestCase):
    def test_off_without_the_package(self):
        self.assertEqual(settings.PATTERN_LIBRARY_ON, HAVE and settings.PATTERN_LIBRARY_ON)
        if not HAVE:
            self.assertNotIn("pattern_library", settings.INSTALLED_APPS)
            self.assertEqual(self.client.get("/patterns/").status_code, 404)

    @unittest.skipUnless(HAVE, "django-pattern-library isn't installed (pip install -r requirements-dev.txt)")
    def test_every_pattern_renders(self):
        self.assertGreaterEqual(len(PATTERNS), 9)
        self.assertEqual(self.client.get("/patterns/").status_code, 200)
        for name in PATTERNS:
            with self.subTest(name):
                r = self.client.get(f"/patterns/render-pattern/{name}")
                self.assertEqual(r.status_code, 200, name)
                self.assertNotIn("{{", r.content.decode(), name)
