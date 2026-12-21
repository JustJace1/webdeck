"""Importing .streamDeckProfile exports.

The parser accepts the three manifest shapes Elgato has shipped:

    A) Pages = {"Current": id, "Pages": [{Id, Name, Actions}]}
    B) Pages = [{Id, Name, Actions}]
    C) Pages = [id, id] with a top-level Actions dict (older exports)
"""

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from webdeck import importer                       # noqa: E402


def action(action_id, **extra):
    base = {"ActionID": action_id, "Name": extra.pop("Name", ""),
            "Settings": extra.pop("Settings", {}), "States": [{}], "State": 0}
    base.update(extra)
    return base


SHAPE_A = {
    "Name": "Streaming Profile",
    "Device": {"Model": "20GBA9901"},
    "Pages": {
        "Current": "p1",
        "Pages": [
            {"Id": "p1", "Name": "Main", "Actions": {
                "a1": action("com.elgato.streamdeck.system.website",
                             Settings={"url": "https://twitch.tv"},
                             Coordinates={"column": 1, "row": 0}),
                "a2": action("com.elgato.streamdeck.system.open",
                             Name="OBS", Settings={"path": "/Applications/OBS.app"},
                             Coordinates={"column": 2, "row": 0}),
            }},
            {"Id": "p2", "Name": "Audio", "Actions": {
                "b1": action("com.elgato.streamdeck.system.multimedia",
                             Settings={"action": "mute"},
                             Coordinates={"column": 0, "row": 0}),
            }},
        ],
    },
}


class TestShapes(unittest.TestCase):
    def test_shape_a_nested_pages(self):
        out = importer.parse_profile(SHAPE_A)
        self.assertEqual(out["name"], "Streaming Profile")
        self.assertEqual(out["stats"]["pages"], 2)
        self.assertEqual([p["name"] for p in out["pages"]], ["Main", "Audio"])
        main = out["pages"][0]["keys"]
        self.assertEqual(main[1]["action"], "url")
        self.assertEqual(main[1]["settings"]["url"], "https://twitch.tv")
        self.assertEqual(main[2]["action"], "app")
        self.assertIn("OBS", main[2]["settings"]["app"])

    def test_shape_b_flat_pages(self):
        data = {"Name": "Flat", "Pages": [
            {"Id": "x", "Name": "One", "Actions": {
                "k": action("com.elgato.streamdeck.system.volume",
                            Settings={"action": "mute"})}}]}
        out = importer.parse_profile(data)
        self.assertEqual(out["pages"][0]["keys"][0]["action"], "volume")
        self.assertEqual(out["pages"][0]["keys"][0]["settings"]["action"], "toggle-mute")

    def test_shape_c_page_ids_with_top_level_actions(self):
        data = {"Name": "Old", "Pages": ["p1", "p2"],
                "Actions": {"k": action("com.elgato.streamdeck.system.text",
                                        Settings={"text": "hello"})}}
        out = importer.parse_profile(data)
        self.assertEqual(out["stats"]["pages"], 2)
        self.assertEqual(out["pages"][0]["keys"][0]["action"], "keystroke")
        self.assertEqual(out["pages"][0]["keys"][0]["settings"]["keys"], "hello")

    def test_coordinates_are_used(self):
        out = importer.parse_profile(SHAPE_A)
        keys = out["pages"][0]["keys"]
        self.assertIsNotNone(keys[1])
        self.assertIsNotNone(keys[2])
        self.assertIsNone(keys[0])

    def test_missing_coordinates_falls_back_to_order(self):
        data = {"Name": "NoCoords", "Pages": [{"Name": "P", "Actions": {
            f"k{i}": action("com.elgato.streamdeck.system.multimedia")
            for i in range(4)}}]}
        out = importer.parse_profile(data)
        keys = out["pages"][0]["keys"]
        self.assertEqual([bool(k) for k in keys[:4]], [True] * 4)
        self.assertTrue(any("laid keys out in order" in n for n in out["notes"]))

    def test_unmapped_id_is_kept_as_plugin_spec(self):
        data = {"Name": "Plug", "Pages": [{"Name": "P", "Actions": {
            "k": action("com.example.fancy.action", Settings={"x": 1})}}]}
        out = importer.parse_profile(data)
        spec = out["pages"][0]["keys"][0]
        self.assertEqual(spec["kind"], "plugin")
        self.assertEqual(spec["action"], "com.example.fancy.action")
        self.assertEqual(spec["settings"], {"x": 1})


