import unittest
from pathlib import Path

from pages_group import patch_page


class PagesGroupLink(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.demo = (Path(__file__).resolve().parents[1] / "index.html").read_text()
        cls.origin = "https://student-pilot-3000.app.github.dev"

    def test_enable_visible_on_map_and_in_camera_flow(self):
        html = patch_page(self.demo, self.origin)
        self.assertEqual(html.count(f'href="{self.origin}/atlas"'), 2)
        self.assertEqual(patch_page(html, self.origin), html)
        self.assertEqual(patch_page(html), self.demo)

    def test_link_change_discards_old_destination(self):
        old = "https://old-pilot-3000.app.github.dev"
        html = patch_page(patch_page(self.demo, old), self.origin)
        self.assertNotIn(old, html)

    def test_unrelated_hosts_and_non_https_rejected(self):
        for origin in ("https://example.org", "http://student-pilot-3000.app.github.dev",
                       self.origin + ".example.org", self.origin + "/path"):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                patch_page(self.demo, origin)

    def test_unknown_template_left_alone(self):
        with self.assertRaises(ValueError):
            patch_page("<html></html>", self.origin)
