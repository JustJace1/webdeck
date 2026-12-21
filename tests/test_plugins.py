"""Plugin host tests — spawns a real Node .sdPlugin fixture and talks to it.

Skipped when Node is not installed (the fixture plugin is JavaScript).
"""

import json
import os
import shutil
import sys
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from webdeck import ws                                        # noqa: E402
from webdeck import plugins                                  # noqa: E402
from webdeck.plugins import PluginError, PluginManager, discover   # noqa: E402

FIXTURES = os.path.join(ROOT, "tests", "fixtures", "plugins")

needs_node = unittest.skipUnless(shutil.which("node"), "node not installed")


class TestManifest(unittest.TestCase):
    def test_discover_and_parse(self):
        plugins = discover([FIXTURES])
        self.assertEqual(len(plugins), 1)
        p = plugins[0]
        self.assertEqual(p.id, "Demo.sdPlugin")
        self.assertEqual(p.name, "Demo Fixture")
        self.assertEqual(p.version, "1.2.3")
        self.assertEqual(p.sdk, 2)
        self.assertEqual(len(p.actions), 2)
        act = p.action("com.webdeck.demo.counter")
        self.assertIsNotNone(act)
        self.assertEqual(act.name, "Counter")
        self.assertTrue(act.pi_path.endswith("pi.html"))
        self.assertFalse(p.action("com.webdeck.demo.hidden").visible)

    def test_action_json_for_ui(self):
        p = discover([FIXTURES])[0]
        js = p.action("com.webdeck.demo.counter").to_json()
        self.assertEqual(js["kind"], "plugin")
        self.assertEqual(js["plugin"], "Demo.sdPlugin")
        self.assertTrue(js["icon"].startswith("/plugin-asset/Demo.sdPlugin/"))

    def test_missing_manifest_is_an_error(self):
        p = discover([FIXTURES])[0]
        from webdeck.plugins import Plugin
        with self.assertRaises(PluginError):
            Plugin(os.path.join(FIXTURES, "Demo.sdPlugin", "nope"))


ENCODINGS = os.path.join(ROOT, "tests", "fixtures", "encodings")


class TestManifestEncodings(unittest.TestCase):
    """Regression: a non-UTF-8 manifest used to abort discovery entirely.

    Found in the wild on macOS — a plugin shipping its manifest.json in cp1251
    crashed `webdeck run` with UnicodeDecodeError before the UI ever started.
    """

    def test_non_utf8_manifest_is_read(self):
        found = {p.id: p for p in discover([ENCODINGS])}
        self.assertIn("Cyrillic.sdPlugin", found)
        p = found["Cyrillic.sdPlugin"]
        self.assertEqual(p.encoding, "cp1251")
        self.assertEqual(p.name, "Плагин Яндекс")
        self.assertEqual(p.action("com.test.cyr.button").name, "Кнопка")

    def test_utf8_bom_manifest_is_read(self):
        found = {p.id: p for p in discover([ENCODINGS])}
        self.assertIn("Bom.sdPlugin", found)
        self.assertEqual(found["Bom.sdPlugin"].name, "Bom Plugin")
        self.assertEqual(found["Bom.sdPlugin"].encoding, "utf-8-sig")

    def test_broken_manifest_is_skipped_not_fatal(self):
        found = discover([ENCODINGS])
        ids = {p.id for p in found}
        self.assertEqual(len(found), 2, ids)
        self.assertNotIn("Broken.sdPlugin", ids)
        problems = {p["name"] for p in plugins.PROBLEMS}
        self.assertIn("Broken.sdPlugin", problems)

    def test_good_plugins_still_load_alongside_bad(self):
        found = {p.id for p in discover([ENCODINGS, FIXTURES])}
        self.assertEqual(found, {"Cyrillic.sdPlugin", "Bom.sdPlugin", "Demo.sdPlugin"})

    def test_read_manifest_reports_real_error(self):
        from webdeck.plugins import read_manifest
        with self.assertRaises(PluginError) as ctx:
            read_manifest(os.path.join(ENCODINGS, "Broken.sdPlugin", "manifest.json"))
        self.assertIn("manifest.json", str(ctx.exception))

    def test_missing_manifest_is_recorded(self):
        import tempfile
        tmp = tempfile.mkdtemp()
        os.makedirs(os.path.join(tmp, "Empty.sdPlugin"))
        found = discover([tmp])
        self.assertEqual(found, [])
        self.assertEqual(len(plugins.PROBLEMS), 1)
        self.assertIn("no manifest.json", plugins.PROBLEMS[0]["error"])


