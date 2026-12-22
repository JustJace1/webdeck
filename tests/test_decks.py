"""Multi-deck model: routing, folders, multi-actions, deck/page CRUD."""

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

from webdeck import ws                                # noqa: E402
from webdeck.server import App                        # noqa: E402


class DeckCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.cfg = os.path.join(cls.tmp, "p.json")
        cls.app = App(port=0, config_path=cls.cfg, quiet=True)
        cls.app.manager.host_port_getter = lambda: cls.app.ws_server.address()[1]
        cls.app.start()
        cls.base = f"http://127.0.0.1:{cls.app.http.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.app.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # -- page switches ----------------------------------------------------
    def _deck(self):
        _status, body = self.call("/api/decks")
        decks = body if isinstance(body, list) else (body.get("decks") or [])
        return decks

    def add_page(self, deck_id, name):
        self.call(f"/api/deck/{deck_id}/page", {"name": name})

    def set_key(self, deck_id, page, index, spec):
        self.call("/api/key", {"deck": deck_id, "page": page, "index": index,
                               "spec": spec})
        return self.app.runtime.deck_config(deck_id)["pages"][page]["keys"][index]["id"]

    def test_a_page_key_returns_the_destination(self):
        """The page lives in the browser, so the action hands the number back."""
        deck_id = self._deck()[0]["id"]
        self.add_page(deck_id, "Second")
        instance = self.set_key(deck_id, 1, 0,
                                {"action": "page", "settings": {"page": 0},
                                 "title": "Home"})
        self.assertEqual(self.app.runtime.press(instance, deck_id=deck_id),
                         {"page": 0})

    def test_next_page_is_passed_through(self):
        deck_id = self._deck()[0]["id"]
        instance = self.set_key(deck_id, 0, 0,
                                {"action": "page", "settings": {"page": "next"},
                                 "title": "Next"})
        self.assertEqual(self.app.runtime.press(instance, deck_id=deck_id),
                         {"page": "next"})

    def test_page_keys_name_themselves(self):
        deck_id = self._deck()[0]["id"]
        self.add_page(deck_id, "Second")
        cases = [
            ({"page": 1}, "→ Second"),
            ({"page": "next"}, "Next ▸"),
            ({"page": "prev"}, "◂ Prev"),
            ({"page": 0, "label": "Lyrics"}, "Lyrics"),
        ]
        for n, (settings, want) in enumerate(cases):
            inst = self.set_key(deck_id, 0, n, {"action": "page",
                                                "settings": settings})
            view = self.app.runtime.key_view(
                self.app.runtime.find(inst, self.app.runtime.deck(deck_id)))
            self.assertEqual(view["title"], want, settings)

    def test_page_names_and_deck_lookup(self):
        deck_id = self._deck()[0]["id"]
        self.assertIn("Home", self.app.runtime.page_names(deck_id))
        instance = self.set_key(deck_id, 0, 1,
                                {"action": "label", "title": "x"})
        self.assertEqual(self.app.runtime.deck_of(instance)["id"], deck_id)

    # -- http helpers -----------------------------------------------------
    def call(self, path, body=None, method=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(
            self.base + path, data=data,
            method=method or ("POST" if body is not None else "GET"),
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                raw = r.read()
                return r.status, (json.loads(raw) if raw else {})
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            return exc.code, (json.loads(raw) if raw else {})

    def get_html(self, path):
        try:
            with urllib.request.urlopen(self.base + path, timeout=10) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def new_deck(self, name, **kw):
        status, deck = self.call("/api/decks", {"name": name, **kw})
        self.assertEqual(status, 200, deck)
        deck_id = deck["id"]
        self.addCleanup(lambda: self.app.runtime.deck(deck_id) and
                        self.call(f"/api/deck/{deck_id}", None, "DELETE"))
        return deck


class TestDeckCrud(DeckCase):
    def test_create_deck_gets_a_path(self):
        deck = self.new_deck("Streaming Rig")
        self.assertEqual(deck["path"], "streaming-rig")
        self.assertEqual(deck["grid"], {"cols": 5, "rows": 3})
        status, body = self.get_html("/streaming-rig")
        self.assertEqual(status, 200)
        self.assertIn(b"deck", body.lower())

    def test_duplicate_paths_are_made_unique(self):
        a = self.new_deck("Music")
        b = self.new_deck("Music")
        self.assertEqual(a["path"], "music")
        self.assertEqual(b["path"], "music-2")

    def test_explicit_path(self):
        deck = self.new_deck("Whatever", path="my-deck")
        self.assertEqual(deck["path"], "my-deck")

    def test_reserved_path_is_avoided(self):
        deck = self.new_deck("Config")
        self.assertNotEqual(deck["path"], "config")
        self.assertTrue(deck["path"].startswith("config"))

    def test_rename_and_repath(self):
        deck = self.new_deck("Old Name")
        status, updated = self.call(f"/api/deck/{deck['id']}/update",
                                    {"name": "New Name", "path": "brand-new"})
        self.assertEqual(status, 200)
        self.assertEqual(updated["name"], "New Name")
        self.assertEqual(updated["path"], "brand-new")
        self.assertEqual(self.get_html("/brand-new")[0], 200)
        self.assertEqual(self.get_html("/old-name")[0], 404)

    def test_grid_resize_adds_keys(self):
        deck = self.new_deck("Grow")
        status, updated = self.call(f"/api/deck/{deck['id']}/update",
                                    {"cols": 4, "rows": 2})
        self.assertEqual(updated["grid"], {"cols": 4, "rows": 2})
        self.assertEqual(len(updated["pages"][0]["keys"]), 8)

    def test_unknown_path_404s_with_a_link_home(self):
        status, body = self.get_html("/does-not-exist")
        self.assertEqual(status, 404)
        self.assertIn(b"all decks", body)

    def test_pages_add_and_delete(self):
        deck = self.new_deck("Paged")
        status, cfg = self.call(f"/api/deck/{deck['id']}/page", {"name": "Second"})
        self.assertEqual(status, 200)
        self.assertEqual([p["name"] for p in cfg["pages"]], ["Home", "Second"])
        status, cfg = self.call(f"/api/deck/{deck['id']}/page?index=1", None, "DELETE")
        self.assertEqual([p["name"] for p in cfg["pages"]], ["Home"])

    def test_cannot_delete_last_page(self):
        deck = self.new_deck("Solo")
        status, body = self.call(f"/api/deck/{deck['id']}/page?index=0", None, "DELETE")
        self.assertEqual(status, 400)
        self.assertIn("last page", body["error"])

    def test_decks_listed_with_urls(self):
        self.new_deck("Listed")
        status, decks = self.call("/api/decks")
        self.assertEqual(status, 200)
        names = {d["name"]: d for d in decks}
        self.assertIn("Listed", names)
        self.assertEqual(names["Listed"]["url"], "/listed")


class TestKeys(DeckCase):
    def test_set_and_read_a_builtin_key(self):
        deck = self.new_deck("Keys")
        status, inst = self.call("/api/key", {
            "deck": deck["id"], "page": 0, "index": 2,
            "spec": {"kind": "builtin", "action": "label",
                     "settings": {"title": "Hi"}}})
        self.assertEqual(status, 200, inst)
        self.assertEqual(inst["action"], "label")
        status, cfg = self.call(f"/api/deck/{deck['id']}")
        self.assertEqual(cfg["pages"][0]["keys"][2]["title"], "Hi")

    def test_settings_update(self):
        deck = self.new_deck("Keys2")
        self.call("/api/key", {"deck": deck["id"], "index": 0,
                               "spec": {"kind": "builtin", "action": "label"}})
        status, inst = self.call("/api/key/settings", {
            "deck": deck["id"], "index": 0, "settings": {"title": "Changed"}})
        self.assertEqual(status, 200)
        self.assertEqual(inst["title"], "Changed")

    def test_move_key_swaps_two_slots(self):
        deck = self.new_deck("Move1")
        self.call("/api/key", {"deck": deck["id"], "index": 0,
                               "spec": {"kind": "builtin", "action": "label",
                                        "settings": {"title": "A"}}})
        self.call("/api/key", {"deck": deck["id"], "index": 1,
                               "spec": {"kind": "builtin", "action": "label",
                                        "settings": {"title": "B"}}})
        status, body = self.call("/api/key/move", {
            "deck": deck["id"], "index": 0, "from": 0, "to": 1})
        self.assertEqual(status, 200, body)
        _s, cfg = self.call(f"/api/deck/{deck['id']}")
        keys = cfg["pages"][0]["keys"]
        self.assertEqual(keys[0]["title"], "B")
        self.assertEqual(keys[1]["title"], "A")

    def test_move_key_to_empty_slot_and_back(self):
        deck = self.new_deck("Move2")
        self.call("/api/key", {"deck": deck["id"], "index": 0,
                               "spec": {"kind": "builtin", "action": "label",
                                        "settings": {"title": "only"}}})
        self.call("/api/key/move", {"deck": deck["id"], "from": 0, "to": 7})
        _s, cfg = self.call(f"/api/deck/{deck['id']}")
        keys = cfg["pages"][0]["keys"]
        self.assertIsNone(keys[0])
        self.assertEqual(keys[7]["title"], "only")
        # and back again
        self.call("/api/key/move", {"deck": deck["id"], "from": 7, "to": 0})
        _s, cfg = self.call(f"/api/deck/{deck['id']}")
        self.assertEqual(cfg["pages"][0]["keys"][0]["title"], "only")
        self.assertIsNone(cfg["pages"][0]["keys"][7])

    def test_move_key_inside_a_folder(self):
        deck = self.new_deck("Move3")
        status, folder = self.call("/api/key", {
            "deck": deck["id"], "index": 3,
            "spec": {"kind": "folder", "name": "F"}})
        self.assertEqual(status, 200, folder)
        fid = folder["id"]
        self.call("/api/key", {"deck": deck["id"], "path": [fid], "index": 0,
                               "spec": {"kind": "builtin", "action": "label",
                                        "settings": {"title": "inner"}}})
        self.call("/api/key/move", {"deck": deck["id"], "path": [fid],
                                    "from": 0, "to": 5})
        _s, cfg = self.call(f"/api/deck/{deck['id']}")
        inner = cfg["pages"][0]["keys"][3]["keys"]
        self.assertIsNone(inner[0])
        self.assertEqual(inner[5]["title"], "inner")

    def test_move_key_rejects_out_of_range(self):
        deck = self.new_deck("Move4")
        status, body = self.call("/api/key/move", {
            "deck": deck["id"], "from": 0, "to": 99})
        self.assertGreaterEqual(status, 400)

    def test_move_key_to_itself_is_a_noop(self):
        deck = self.new_deck("Move5")
        self.call("/api/key", {"deck": deck["id"], "index": 2,
                               "spec": {"kind": "builtin", "action": "label",
                                        "settings": {"title": "same"}}})
        status, _ = self.call("/api/key/move", {"deck": deck["id"],
                                                "from": 2, "to": 2})
        self.assertEqual(status, 200)
        _s, cfg = self.call(f"/api/deck/{deck['id']}")
        self.assertEqual(cfg["pages"][0]["keys"][2]["title"], "same")

    # -- copy / paste -----------------------------------------------------
    def test_copy_and_paste_onto_an_empty_key(self):
        deck = self.new_deck("Clip1")
        self.call("/api/key", {"deck": deck["id"], "index": 0,
                               "spec": {"kind": "builtin", "action": "label",
                                        "settings": {"title": "Hello"}}})
        status, clip = self.call("/api/key/copy", {"deck": deck["id"], "index": 0})
        self.assertEqual(status, 200, clip)
        self.assertTrue(clip["has"])
        self.assertEqual(clip["label"], "Hello")

        status, pasted = self.call("/api/key/paste", {"deck": deck["id"], "index": 6})
        self.assertEqual(status, 200, pasted)
        self.assertEqual(pasted["title"], "Hello")

        _s, cfg = self.call(f"/api/deck/{deck['id']}")
        keys = cfg["pages"][0]["keys"]
        self.assertEqual(keys[6]["title"], "Hello")
        self.assertEqual(keys[6]["settings"], {"title": "Hello"})
        self.assertNotEqual(keys[0]["id"], keys[6]["id"], "ids must differ")

    def test_paste_replaces_an_occupied_key(self):
        deck = self.new_deck("Clip2")
        self.call("/api/key", {"deck": deck["id"], "index": 0,
                               "spec": {"kind": "builtin", "action": "label",
                                        "settings": {"title": "src"}}})
        self.call("/api/key", {"deck": deck["id"], "index": 1,
                               "spec": {"kind": "builtin", "action": "label",
                                        "settings": {"title": "victim"}}})
        self.call("/api/key/copy", {"deck": deck["id"], "index": 0})
        self.call("/api/key/paste", {"deck": deck["id"], "index": 1})
        _s, cfg = self.call(f"/api/deck/{deck['id']}")
        self.assertEqual(cfg["pages"][0]["keys"][1]["title"], "src")

    def test_paste_after_reload_of_the_page_is_independent(self):
        """Two pastes must not share state with each other or the original."""
        deck = self.new_deck("Clip3")
        self.call("/api/key", {"deck": deck["id"], "index": 0,
                               "spec": {"kind": "builtin", "action": "label",
                                        "settings": {"title": "orig"}}})
        self.call("/api/key/copy", {"deck": deck["id"], "index": 0})
        self.call("/api/key/paste", {"deck": deck["id"], "index": 1})
        self.call("/api/key/settings", {"deck": deck["id"], "index": 1,
                                        "settings": {"title": "changed"}})
        _s, cfg = self.call(f"/api/deck/{deck['id']}")
        keys = cfg["pages"][0]["keys"]
        self.assertEqual(keys[0]["title"], "orig")
        self.assertEqual(keys[1]["title"], "changed")

    def test_folder_copy_gets_fresh_child_ids(self):
        deck = self.new_deck("Clip4")
        status, folder = self.call("/api/key", {
            "deck": deck["id"], "index": 2,
            "spec": {"kind": "folder", "name": "Gear"}})
        fid = folder["id"]
        self.call("/api/key", {"deck": deck["id"], "path": [fid], "index": 0,
                               "spec": {"kind": "builtin", "action": "label",
                                        "settings": {"title": "inner"}}})
        self.call("/api/key/copy", {"deck": deck["id"], "index": 2})
        status, pasted = self.call("/api/key/paste", {"deck": deck["id"], "index": 4})
        self.assertEqual(status, 200, pasted)
        _s, cfg = self.call(f"/api/deck/{deck['id']}")
        keys = cfg["pages"][0]["keys"]
        self.assertEqual(keys[4]["kind"], "folder")
        self.assertEqual(keys[4]["name"], "Gear")
        self.assertNotEqual(keys[4]["id"], keys[2]["id"])
        children = [k for k in keys[4]["keys"] if k]
        self.assertEqual(children[0]["title"], "inner")
        self.assertNotEqual(children[0]["id"], keys[2]["keys"][0]["id"])

    def test_paste_across_decks(self):
        a = self.new_deck("ClipA")
        b = self.new_deck("ClipB")
        self.call("/api/key", {"deck": a["id"], "index": 0,
                               "spec": {"kind": "builtin", "action": "label",
                                        "settings": {"title": "shared"}}})
        self.call("/api/key/copy", {"deck": a["id"], "index": 0})
        self.call("/api/key/paste", {"deck": b["id"], "index": 3})
        _s, cfg = self.call(f"/api/deck/{b['id']}")
        self.assertEqual(cfg["pages"][0]["keys"][3]["title"], "shared")

    def test_copy_of_an_empty_key_is_refused(self):
        deck = self.new_deck("Clip5")
        status, body = self.call("/api/key/copy", {"deck": deck["id"], "index": 0})
        self.assertEqual(status, 400)

    def test_paste_with_nothing_copied_is_refused(self):
        deck = self.new_deck("Clip6")
        self.app.runtime.clipboard = None
        status, body = self.call("/api/clipboard")
        self.assertFalse(body["has"])
        status, body = self.call("/api/key/paste", {"deck": deck["id"], "index": 0})
        self.assertIn(status, (400, 409))

    def test_clipboard_reports_what_is_held(self):
        deck = self.new_deck("Clip7")
        self.call("/api/key", {"deck": deck["id"], "index": 1,
                               "spec": {"kind": "builtin", "action": "label",
                                        "settings": {"title": "kept"}}})
        self.call("/api/key/copy", {"deck": deck["id"], "index": 1})
        status, clip = self.call("/api/clipboard")
        self.assertEqual(status, 200)
        self.assertTrue(clip["has"])
        self.assertEqual(clip["label"], "kept")
        self.assertEqual(clip["kind"], "builtin")

    def test_delete_key(self):
        deck = self.new_deck("Keys3")
        self.call("/api/key", {"deck": deck["id"], "index": 1,
                               "spec": {"kind": "builtin", "action": "button"}})
        self.call("/api/key/delete", {"deck": deck["id"], "index": 1})
        status, cfg = self.call(f"/api/deck/{deck['id']}")
        self.assertIsNone(cfg["pages"][0]["keys"][1])

    def test_unknown_action_is_rejected(self):
        deck = self.new_deck("Keys4")
        status, body = self.call("/api/key", {
            "deck": deck["id"], "index": 0,
            "spec": {"kind": "builtin", "action": "nope"}})
        self.assertEqual(status, 400)
        self.assertIn("unknown builtin", body["error"])

    def test_press_runs_a_builtin(self):
        deck = self.new_deck("Press")
        status, inst = self.call("/api/key", {
            "deck": deck["id"], "index": 0,
            "spec": {"kind": "builtin", "action": "shell",
                     "settings": {"command": "echo pressed-ok"}}})
        self.app.runtime.press(inst["id"], True, deck["id"])
        deadline = time.time() + 5
        while time.time() < deadline:
            found = self.app.runtime.find(inst["id"], deck["id"])
            if found and "pressed-ok" in (found.get("last") or ""):
                break
            time.sleep(0.05)
        self.assertIn("pressed-ok",
                      self.app.runtime.find(inst["id"], deck["id"])["last"])


class TestFolders(DeckCase):
    def test_folder_nests_keys_and_opens(self):
        deck = self.new_deck("Folders")
        status, folder = self.call("/api/key", {
            "deck": deck["id"], "index": 0,
            "spec": {"kind": "folder", "name": "Tools"}})
        self.assertEqual(status, 200, folder)
        self.assertEqual(folder["kind"], "folder")
        # a new folder must be full-size immediately, or its grid renders empty
        self.assertEqual(len(folder["keys"]), 15)

        status, inner = self.call("/api/key", {
            "deck": deck["id"], "page": 0, "path": [folder["id"]], "index": 3,
            "spec": {"kind": "builtin", "action": "button",
                     "settings": {"title": "inner"}}})
        self.assertEqual(status, 200, inner)

        keys = self.app.runtime.deck(deck["id"])["pages"][0]["keys"]
        self.assertEqual(keys[0]["keys"][3]["title"], "inner")

        # pressing the folder is a navigation hint, not an action run
        hint = self.app.runtime.press(folder["id"], True, deck["id"])
        self.assertEqual(hint["action"], "open")
        self.assertEqual(hint["name"], "Tools")

    def test_nested_folder_two_levels(self):
        deck = self.new_deck("Nested")
        _s, outer = self.call("/api/key", {"deck": deck["id"], "index": 0,
                                           "spec": {"kind": "folder", "name": "A"}})
        _s, mid = self.call("/api/key", {"deck": deck["id"], "path": [outer["id"]],
                                         "index": 0,
                                         "spec": {"kind": "folder", "name": "B"}})
        _s, leaf = self.call("/api/key", {"deck": deck["id"],
                                          "path": [outer["id"], mid["id"]], "index": 1,
                                          "spec": {"kind": "builtin", "action": "label",
                                                   "settings": {"title": "deep"}}})
        found = self.app.runtime.find(leaf["id"], deck["id"])
        self.assertIsNotNone(found)
        self.assertEqual(found["title"], "deep")

    def test_back_action_navigates(self):
        deck = self.new_deck("Backs")
        _s, back = self.call("/api/key", {"deck": deck["id"], "index": 0,
                                          "spec": {"kind": "builtin", "action": "back"}})
        hint = self.app.runtime.press(back["id"], True, deck["id"])
        self.assertEqual(hint, {"action": "back"})

    def test_folder_keys_in_state_snapshot(self):
        deck = self.new_deck("Snap")
        _s, folder = self.call("/api/key", {"deck": deck["id"], "index": 0,
                                            "spec": {"kind": "folder", "name": "F"}})
        self.call("/api/key", {"deck": deck["id"], "path": [folder["id"]], "index": 1,
                               "spec": {"kind": "builtin", "action": "button",
                                        "settings": {"title": "x"}}})
        status, snap = self.call(f"/api/state?deck={deck['id']}")
        self.assertEqual(status, 200)
        self.assertEqual(snap["keys"][0]["kind"], "folder")
        self.assertEqual(snap["keys"][0]["keys"][1]["title"], "x")


class TestMultiActions(DeckCase):
    def test_multi_runs_steps_in_order(self):
        deck = self.new_deck("Multi")
        status, inst = self.call("/api/key", {
            "deck": deck["id"], "index": 0,
            "spec": {"kind": "multi", "name": "Combo", "steps": [
                {"action": {"kind": "builtin", "action": "shell",
                            "settings": {"command": "echo step-one"}}, "delay": 0},
                {"action": {"kind": "builtin", "action": "shell",
                            "settings": {"command": "echo step-two"}}, "delay": 0.05},
            ]}})
        self.assertEqual(status, 200, inst)
        self.assertEqual(len(inst["steps"]), 2)

        self.app.runtime.press(inst["id"], True, deck["id"])
        deadline = time.time() + 6
        while time.time() < deadline:
            found = self.app.runtime.find(inst["id"], deck["id"])
            if found and "multi ran" in (found.get("last") or ""):
                break
            time.sleep(0.05)
        found = self.app.runtime.find(inst["id"], deck["id"])
        self.assertIn("multi ran 2 step(s)", found["last"])
        self.assertEqual(found["flash"], "ok")

    def test_multi_steps_can_be_replaced(self):
        deck = self.new_deck("Multi2")
        _s, inst = self.call("/api/key", {"deck": deck["id"], "index": 0,
                                          "spec": {"kind": "multi", "steps": []}})
        status, updated = self.call("/api/key/steps", {
            "deck": deck["id"], "index": 0,
            "steps": [{"action": {"kind": "builtin", "action": "button"}, "delay": 1.5}]})
        self.assertEqual(status, 200)
        self.assertEqual(updated["steps"][0]["delay"], 1.5)

    def test_multi_with_label_step_updates_title(self):
        deck = self.new_deck("Multi3")
        _s, inst = self.call("/api/key", {
            "deck": deck["id"], "index": 0,
            "spec": {"kind": "multi", "steps": [
                {"action": {"kind": "builtin", "action": "label",
                            "settings": {"title": "Ran"}}, "delay": 0}]}})
        self.app.runtime.press(inst["id"], True, deck["id"])
        deadline = time.time() + 5
        while time.time() < deadline:
            found = self.app.runtime.find(inst["id"], deck["id"])
            if found and "multi ran" in (found.get("last") or ""):
                break
            time.sleep(0.05)
        self.assertEqual(self.app.runtime.find(inst["id"], deck["id"])["title"], "Ran")


class TestWebsocketDecks(DeckCase):
    def connect(self, deck_id=None, page=0):
        client = ws.WSClient(f"ws://127.0.0.1:{self.app.ws_server.address()[1]}/ui")
        client.state = None
        client.nav = None
        def on_msg(text):
            msg = json.loads(text)
            if msg.get("t") == "state":
                client.state = msg
            elif msg.get("t") == "navigate":
                client.nav = msg
        client.on_message = on_msg
        client.connect()
        client.send_text(json.dumps({"t": "hello", "deck": deck_id, "page": page}))
        deadline = time.time() + 5
        while time.time() < deadline and not client.state:
            time.sleep(0.02)
        self.addCleanup(client.close)
        return client

    def test_state_is_per_deck(self):
        a = self.new_deck("Deck A")
        b = self.new_deck("Deck B")
        ca = self.connect(a["id"])
        cb = self.connect(b["id"])
        self.assertEqual(ca.state["name"], "Deck A")
        self.assertEqual(cb.state["name"], "Deck B")

    def test_page_switch(self):
        deck = self.new_deck("Paged WS")
        self.call(f"/api/deck/{deck['id']}/page", {"name": "Two"})
        c = self.connect(deck["id"])
        c.state = None
        c.send_text(json.dumps({"t": "page", "index": 1}))
        deadline = time.time() + 5
        while time.time() < deadline and not c.state:
            time.sleep(0.02)
        self.assertEqual(c.state["page"], 1)

    def test_press_folder_sends_navigate(self):
        deck = self.new_deck("Nav")
        _s, folder = self.call("/api/key", {"deck": deck["id"], "index": 0,
                                            "spec": {"kind": "folder", "name": "F"}})
        c = self.connect(deck["id"])
        c.send_text(json.dumps({"t": "press", "id": folder["id"], "down": True}))
        deadline = time.time() + 5
        while time.time() < deadline and not c.nav:
            time.sleep(0.02)
        self.assertEqual(c.nav["action"], "open")


if __name__ == "__main__":
    unittest.main(verbosity=2)
