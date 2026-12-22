"""Icons: MDI names instead of emoji, the font, and the picker's list."""

import os
import shutil
import sys
import tempfile
import unittest
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from webdeck import icons                            # noqa: E402
from webdeck.server import App                       # noqa: E402


class TestNames(unittest.TestCase):
    def test_names_are_the_bundled_font(self):
        names = icons.names()
        self.assertGreater(len(names), 7000)         # 7,448 in 7.4.47
        for expected in ("play", "stop", "record", "folder-outline", "clock-outline"):
            self.assertIn(expected, names)

    def test_every_spelling_people_type(self):
        for written in ("play", "mdi-play", "mdi:play", "MDI:play", "  mdi play  "):
            self.assertEqual(icons.normalize(written), "play", written)

    def test_an_emoji_is_not_an_icon(self):
        # old decks keep working: an emoji stays text, it isn't a name
        self.assertEqual(icons.normalize("📁"), "")
        self.assertEqual(icons.normalize("REC"), "")

    def test_a_typo_is_not_an_icon(self):
        # better to draw nothing than an invisible box
        self.assertEqual(icons.normalize("mdi-not-a-real-icon"), "")
        self.assertEqual(icons.normalize("play "), "play")
        self.assertEqual(icons.normalize(None), "")
        self.assertEqual(icons.normalize(""), "")

    def test_css_tag(self):
        self.assertEqual(icons.css_tag("mdi:play"), '<i class="mdi mdi-play"></i>')
        self.assertEqual(icons.css_tag("📁"), "")


class TestOnKeys(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.app = App(port=0, config_path=os.path.join(cls.tmp, "p.json"), quiet=True)
        cls.app.manager.host_port_getter = lambda: cls.app.ws_server.address()[1]
        cls.app.start()
        server = cls.app.http  # type: ignore[assignment]
        cls.base = f"http://127.0.0.1:{server.server_address[1]}"
        cls.deck = cls.app.runtime.decks()[0]["id"]

    @classmethod
    def tearDownClass(cls):
        cls.app.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=10) as fh:
            return fh.status, fh.headers, fh.read()

    def test_a_builtin_draws_its_action_icon(self):
        inst = self.app.runtime.set_key(self.deck, 0, [], 0,
                                       {"kind": "builtin", "action": "obs.record.toggle"})
        view = self.app.runtime.key_view(inst, 0)
        self.assertEqual(view["icon"], "mdi-record-circle-outline")
        self.assertEqual(view["mdi"], "record-circle-outline")

    def test_a_key_can_override_its_icon(self):
        inst = self.app.runtime.set_key(self.deck, 0, [], 1,
                                       {"kind": "builtin", "action": "obs.scene.set",
                                        "icon": "mdi:movie-open"})
        view = self.app.runtime.key_view(inst, 1)
        self.assertEqual(view["mdi"], "movie-open")

    def test_reset_goes_back_to_the_action_icon(self):
        inst = self.app.runtime.set_key(self.deck, 0, [], 2,
                                       {"kind": "builtin", "action": "obs.stream.start"})
        self.app.runtime.set_key_icon(self.deck, 0, [], 2, "mdi:broadcast")
        self.assertEqual(self.app.runtime.key_view(inst, 2)["mdi"], "broadcast")
        self.app.runtime.set_key_icon(self.deck, 0, [], 2, "")
        self.assertEqual(self.app.runtime.key_view(inst, 2)["mdi"], "play")

    def test_an_emoji_still_renders_as_text(self):
        inst = self.app.runtime.set_key(self.deck, 0, [], 3,
                                       {"kind": "builtin", "action": "label",
                                        "settings": {"title": "x"}, "icon": "🎤"})
        view = self.app.runtime.key_view(inst, 3)
        self.assertEqual(view["icon"], "🎤")
        self.assertEqual(view["mdi"], "")            # nothing for the font to draw

    def test_the_font_is_served(self):
        status, headers, body = self.get("/static/mdi/materialdesignicons.min.css")
        self.assertEqual(status, 200)
        self.assertIn("mdi-play", body.decode())
        status, headers, body = self.get(
            "/static/mdi/fonts/materialdesignicons-webfont.woff2")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Type"), "font/woff2")
        self.assertTrue(body.startswith(b"wOF2"))
        self.assertGreater(len(body), 100000)

    def test_nothing_else_in_the_icon_folder(self):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.get("/static/mdi/../server.py")
        self.assertEqual(caught.exception.code, 404)

    def test_the_picker_can_list_and_filter(self):
        import json
        status, _headers, body = self.get("/api/icons")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertGreater(data["count"], 7000)
        status, _headers, body = self.get("/api/icons?q=camera")
        names = json.loads(body)["names"]
        self.assertTrue(names)
        self.assertTrue(all("camera" in n for n in names))
        self.assertIn("camera-outline", names)


if __name__ == "__main__":
    unittest.main()