MORE = os.path.join(ROOT, "tests", "fixtures", "encodings_more")


class TestBrokenManifests(unittest.TestCase):
    """Manifests that are empty, a directory, or UTF-16/32 must not be fatal.

    Reported from a real Mac: the OBS and PTZOptics bundles in the Stream Deck
    plugin folder failed with "Expecting value: line 1 column 1 (char 0)".
    """

    def test_utf16_manifest_is_read(self):
        found = {p.id: p for p in discover([MORE])}
        self.assertIn("Utf16.sdPlugin", found)
        p = found["Utf16.sdPlugin"]
        self.assertIn(p.encoding, ("utf-16", "utf-16-le", "utf-16-be"))
        self.assertEqual(p.name, "UTF-16 Plugin")
        self.assertEqual(p.action("com.test.utf16.one").name, "Ünïcode")

    def test_utf32_manifest_is_read(self):
        found = {p.id: p for p in discover([MORE])}
        self.assertIn("Utf32.sdPlugin", found)
        self.assertEqual(found["Utf32.sdPlugin"].name, "UTF32")

    def test_empty_manifest_says_so(self):
        discover([MORE])
        err = next(x["error"] for x in plugins.PROBLEMS if x["name"] == "Empty.sdPlugin")
        self.assertIn("empty (0 bytes)", err)

    def test_manifest_that_is_a_directory(self):
        discover([MORE])
        err = next(x["error"] for x in plugins.PROBLEMS
                   if x["name"] == "DirManifest.sdPlugin")
        self.assertIn("is a directory", err)

    def test_error_includes_bytes_preview(self):
        import tempfile
        tmp = tempfile.mkdtemp()
        os.makedirs(os.path.join(tmp, "Bad.sdPlugin"))
        with open(os.path.join(tmp, "Bad.sdPlugin", "manifest.json"), "wb") as fh:
            fh.write(b"\x00\x01\x02not json")
        discover([tmp])
        err = next(x["error"] for x in plugins.PROBLEMS if x["name"] == "Bad.sdPlugin")
        self.assertIn("first bytes:", err)

    def test_good_plugins_untouched(self):
        found = {p.id for p in discover([MORE, FIXTURES])}
        self.assertIn("Demo.sdPlugin", found)
        self.assertIn("Utf16.sdPlugin", found)


