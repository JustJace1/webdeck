"""Settings page + per-operation OBS actions + live dropdowns.

Covers the three things asked for after the first cut:
  * one action per OBS operation instead of a single command dropdown
  * scene/source dropdowns filled from the running OBS instance
  * a global settings page holding the OBS connection (not per key)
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
sys.path.insert(0, os.path.join(ROOT, "tests"))

from webdeck import actions, obs, ws                    # noqa: E402
from webdeck.server import App                          # noqa: E402
from test_obs import FakeOBS, PASSWORD                  # noqa: E402


class StubRuntime:
    """Minimal stand-in for Runtime: the actions only need obs_settings()."""

    def __init__(self, obs_settings):
        self._obs = obs_settings

    def obs_settings(self):
        return self._obs


class TestSplitActions(unittest.TestCase):
    def setUp(self):
        self.fake = FakeOBS()
        self.addCleanup(self.fake.stop)
        self.rt = StubRuntime({"host": "127.0.0.1", "port": self.fake.port,
                               "password": PASSWORD})
        self.addCleanup(obs.reset_clients)

    def test_each_operation_is_its_own_action(self):
        ids = {b["id"] for b in actions.catalogue()}
        expected = {
            "obs.record.toggle", "obs.record.start", "obs.record.stop",
            "obs.stream.toggle", "obs.stream.start", "obs.stream.stop",
            "obs.replay.save", "obs.virtualcam.toggle", "obs.scene.set",
            "obs.source.mute.toggle", "obs.source.visibility.toggle",
        }
        self.assertTrue(expected <= ids, expected - ids)

    def test_record_start_and_stop(self):
        out = actions.get("obs.record.start").run({}, self.rt, 0)
        self.assertEqual(out["flash"], "ok", out)
        self.assertTrue(self.fake.recording)
        self.assertEqual(out["title"], "REC")

        out = actions.get("obs.record.stop").run({}, self.rt, 0)
        self.assertEqual(out["flash"], "ok", out)
        self.assertFalse(self.fake.recording)

    def test_stream_actions(self):
        actions.get("obs.stream.start").run({}, self.rt, 0)
        self.assertTrue(self.fake.streaming)
        actions.get("obs.stream.stop").run({}, self.rt, 0)
        self.assertFalse(self.fake.streaming)

    def test_replay_and_virtualcam(self):
        actions.get("obs.replay.save").run({}, self.rt, 0)
        self.assertEqual(self.fake.last_toggle, "SaveReplayBuffer")
        actions.get("obs.virtualcam.toggle").run({}, self.rt, 0)
        self.assertEqual(self.fake.last_toggle, "ToggleVirtualCam")

    def test_scene_action_uses_selected_scene(self):
        out = actions.get("obs.scene.set").run({"scene": "Gameplay"}, self.rt, 0)
        self.assertEqual(out["flash"], "ok", out)
        self.assertEqual(self.fake.scene, "Gameplay")
        self.assertEqual(out["title"], "Gameplay")

    def test_scene_action_without_selection_warns(self):
        out = actions.get("obs.scene.set").run({"scene": ""}, self.rt, 0)
        self.assertEqual(out["flash"], "alert")
        self.assertIn("no scene", out["log"])

    def test_mute_and_visibility(self):
        actions.get("obs.source.mute.toggle").run({"source": "Mic/Aux"}, self.rt, 0)
        self.assertEqual(self.fake.muted, "Mic/Aux")
        out = actions.get("obs.source.visibility.toggle").run(
            {"source": "Slides", "scene": "Main"}, self.rt, 0)
        self.assertEqual(out["flash"], "ok", out)
        # obs-websocket v5 has no ToggleSceneItem: the action reads the item and
        # sets the opposite state explicitly
        self.assertEqual(self.fake.scene_item_sets[-1], ("Main", 1, False))

    def test_actions_report_unreachable_obs(self):
        rt = StubRuntime({"host": "127.0.0.1", "port": 9, "password": ""})
        out = actions.get("obs.record.toggle").run({}, rt, 0)
        self.assertEqual(out["flash"], "alert")
        self.assertIn("OBS", out["log"])

    def test_scene_field_is_a_dynamic_dropdown(self):
        for aid in ("obs.scene.set", "obs.source.visibility.toggle"):
            js = actions.get(aid).to_json()
            field = next(f for f in js["fields"] if f["name"] == "scene")
            self.assertEqual(field["type"], "select")
            self.assertEqual(field["options_source"], "obs.scenes")
        js = actions.get("obs.source.mute.toggle").to_json()
        field = next(f for f in js["fields"] if f["name"] == "source")
        self.assertEqual(field["options_source"], "obs.sources")


class TestRuntimeSettings(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = os.path.join(self.tmp, "profiles.json")
        from webdeck.plugins import PluginManager
        self.rt = __import__("webdeck.runtime", fromlist=["Runtime"]).Runtime(
            self.cfg, PluginManager(lambda: 1, extra_dirs=[]))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(obs.reset_clients)

    def test_defaults(self):
        self.assertEqual(self.rt.obs_settings()["host"], "127.0.0.1")
        self.assertEqual(int(self.rt.obs_settings()["port"]), 4455)

    def test_password_is_never_echoed(self):
        self.rt.update_global_settings({"obs": {"host": "10.0.0.5", "port": 4456,
                                                "password": "s3cret"}})
        masked = self.rt.masked_settings()["obs"]
        self.assertEqual(masked["host"], "10.0.0.5")
        self.assertTrue(masked["has_password"])
        self.assertEqual(masked["password"], "")
        self.assertEqual(self.rt.obs_settings()["password"], "s3cret")

    def test_blank_password_keeps_stored_one(self):
        self.rt.update_global_settings({"obs": {"password": "s3cret"}})
        self.rt.update_global_settings({"obs": {"host": "127.0.0.1", "password": ""}})
        self.assertEqual(self.rt.obs_settings()["password"], "s3cret")

    def test_clear_password_sentinel(self):
        self.rt.update_global_settings({"obs": {"password": "s3cret"}})
        self.rt.update_global_settings({"obs": {"password": "__clear__"}})
        self.assertEqual(self.rt.obs_settings()["password"], "")
        self.assertFalse(self.rt.masked_settings()["obs"]["has_password"])

    def test_settings_persist_to_disk(self):
        self.rt.update_global_settings({"obs": {"host": "192.168.1.50", "port": 4455}})
        with open(self.cfg) as fh:
            saved = json.load(fh)
        self.assertEqual(saved["settings"]["obs"]["host"], "192.168.1.50")

    def test_key_title_reflects_scene(self):
        deck_id = self.rt.deck()["id"]
        self.rt.set_key(deck_id, 0, [], 0,
                        {"kind": "builtin", "action": "obs.scene.set"})
        self.rt.update_key_settings(deck_id, 0, [], 0, {"scene": "Gaming"})
        self.assertEqual(self.rt.deck(deck_id)["pages"][0]["keys"][0]["title"], "Gaming")


class TestSettingsHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.cfg = os.path.join(cls.tmp, "profiles.json")
        cls.app = App(host="127.0.0.1", port=0, config_path=cls.cfg, quiet=True)
        cls.app.manager.host_port_getter = lambda: cls.app.ws_server.address()[1]
        cls.app.start()
        cls.port = cls.app.http.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        cls.app.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)
        obs.reset_clients()

    def req(self, path, body=None, method=None):
        data = None if body is None else json.dumps(body).encode()
        r = urllib.request.Request(self.base + path, data=data, method=method or
                                   ("POST" if body is not None else "GET"),
                                   headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    def test_get_settings_has_no_password(self):
        status, body = self.req("/api/settings")
        self.assertEqual(status, 200)
        self.assertIn("obs", body)
        self.assertEqual(body["obs"]["password"], "")

    def test_save_and_read_back(self):
        status, body = self.req("/api/settings", {"obs": {"host": "127.0.0.1",
                                                          "port": 4455,
                                                          "password": "hunter2"}})
        self.assertEqual(status, 200)
        self.assertTrue(body["obs"]["has_password"])
        self.assertEqual(body["obs"]["password"], "")

    def test_dropdown_options_come_from_obs(self):
        fake = FakeOBS()
        self.addCleanup(fake.stop)
        self.req("/api/settings", {"obs": {"host": "127.0.0.1", "port": fake.port,
                                           "password": PASSWORD}})
        status, body = self.req("/api/options?source=obs.scenes")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["options"], ["Main", "Gameplay"])
        status, body = self.req("/api/options?source=obs.sources")
        self.assertEqual(body["options"], ["Mic/Aux", "Desktop Audio"])

    def test_dropdown_options_fail_gracefully(self):
        self.req("/api/settings", {"obs": {"host": "127.0.0.1", "port": 9}})
        status, body = self.req("/api/options?source=obs.scenes")
        self.assertEqual(status, 200)
        self.assertEqual(body["options"], [])
        self.assertIn("unreachable", body["error"].lower())

    def test_unknown_option_source(self):
        status, body = self.req("/api/options?source=nope")
        self.assertEqual(body["options"], [])
        self.assertIn("unknown", body["error"])

    def test_connection_test_endpoint(self):
        fake = FakeOBS()
        self.addCleanup(fake.stop)
        self.req("/api/settings", {"obs": {"host": "127.0.0.1", "port": fake.port,
                                          "password": PASSWORD}})
        status, body = self.req("/api/settings/test", {})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"], body)
        self.assertEqual(body["obs_version"], "30.1.2")
        self.assertEqual(body["scenes"], ["Main", "Gameplay"])
        self.assertIn("Mic/Aux", body["sources"])

    def test_ptz_settings_roundtrip(self):
        """Five cameras, in order, address + protocol + ports preserved."""
        cameras = [
            {"host": "192.168.1.61", "protocol": "visa-ip", "port": 52381},
            {"host": "192.168.1.62", "protocol": "http", "port": 80, "web_port": 8080},
            {"host": "192.168.1.63"},
        ]
        status, body = self.req("/api/settings", {"ptz": {"cameras": cameras}})
        self.assertEqual(status, 200, body)
        saved = body["ptz"]["cameras"]
        self.assertEqual(len(saved), 3)
        self.assertEqual(saved[0]["host"], "192.168.1.61")
        self.assertEqual(saved[1]["protocol"], "http")
        self.assertEqual(int(saved[1]["web_port"]), 8080)
        self.assertEqual(saved[2]["protocol"], "visa-ip")     # default filled in
        status, body = self.req("/api/settings")
        self.assertEqual([c["host"] for c in body["ptz"]["cameras"]],
                         ["192.168.1.61", "192.168.1.62", "192.168.1.63"])

    def test_camera_password_is_write_only(self):
        status, body = self.req("/api/settings", {"ptz": {"cameras": [
            {"host": "10.0.0.7", "protocol": "http", "port": 80,
             "user": "admin", "password": "hunter2"}]}})
        self.assertEqual(status, 200, body)
        cam = body["ptz"]["cameras"][0]
        self.assertEqual(cam["user"], "admin")
        self.assertTrue(cam["has_password"])
        self.assertNotIn("password", cam)
        self.assertNotIn("hunter2", str(body))

        # blank password keeps the stored one
        status, body = self.req("/api/settings", {"ptz": {"cameras": [
            {"host": "10.0.0.7", "protocol": "http", "port": 80,
             "user": "admin", "password": ""}]}})
        self.assertTrue(body["ptz"]["cameras"][0]["has_password"])

    def test_camera_password_can_be_cleared(self):
        self.req("/api/settings", {"ptz": {"cameras": [
            {"host": "10.0.0.8", "user": "a", "password": "b"}]}})
        status, body = self.req("/api/settings", {"ptz": {"cameras": [
            {"host": "10.0.0.8", "user": "a", "password": "__clear__"}]}})
        self.assertFalse(body["ptz"]["cameras"][0]["has_password"])

    def test_ptz_camera_limit_is_five(self):
        cameras = [{"host": f"10.0.0.{i}"} for i in range(1, 8)]
        status, body = self.req("/api/settings", {"ptz": {"cameras": cameras}})
        self.assertEqual(status, 200)
        self.assertEqual(len(body["ptz"]["cameras"]), 5)
        self.assertEqual(body["ptz"]["cameras"][-1]["host"], "10.0.0.5")

    def test_single_camera_payload_still_works(self):
        """The old flat shape patches camera 1 rather than breaking."""
        self.req("/api/settings", {"ptz": {"cameras": [
            {"host": "10.0.0.1"}, {"host": "10.0.0.2"}]}})
        status, body = self.req("/api/settings", {"ptz": {
            "host": "10.9.9.9", "protocol": "http"}})
        self.assertEqual(status, 200)
        cams = body["ptz"]["cameras"]
        self.assertEqual(cams[0]["host"], "10.9.9.9")
        self.assertEqual(cams[0]["protocol"], "http")
        self.assertEqual(cams[1]["host"], "10.0.0.2")

    def test_ptz_test_endpoint_by_camera_number(self):
        from test_ptz import FakeHTTPCamera
        cam = FakeHTTPCamera()
        self.addCleanup(cam.close)
        self.req("/api/settings", {"ptz": {"cameras": [
            {"host": "127.0.0.1", "port": 9, "protocol": "http"},
            {"host": "127.0.0.1", "port": cam.port, "protocol": "http"},
        ]}})
        status, body = self.req("/api/settings/test",
                                {"service": "ptz", "camera": 2})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"], body)
        status, body = self.req("/api/settings/test",
                                {"service": "ptz", "camera": 3})
        self.assertFalse(body["ok"])
        self.assertIn("no address", body["error"])

    def test_connection_test_reports_failure(self):
        self.req("/api/settings", {"obs": {"host": "127.0.0.1", "port": 9}})
        status, body = self.req("/api/settings/test", {})
        self.assertEqual(status, 200)
        self.assertFalse(body["ok"])
        self.assertIn("error", body)


if __name__ == "__main__":
    unittest.main(verbosity=2)
