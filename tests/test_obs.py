"""OBS websocket client tests against a fake obs-websocket v5 server."""

import json
import os
import sys
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from webdeck import ws                                     # noqa: E402
from webdeck.obs import OBSClient, OBSError                # noqa: E402

PASSWORD = "hunter2"
SALT = "abcd1234"
CHALLENGE = "xyz789"


def expected_auth(password, salt, challenge):
    import base64
    import hashlib
    secret = base64.b64encode(hashlib.sha256((password + salt).encode()).digest()).decode()
    return base64.b64encode(hashlib.sha256((secret + challenge).encode()).digest()).decode()


class FakeOBS:
    """The smallest thing that behaves like obs-websocket."""

    def __init__(self, password=PASSWORD, require_auth=True, port=0):
        self.password = password
        self.require_auth = require_auth
        self.recording = False
        self.streaming = False
        self.scene = "Main"
        self.mutes = {"Mic/Aux": False, "Desktop Audio": True}
        self.filters = {
            "Mic/Aux": {"Noise Gate": True, "Compressor": False},
            "Desktop Audio": {"Limiter": False},
        }
        # scene items: scene -> {source: (sceneItemId, enabled)}
        self.items = {
            "Main": {"Slides": (1, True), "Camera": (2, False)},
            "Gameplay": {"Slides": (1, True)},
        }
        self.scene_item_sets = []
        self.requests = []
        self.clients = []
        self.server = ws.WSServer("127.0.0.1", port, self._on_conn)
        self.port = self.server.address()[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        for conn in list(self.clients):
            try:
                conn.close()
            except Exception:                     # noqa: BLE001
                pass
        try:
            self.server.shutdown()
            self.server.server_close()
        except Exception:                         # noqa: BLE001
            pass

    def broadcast(self, event_type, event_data):
        """Push an obs-websocket Event (op 5) to every connected client."""
        for conn in list(self.clients):
            try:
                conn.send_json({"op": 5, "d": {"eventType": event_type,
                                               "eventIntent": 1,
                                               "eventData": event_data}})
            except Exception:                     # noqa: BLE001
                pass

    def _on_conn(self, conn):
        self.clients.append(conn)
        if self.require_auth:
            conn.send_json({"op": 0, "d": {"obsWebSocketVersion": "5.4.0", "rpcVersion": 1,
                                           "authentication": {"challenge": CHALLENGE,
                                                              "salt": SALT}}})
        else:
            conn.send_json({"op": 0, "d": {"obsWebSocketVersion": "5.4.0", "rpcVersion": 1}})
        conn.serve(self._on_msg)

    def _on_msg(self, conn, text):
        msg = json.loads(text)
        op, d = msg.get("op"), msg.get("d") or {}
        if op == 1:
            if self.require_auth:
                want = expected_auth(self.password, SALT, CHALLENGE)
                if d.get("authentication") != want:
                    conn.send_json({"op": 8, "d": {"authentication": "authentication failed"}})
                    conn.close()
                    return
            conn.send_json({"op": 2, "d": {"negotiatedRpcVersion": 1}})
            return
        if op == 6:
            rtype = d.get("requestType")
            rid = d.get("requestId")
            self.requests.append((rtype, d.get("requestData")))
            data = {}
            if rtype == "GetRecordStatus":
                data = {"outputActive": self.recording, "outputTimecode": "00:00:00"}
            elif rtype == "StartRecord":
                self.recording = True
            elif rtype == "StopRecord":
                self.recording = False
            elif rtype == "GetStreamStatus":
                data = {"outputActive": self.streaming}
            elif rtype == "StartStream":
                self.streaming = True
            elif rtype == "StopStream":
                self.streaming = False
            elif rtype == "GetCurrentProgramScene":
                data = {"currentProgramSceneName": self.scene}
            elif rtype == "SetCurrentProgramScene":
                self.scene = (d.get("requestData") or {}).get("sceneName", self.scene)
                self.broadcast("CurrentProgramSceneChanged",
                               {"sceneName": self.scene})
            elif rtype == "GetVersion":
                data = {"obsVersion": "30.1.2", "obsWebSocketVersion": "5.4.2"}
            elif rtype == "GetSceneList":
                data = {"currentProgramSceneName": self.scene,
                        "scenes": [{"sceneName": "Gameplay"}, {"sceneName": "Main"}]}
            elif rtype == "GetInputList":
                data = {"inputs": [{"inputName": "Mic/Aux", "inputKind": "wasapi_input_capture"},
                                   {"inputName": "Desktop Audio", "inputKind": "wasapi_output_capture"}]}
            elif rtype == "ToggleInputMute":
                name = (d.get("requestData") or {}).get("inputName")
                self.muted = name
                self.mutes[name] = not self.mutes.get(name, False)
                self.broadcast("SourceMuteStateChanged",
                               {"sourceName": name,
                                "sourceMuted": self.mutes[name]})
            elif rtype == "GetInputMute":
                name = (d.get("requestData") or {}).get("inputName")
                data = {"inputMuted": bool(self.mutes.get(name))}
            elif rtype == "GetSourceFilterList":
                name = (d.get("requestData") or {}).get("sourceName")
                data = {"filters": [
                    {"filterName": f, "filterEnabled": bool(v),
                     "filterKind": "noise_gate_filter"}
                    for f, v in (self.filters.get(name) or {}).items()]}
            elif rtype == "SetSourceFilterEnabled":
                req = d.get("requestData") or {}
                source, name = req.get("sourceName"), req.get("filterName")
                enabled = bool(req.get("filterEnabled"))
                self.filters.setdefault(source, {})[name] = enabled
                self.filter_sets = getattr(self, "filter_sets", [])
                self.filter_sets.append((source, name, enabled))
                self.broadcast("SourceFilterEnableStateChanged",
                               {"sourceName": source, "filterName": name,
                                "filterEnabled": enabled})
            elif rtype == "SetSceneItemEnabled":
                req = d.get("requestData") or {}
                scene = req.get("sceneName")
                item_id = req.get("sceneItemId")
                enabled = bool(req.get("sceneItemEnabled"))
                items = self.items.setdefault(scene, {})
                for name, (existing_id, _old) in list(items.items()):
                    if existing_id == item_id:
                        items[name] = (item_id, enabled)
                self.scene_item_sets = getattr(self, "scene_item_sets", [])
                self.scene_item_sets.append((scene, item_id, enabled))
                self.broadcast("SceneItemEnableStateChanged",
                               {"sceneName": scene, "sceneItemId": item_id,
                                "sceneItemEnabled": enabled})
            elif rtype == "GetSourceScreenshot":
                import base64 as _b64
                self.screenshot_for = (d.get("requestData") or {}).get("sourceName")
                data = {"imageFormat": "jpg",
                        "imageData": "data:image/jpg;base64,"
                                     + _b64.b64encode(b"\xff\xd8OBSJPEG\xff\xd9").decode()}
            elif rtype == "GetSceneItemList":
                scene = (d.get("requestData") or {}).get("sceneName")
                data = {"sceneItems": [
                    {"sourceName": name, "sceneItemId": item_id,
                     "sceneItemEnabled": enabled}
                    for name, (item_id, enabled) in (self.items.get(scene) or {}).items()]}
            elif rtype == "GetSceneItemId":
                req = d.get("requestData") or {}
                entry = (self.items.get(req.get("sceneName")) or {}).get(
                    req.get("sourceName"))
                if entry is None:
                    conn.send_json({"op": 7, "d": {
                        "requestType": rtype, "requestId": rid,
                        "requestStatus": {"result": False,
                                          "comment": "no scene item"}}})
                    return
                data = {"sceneItemId": entry[0]}
            elif rtype == "GetSceneItemEnabled":
                req = d.get("requestData") or {}
                scene = req.get("sceneName")
                item_id = req.get("sceneItemId")
                enabled = next((v[1] for v in (self.items.get(scene) or {}).values()
                                if v[0] == item_id), False)
                data = {"sceneItemEnabled": enabled}
            elif rtype in ("SaveReplayBuffer", "ToggleVirtualCam"):
                self.last_toggle = rtype
            else:
                conn.send_json({"op": 7, "d": {"requestType": rtype, "requestId": rid,
                                               "requestStatus": {"result": False,
                                                                 "comment": "unknown request"}}})
                return
            conn.send_json({"op": 7, "d": {"requestType": rtype, "requestId": rid,
                                           "requestStatus": {"result": True},
                                           "responseData": data}})

    def stop(self):
        for c in self.clients:
            c.close()
        self.server.shutdown()
        self.server.server_close()


class TestOBSClient(unittest.TestCase):
    def setUp(self):
        self.fake = FakeOBS()
        self.addCleanup(self.fake.stop)

    def test_connect_and_identify(self):
        c = OBSClient(port=self.fake.port, password=PASSWORD)
        self.addCleanup(c.close)
        c.connect()
        self.assertTrue(c.connected)

    def test_bad_password_is_reported(self):
        c = OBSClient(port=self.fake.port, password="wrong")
        with self.assertRaises(OBSError):
            c.connect()
        c.close()

    def test_missing_password_is_reported(self):
        c = OBSClient(port=self.fake.port, password="")
        with self.assertRaises(OBSError) as ctx:
            c.connect()
        self.assertIn("password", str(ctx.exception))
        c.close()

    def test_request_roundtrip(self):
        c = OBSClient(port=self.fake.port, password=PASSWORD).connect()
        self.addCleanup(c.close)
        data = c.request("GetRecordStatus")
        self.assertEqual(data["outputActive"], False)

    def test_toggle_record(self):
        c = OBSClient(port=self.fake.port, password=PASSWORD).connect()
        self.addCleanup(c.close)
        c.toggle_record()
        self.assertTrue(self.fake.recording)
        c.toggle_record()
        self.assertFalse(self.fake.recording)

    def test_status_summary(self):
        c = OBSClient(port=self.fake.port, password=PASSWORD).connect()
        self.addCleanup(c.close)
        st = c.status()
        self.assertEqual(st, {"recording": False, "streaming": False, "scene": "Main"})

    def test_scene_change(self):
        c = OBSClient(port=self.fake.port, password=PASSWORD).connect()
        self.addCleanup(c.close)
        c.request("SetCurrentProgramScene", {"sceneName": "Gameplay"})
        self.assertEqual(self.fake.scene, "Gameplay")

    def test_unknown_request_raises(self):
        c = OBSClient(port=self.fake.port, password=PASSWORD).connect()
        self.addCleanup(c.close)
        with self.assertRaises(OBSError) as ctx:
            c.request("DoesNotExist")
        self.assertIn("unknown request", str(ctx.exception))

    def test_no_auth_server(self):
        fake = FakeOBS(require_auth=False)
        self.addCleanup(fake.stop)
        c = OBSClient(port=fake.port, password="").connect()
        self.addCleanup(c.close)
        self.assertTrue(c.connected)


class _Runtime:
    """The OBS actions take their connection details from global settings."""

    def __init__(self, port, password=PASSWORD):
        self._cfg = {"host": "127.0.0.1", "port": port, "password": password}

    def obs_settings(self):
        return self._cfg


class TestOBSAction(unittest.TestCase):
    """The OBS built-ins end to end, through a FakeOBS."""

    def setUp(self):
        self.fake = FakeOBS()
        self.addCleanup(self.fake.stop)
        self.rt = _Runtime(self.fake.port)

    def test_record_toggle_action_updates_title(self):
        from webdeck import actions
        out = actions.get("obs.record.toggle").run({}, self.rt, 0)
        self.assertEqual(out.get("flash"), "ok", out)
        self.assertTrue(self.fake.recording)
        self.assertEqual(out.get("title"), "REC")

        out = actions.get("obs.record.toggle").run({}, self.rt, 0)
        self.assertFalse(self.fake.recording)
        self.assertEqual(out.get("title"), "rec")

    def test_action_reports_connection_failure(self):
        from webdeck import actions
        dead = _Runtime(9, password="")
        out = actions.get("obs.record.toggle").run({}, dead, 0)
        self.assertEqual(out.get("flash"), "alert")
        self.assertIn("OBS", out.get("log", ""))

    def test_scene_action(self):
        from webdeck import actions
        out = actions.get("obs.scene.set").run({"scene": "Intro"}, self.rt, 0)
        self.assertEqual(out.get("flash"), "ok", out)
        self.assertEqual(self.fake.scene, "Intro")
        self.assertEqual(out.get("title"), "Intro")


if __name__ == "__main__":
    unittest.main(verbosity=2)