class TestStructures(unittest.TestCase):
    def test_multi_action(self):
        data = {"Name": "M", "Pages": [{"Name": "P", "Actions": {
            "m": action("com.elgato.streamdeck.multiactions.routine",
                        Name="Combo", Settings={"Actions": [
                            action("com.elgato.streamdeck.system.open",
                                   Settings={"path": "/Applications/Firefox.app"}),
                            action("com.elgato.streamdeck.system.website",
                                   Settings={"url": "https://example.com"}),
                        ]})}}]}
        out = importer.parse_profile(data)
        spec = out["pages"][0]["keys"][0]
        self.assertEqual(spec["kind"], "multi")
        self.assertEqual(len(spec["steps"]), 2)
        self.assertEqual(spec["steps"][0]["action"]["action"], "app")
        self.assertEqual(spec["steps"][1]["action"]["action"], "url")
        self.assertEqual(out["stats"]["multis"], 1)

    def test_folder_with_nested_actions(self):
        data = {"Name": "F", "Pages": [{"Name": "P", "Actions": {
            "f": action("com.elgato.streamdeck.profile.openchild", Name="Tools",
                        Settings={"Actions": {
                            "c1": action("com.elgato.streamdeck.system.website",
                                         Settings={"url": "https://a.b"},
                                         Coordinates={"column": 0, "row": 0}),
                        }})}}]}
        out = importer.parse_profile(data)
        spec = out["pages"][0]["keys"][0]
        self.assertEqual(spec["kind"], "folder")
        self.assertEqual(spec["name"], "Tools")
        self.assertEqual(len(spec["keys"]), 15)
        self.assertEqual(spec["keys"][0]["action"], "url")
        self.assertEqual(out["stats"]["folders"], 1)

    def test_back_action(self):
        data = {"Name": "B", "Pages": [{"Name": "P", "Actions": {
            "b": action("com.elgato.streamdeck.profile.backtoparent")}}]}
        out = importer.parse_profile(data)
        self.assertEqual(out["pages"][0]["keys"][0]["action"], "back")

    def test_hotkey_maps_modifiers(self):
        data = {"Name": "H", "Pages": [{"Name": "P", "Actions": {
            "h": action("com.elgato.streamdeck.system.hotkey",
                        Settings={"hotkey": "s", "Meta": True, "Shift": True})}}]}
        out = importer.parse_profile(data)
        settings = out["pages"][0]["keys"][0]["settings"]
        self.assertEqual(settings["keys"], "s")
        self.assertEqual(sorted(settings["modifiers"]), ["cmd", "shift"])


class TestFiles(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _zip(self, members):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            for name, data in members.items():
                zf.writestr(name, json.dumps(data) if isinstance(data, dict) else data)
        return buf.getvalue()

    def test_realistic_archive_layout(self):
        raw = self._zip({
            "Streaming.streamDeckProfile/manifest.json": {
                "AppIdentifier": "com.elgato.StreamDeck",
                "Name": "Streaming", "Version": "2.0",
            },
            "Streaming.streamDeckProfile/Profiles/ABC123/manifest.json": SHAPE_A,
            "Streaming.streamDeckProfile/Profiles/ABC123/Images/key.png": "not json",
        })
        out = importer.parse_profile(raw)
        self.assertEqual(out["stats"]["keys"], 3)
        self.assertEqual(out["pages"][0]["name"], "Main")

    def test_zip_with_no_manifest_raises(self):
        raw = self._zip({"a/readme.json": {"hello": "world"}})
        with self.assertRaises(importer.ImportError_):
            importer.parse_profile(raw)

    def test_garbage_raises(self):
        with self.assertRaises(importer.ImportError_):
            importer.parse_profile(b"not a zip at all")

    def test_directory_import(self):
        d = os.path.join(self.tmp, "P.sdProfile")
        os.makedirs(os.path.join(d, "Profiles", "X"))
        with open(os.path.join(d, "Profiles", "X", "manifest.json"), "w") as fh:
            json.dump(SHAPE_A, fh)
        out = importer.parse_profile(d)
        self.assertEqual(out["stats"]["keys"], 3)

    def test_dump_structure(self):
        raw = self._zip({"P/manifest.json": SHAPE_A})
        dump = importer.dump_structure(raw)
        self.assertIn("members", dump)
        self.assertEqual(dump["detail"]["pages"], 2)
        self.assertIn("com.elgato.streamdeck.system.website",
                      dump["detail"]["first_page_action_ids"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
