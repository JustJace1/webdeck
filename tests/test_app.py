"""Whole-app tests: static pages, plugin actions end to end, PI bridge, import.

The deck model itself (multi-deck, folders, multi-actions, CRUD) lives in
test_decks.py; this file covers the app surface around it.
"""

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from webdeck import ws, importer                       # noqa: E402
from webdeck.server import App                         # noqa: E402

FIXTURES = os.path.join(ROOT, "tests", "fixtures", "plugins")


class AppCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.app = App(port=0, config_path=os.path.join(cls.tmp, "p.json"),
                      plugin_dirs=[FIXTURES], quiet=True)
        cls.app.manager.host_port_getter = lambda: cls.app.ws_server.address()[1]
        cls.app.start()
        cls.base = f"http://127.0.0.1:{cls.app.http.server_address[1]}"
        cls.ws_port = cls.app.ws_server.address()[1]

    @classmethod
    def tearDownClass(cls):
        cls.app.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def call(self, path, body=None, method=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(
            self.base + path, data=data,
            method=method or ("POST" if body is not None else "GET"),
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                raw = r.read()
                try:
                    return r.status, json.loads(raw) if raw else {}
                except json.JSONDecodeError:
                    return r.status, raw
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                return exc.code, json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                return exc.code, raw

    def default_deck(self):
        status, decks = self.call("/api/decks")
        self.assertEqual(status, 200)
        return decks[0]

    def put_key(self, spec, index=0, deck_id=None, page=0, path=()):
        deck_id = deck_id or self.default_deck()["id"]
        status, inst = self.call("/api/key", {
            "deck": deck_id, "page": page, "path": list(path),
            "index": index, "spec": spec})
        self.assertEqual(status, 200, inst)
        return inst


class TestPages(AppCase):
    def test_all_three_ui_pages_served(self):
        for path in ("/", "/config", "/" + self.default_deck()["path"]):
            status, body = self.call(path)
            self.assertEqual(status, 200, path)
            self.assertIn(b"webdeck", body)

    def test_configurator_mentions_both_jobs(self):
        _s, body = self.call("/config")
        self.assertIn(b"configurator", body)

    def test_css_served(self):
        status, body = self.call("/static/webdeck.css")
        self.assertEqual(status, 200)
        self.assertIn(b"--accent", body)

    def test_static_whitelist(self):
        status, _ = self.call("/static/../../etc/passwd")
        self.assertIn(status, (403, 404))

    def test_actions_catalogue_has_structural_and_obs(self):
        status, data = self.call("/api/actions")
        ids = {b["id"] for b in data["builtins"]}
        self.assertLessEqual({"button", "back", "label", "obs.record.toggle"}, ids)
        self.assertEqual(len(data["plugins"]), 1)       # the demo fixture

    def test_plugin_assets_served(self):
        status, body = self.call("/plugin-asset/Demo.sdPlugin/icon.svg")
        self.assertEqual(status, 200)
        self.assertIn(b"<svg", body)

    def test_unknown_path_404(self):
        status, body = self.call("/nope-not-a-deck")
        self.assertEqual(status, 404)
        self.assertIn(b"all decks", body)


class TestPluginAction(AppCase):
    def test_add_plugin_key_press_and_image(self):
        inst = self.put_key({"kind": "plugin", "action": "com.webdeck.demo.counter",
                             "plugin": "Demo.sdPlugin"}, index=5)
        client = ws.WSClient(f"ws://127.0.0.1:{self.ws_port}/ui")
        client.state = None
        client.on_message = lambda t: setattr(client, "state", json.loads(t))
        client.connect()
        self.addCleanup(client.close)
        client.send_text(json.dumps({"t": "hello", "deck": self.default_deck()["id"]}))

        deadline = time.time() + 5
        while time.time() < deadline and not client.state:
            time.sleep(0.02)
        self.assertIsNotNone(client.state)

        client.state = None
        client.send_text(json.dumps({"t": "press", "id": inst["id"], "down": True}))
        deadline = time.time() + 6
        while time.time() < deadline:
            st = client.state
            if (st and st["keys"][5] and st["keys"][5]["title"] == "1"
                    and (st["keys"][5]["image"] or "").startswith("data:")):
                break
            time.sleep(0.03)
        self.assertEqual(client.state["keys"][5]["title"], "1")
        self.assertTrue((client.state["keys"][5]["image"] or "")
                        .startswith("data:image/svg+xml"))

    def test_property_inspector_by_instance_id(self):
        inst = self.put_key({"kind": "plugin", "action": "com.webdeck.demo.counter",
                             "plugin": "Demo.sdPlugin"}, index=6)
        status, body = self.call("/pi/" + inst["id"])
        self.assertEqual(status, 200)
        text = body.decode() if isinstance(body, bytes) else str(body)
        self.assertIn("connectElgatoStreamDeckSocket", text)
        self.assertIn("Demo PI", text)

    def test_property_inspector_receives_plugin_messages(self):
        inst = self.put_key({"kind": "plugin", "action": "com.webdeck.demo.counter",
                             "plugin": "Demo.sdPlugin"}, index=7)
        pi = ws.WSClient(f"ws://127.0.0.1:{self.ws_port}/pi")
        got = []
        pi.on_message = got.append
        pi.connect()
        self.addCleanup(pi.close)
        pi.send_json({"event": "registerPropertyInspector", "uuid": inst["id"],
                      "action": "com.webdeck.demo.counter"})

        deadline = time.time() + 3
        while time.time() < deadline and inst["id"] not in self.app.runtime.pis:
            time.sleep(0.02)
        self.assertIn(inst["id"], self.app.runtime.pis)

        self.app.runtime.press(inst["id"], True)
        deadline = time.time() + 6
        while time.time() < deadline and not any("sendToPropertyInspector" in m for m in got):
            time.sleep(0.05)
        pushes = [json.loads(m) for m in got if "sendToPropertyInspector" in m]
        self.assertTrue(pushes, got)
        self.assertGreaterEqual(pushes[0]["payload"]["count"], 1)

    def test_pi_for_unknown_key_is_404(self):
        status, _ = self.call("/pi/nosuchkey")
        self.assertEqual(status, 404)

    def test_pi_for_builtin_is_400(self):
        inst = self.put_key({"kind": "builtin", "action": "label"}, index=9)
        status, _ = self.call("/pi/" + inst["id"])
        self.assertEqual(status, 400)


class TestImportEndpoint(AppCase):
    def test_import_creates_a_deck(self):
        import base64
        payload = {"Name": "Imported Deck", "Pages": [{"Name": "Main", "Actions": {
            "a": {"ActionID": "com.elgato.streamdeck.system.website",
                  "Name": "Site", "Settings": {"url": "https://example.com"},
                  "Coordinates": {"column": 0, "row": 0}}}}]}
        raw = json.dumps(payload).encode()
        status, res = self.call("/api/import", {
            "filename": "Imported.streamDeckProfile",
            "data": base64.b64encode(raw).decode()})
        self.assertEqual(status, 200, res)
        self.assertEqual(res["stats"]["pages"], 1)
        self.assertEqual(res["deck"]["name"], "Imported Deck")
        # the deck is immediately reachable at its path
        again = [d for d in self.call("/api/decks")[1] if d["id"] == res["deck"]["id"]]
        self.assertTrue(again)
        status, _ = self.call(again[0]["url"])
        self.assertEqual(status, 200)

    def test_import_bad_file_reports_error(self):
        import base64
        status, res = self.call("/api/import", {
            "filename": "x.streamDeckProfile",
            "data": base64.b64encode(b"nonsense").decode()})
        self.assertEqual(status, 400)
        self.assertIn("error", res)

    def test_dump_endpoint(self):
        import base64
        payload = {"Name": "D", "Pages": [{"Name": "P", "Actions": {}}]}
        status, res = self.call("/api/import/dump", {
            "data": base64.b64encode(json.dumps(payload).encode()).decode()})
        self.assertEqual(status, 200)
        self.assertIn("members", res)


class TestConfigPersists(AppCase):
    def test_keys_survive_a_reload(self):
        deck = self.default_deck()
        self.put_key({"kind": "builtin", "action": "label",
                      "settings": {"title": "Persisted"}}, index=3, deck_id=deck["id"])
        with open(os.path.join(self.tmp if hasattr(self, "tmp") else ROOT, "p.json")) as fh:
            pass
        rt = self.app.runtime
        rt.load()
        stored = rt.deck(deck["id"])["pages"][0]["keys"][3]
        self.assertEqual(stored["title"], "Persisted")


if __name__ == "__main__":
    unittest.main(verbosity=2)