class TestElgatoContainer(unittest.TestCase):
    """manifest.json is not always JSON.

    Marketplace plugins ship an "ELGATO"-magic binary container; two of them on
    the user's Mac failed with "Expecting value: line 1 column 1 (char 0)".
    """

    MANIFEST = {"SDKVersion": 2, "Name": "Container Plugin", "Version": "3.1.0",
                "CodePath": "plugin.js",
                "Actions": [{"Name": "One", "UUID": "com.test.container.one",
                             "States": [{}]}]}

    def build(self, payload_bytes, version=1, extra=b"\x00" * 8):
        import struct
        body = json.dumps(self.MANIFEST).encode()
        if payload_bytes is None:
            payload = body
        else:
            payload = payload_bytes(body)
        return (b"ELGATO" + struct.pack("<H", version)
                + struct.pack("<Q", len(payload)) + extra + payload)

    def test_plain_json_payload(self):
        raw = self.build(None)
        data, label = plugins.decode_container(raw)
        self.assertEqual(data["Name"], "Container Plugin")
        self.assertTrue(label.startswith("elgato-json"))

    def test_zlib_payload(self):
        import zlib
        raw = self.build(lambda b: zlib.compress(b))
        data, label = plugins.decode_container(raw)
        self.assertEqual(data["Name"], "Container Plugin")
        self.assertEqual(label, "elgato-zlib")

    def test_gzip_payload(self):
        import gzip
        raw = self.build(lambda b: gzip.compress(b))
        data, _label = plugins.decode_container(raw)
        self.assertEqual(data["Name"], "Container Plugin")

    def test_unreadable_container_is_explained(self):
        raw = b"ELGATO" + b"\x01\x00" + b"\x99" * 200
        self.assertIsNone(plugins.decode_container(raw))
        with self.assertRaises(plugins.PluginError) as ctx:
            plugins.read_manifest(self._write(raw))
        self.assertIn("ELGATO", str(ctx.exception))
        self.assertIn("manifest.webdeck.json", str(ctx.exception))

    def test_real_headers_from_the_report(self):
        """The exact first bytes reported from the Mac."""
        head = bytes.fromhex(
            "454c4741544f0100d0da0000000000004001000000000000")
        self.assertEqual(len(head), 24)
        self.assertTrue(head.startswith(plugins.CONTAINER_MAGIC))

    def _write(self, raw, name="manifest.json"):
        import tempfile
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, name)
        with open(path, "wb") as fh:
            fh.write(raw)
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, True))
        return path

    def test_sidecar_manifest_wins(self):
        import tempfile
        tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, True))
        bundle = os.path.join(tmp, "Bin.sdPlugin")
        os.makedirs(bundle)
        with open(os.path.join(bundle, "manifest.json"), "wb") as fh:
            fh.write(b"ELGATO" + b"\x01\x00" + b"\xff" * 64)
        with open(os.path.join(bundle, "manifest.webdeck.json"), "w") as fh:
            json.dump(self.MANIFEST, fh)
        found = {p.id: p for p in discover([tmp])}
        self.assertIn("Bin.sdPlugin", found)
        p = found["Bin.sdPlugin"]
        self.assertEqual(p.name, "Container Plugin")
        self.assertIn("sidecar", p.encoding)

    def test_extract_manifest_writes_sidecar(self):
        import tempfile
        tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, True))
        bundle = os.path.join(tmp, "C.sdPlugin")
        os.makedirs(bundle)
        with open(os.path.join(bundle, "manifest.json"), "wb") as fh:
            fh.write(self.build(None))
        data, msg = plugins.extract_manifest(bundle, write=True)
        self.assertEqual(data["Name"], "Container Plugin")
        self.assertIn("wrote", msg)
        self.assertTrue(os.path.exists(os.path.join(bundle, "manifest.webdeck.json")))
        # and now discovery succeeds
        found = {p.id for p in discover([tmp])}
        self.assertIn("C.sdPlugin", found)


class TestInstallerArchive(unittest.TestCase):
    """A .streamDeckPlugin installer is a zip with the plain JSON manifest."""

    MANIFEST = TestElgatoContainer.MANIFEST

    def make_installer(self, tmp, name="com.test.plugin.streamDeckPlugin"):
        import zipfile
        path = os.path.join(tmp, name)
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("com.test.plugin.sdPlugin/manifest.json",
                        json.dumps(self.MANIFEST))
            zf.writestr("com.test.plugin.sdPlugin/plugin.js", "// code")
        return path

    def test_reads_manifest_from_installer(self):
        import tempfile
        tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, True))
        path = self.make_installer(tmp)
        data, message = plugins.extract_manifest(path)
        self.assertEqual(data["Name"], "Container Plugin")
        self.assertIn("archive member", message)

    def test_sidecar_written_into_bundle_then_loaded(self):
        import tempfile
        tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, True))
        installer = self.make_installer(tmp)
        bundle = os.path.join(tmp, "Installed.sdPlugin")
        os.makedirs(bundle)
        with open(os.path.join(bundle, "manifest.json"), "wb") as fh:
            fh.write(b"ELGATO" + b"\x01\x00" + b"\xfe" * 80)

        data, message = plugins.extract_manifest(installer, write=True, into=bundle)
        self.assertIn("wrote", message)
        self.assertTrue(os.path.exists(os.path.join(bundle, "manifest.webdeck.json")))

        found = {p.id: p for p in discover([tmp])}
        self.assertIn("Installed.sdPlugin", found)
        self.assertEqual(found["Installed.sdPlugin"].name, "Container Plugin")

    def test_installer_without_manifest(self):
        import tempfile
        import zipfile
        tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, True))
        path = os.path.join(tmp, "empty.streamDeckPlugin")
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("readme.txt", "nothing here")
        data, message = plugins.extract_manifest(path)
        self.assertIsNone(data)
        self.assertIn("no JSON manifest", message)


