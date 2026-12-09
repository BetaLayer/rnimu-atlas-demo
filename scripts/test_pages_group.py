import unittest
from pathlib import Path

from pages_group import CARD, LEGACY_FOOTER, patch_page


class PagesGroupLink(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.demo = (Path(__file__).resolve().parents[1] / "index.html").read_text()
        cls.origin = "https://student-pilot-3000.app.github.dev"

    def test_codespace_link_preserves_public_upload_and_profile(self):
        html = patch_page(self.demo, self.origin)
        self.assertEqual(html.count(f'href="{self.origin}/atlas"'), 1)
        for intent in ("upload", "profile"):
            target = f'href="https://rnimu-photo-atlas-421.afootpause3.chatgpt.site/atlas?view={intent}"'
            self.assertGreater(self.demo.count(target), 0)
            self.assertEqual(self.demo.count(target), html.count(target))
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

    def test_can_update_and_remove_links_on_legacy_demo(self):
        old = "<main>" + LEGACY_FOOTER + CARD + "</main>"
        linked = patch_page(old, self.origin)
        self.assertEqual(linked.count(f'href="{self.origin}/atlas"'), 2)
        self.assertEqual(patch_page(linked, self.origin), linked)
        self.assertEqual(patch_page(linked), old)
