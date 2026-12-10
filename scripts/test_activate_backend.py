from pathlib import Path
import tempfile
import unittest

from activate_backend import ASSETS, GROUP_SLOT, GROUP_START, GROUP_END, ROOT, TEMPLATE_ORIGIN, canonical_origin, render


class IndependentDeployment(unittest.TestCase):
    def test_owner_supplies_one_https_origin(self):
        self.assertEqual(canonical_origin("https://atlas.example.org:443/"), "https://atlas.example.org")
        self.assertEqual(canonical_origin("https://my-test-3000.app.github.dev/"), "https://my-test-3000.app.github.dev")
        for value in ("https://atlas.a.chatgpt.site","https://chatgpt.com","https://chatgpt.com.",
                      "http://atlas.example.org","https://atlas.example.org/upload","https://user@atlas.example.org",
                      "https://atlas.example.org/#secret", "https://localhost"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                canonical_origin(value)

    def test_switch_atomically_stages_config_scripts_and_csp(self):
        with tempfile.TemporaryDirectory() as work:
            dest = Path(work)
            old_group = GROUP_START + '<a href="https://group.example/atlas">Группа</a>' + GROUP_END
            (dest / "index.html").write_text(GROUP_SLOT + old_group)
            origin = "https://owner-3000.app.github.dev"
            render(ROOT, dest, origin)
            self.assertEqual(sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()),
                             sorted((*ASSETS, "backend-config.json")))
            self.assertIn(GROUP_SLOT + old_group, (dest / "index.html").read_text())
            self.assertIn(origin, (dest / "backend-config.json").read_text())
            expected = "connect-src 'self' " + origin + ";"
            for name in ("auth/start.html","auth/callback.html"):
                html = (dest / name).read_text()
                self.assertIn(expected, html)
                self.assertNotIn(TEMPLATE_ORIGIN, html)
            render(ROOT, dest, origin)
            self.assertEqual((dest / "index.html").read_text().count(GROUP_START),1)