@needs_node
class TestPluginRuntime(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.server = ws.WSServer("127.0.0.1", 0, on_connection=lambda c: threading.Thread(
            target=self._serve_plugin, args=(c,), daemon=True).start())
        self.port = self.server.address()[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self._shutdown)

        self.manager = self._make_manager()
        self.addCleanup(self.manager.stop_all)

    def _make_manager(self):
        mgr = PluginManager(lambda: self.port, extra_dirs=[FIXTURES])
        return mgr

    def _serve_plugin(self, conn):
        conn.meta["kind"] = "unknown"
        conn.serve(self._on_msg, self._on_close)

    def _on_msg(self, conn, text):
        self.manager._on_message(conn, text)

    def _on_close(self, conn):
        self.manager._on_close(conn)

    def _shutdown(self):
        self.manager.stop_all()
        self.server.shutdown()
        self.server.server_close()

    def test_plugin_registers(self):
        sess = self.manager.session("Demo.sdPlugin")
        self.assertTrue(sess.connected.is_set())
        self.assertTrue(sess.alive())
        self.assertIsNotNone(sess.conn)

    def test_key_down_produces_title_image_state(self):
        sess = self.manager.session("Demo.sdPlugin")
        got = []
        sess.on_event = got.append
        sess.send("ctx-1", "willAppear", {"payload": {"settings": {}, "coordinates": {"column": 0, "row": 0}}})
        sess.send("ctx-1", "keyDown", {"action": "com.webdeck.demo.counter",
                                       "payload": {"settings": {}, "coordinates": {"column": 0, "row": 0}}})
        deadline = time.time() + 5
        while time.time() < deadline:
            if {e.get("event") for e in got} >= {"setTitle", "setImage", "setState"}:
                break
            time.sleep(0.05)
        names = {e.get("event") for e in got}
        self.assertIn("setTitle", names)
        self.assertIn("setImage", names)
        self.assertIn("setState", names)
        self.assertIn("logMessage", names)
        title = next(e for e in got if e.get("event") == "setTitle")
        self.assertEqual(title["context"], "ctx-1")
        image = next(e for e in got if e.get("event") == "setImage")
        self.assertTrue(image["payload"]["image"].startswith("data:image/svg+xml;base64,"))

    def test_second_press_increments(self):
        sess = self.manager.session("Demo.sdPlugin")
        got = []
        sess.on_event = got.append
        for _ in range(2):
            sess.send("ctx-2", "keyDown", {"action": "com.webdeck.demo.counter", "payload": {}})
            time.sleep(0.2)
        titles = [e["payload"]["title"] for e in got if e.get("event") == "setTitle"]
        self.assertEqual(titles, ["1", "2"])

    def test_session_is_reused(self):
        a = self.manager.session("Demo.sdPlugin")
        b = self.manager.session("Demo.sdPlugin")
        self.assertIs(a, b)

    def test_unknown_plugin_raises(self):
        with self.assertRaises(PluginError):
            self.manager.session("Nope.sdPlugin")


if __name__ == "__main__":
    unittest.main(verbosity=2)
