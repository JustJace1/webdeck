"""PTZ camera control: VISCA over IP and PTZOptics HTTP CGI.

Both transports are exercised against fake servers that record what arrived, so
the byte-level protocol is verified without a camera in the room.
"""

import json
import os
import socket
import sys
import threading
import time
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from webdeck import ptz                                   # noqa: E402


class FakeVisca:
    """UDP listener that records VISCA-over-IP frames and can reply."""

    def __init__(self, reply=None):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.frames = []
        self.reply = reply
        self._running = True
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        self.sock.settimeout(0.2)
        while self._running:
            try:
                data, addr = self.sock.recvfrom(1024)
            except (socket.timeout, OSError):
                continue
            self.frames.append(data)
            if self.reply:
                try:
                    self.sock.sendto(self.reply, addr)
                except OSError:
                    pass

    def payloads(self):
        """The VISCA payload of each frame (strip the 8-byte IP header)."""
        return [f[8:] for f in self.frames]

    def close(self):
        self._running = False
        self.sock.close()


class FakeHTTPCamera:
    """HTTP server that records the CGI paths PTZOptics cameras receive."""

    def __init__(self, imageattr="bright=7\r\ncontrast=8\r\nsaturation=8",
                 fail_ptzctrl=False, user="", password=""):
        self.paths = []
        self.imageattr = imageattr
        self.fail_ptzctrl = fail_ptzctrl
        self.user = user
        self.password = password
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                outer.paths.append(self.path)
                if outer.user or outer.password:
                    import base64 as _b64
                    want = ("Basic " + _b64.b64encode(
                        f"{outer.user}:{outer.password}".encode()).decode())
                    if self.headers.get("Authorization") != want:
                        self.send_response(401)
                        self.send_header("WWW-Authenticate", 'Basic realm="cam"')
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                if outer.fail_ptzctrl and "ptzctrl" in self.path:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if "get_imageattr" in self.path:
                    body = outer.imageattr.encode()
                elif "snapshot" in self.path:
                    body = b"\xff\xd8FAKEJPEG\xff\xd9"
                else:
                    body = b"ok"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class ViscaCase(unittest.TestCase):
    def setUp(self):
        self.fake = FakeVisca()
        self.addCleanup(self.fake.close)
        self.cam = ptz.Camera("127.0.0.1", self.fake.port, "visa-ip", timeout=0.5)

    def wait_frames(self, n=1, timeout=3):
        deadline = time.time() + timeout
        while time.time() < deadline and len(self.fake.frames) < n:
            time.sleep(0.01)
        return self.fake.payloads()


class TestVisca(ViscaCase):
    def test_frame_header(self):
        self.cam.home()
        frames = self.wait_frames()
        self.assertEqual(len(frames), 1)
        header = self.fake.frames[0][:8]
        self.assertEqual(header[0], 0x01)              # VISCA over IP
        self.assertEqual(header[1], 0x00)              # command
        self.assertEqual(int.from_bytes(header[2:4], "big"), 5)   # payload len

    def test_preset_recall(self):
        self.cam.preset_recall(3)
        payload = self.wait_frames()[0]
        self.assertEqual(payload, bytes([0x81, 0x01, 0x04, 0x3F, 0x02, 0x03, 0xFF]))

    def test_preset_set(self):
        self.cam.preset_set(7)
        self.assertEqual(self.wait_frames()[0],
                         bytes([0x81, 0x01, 0x04, 0x3F, 0x01, 0x07, 0xFF]))

    def test_preset_is_clamped(self):
        self.cam.preset_recall(999)
        self.assertEqual(self.wait_frames()[0][5], 254)

    def test_home(self):
        self.cam.home()
        self.assertEqual(self.wait_frames()[0], bytes([0x81, 0x01, 0x06, 0x04, 0xFF]))

    def test_pan_left(self):
        self.cam.pan_tilt("left", pan_speed=10)
        payload = self.wait_frames()[0]
        self.assertEqual(payload[:4], bytes([0x81, 0x01, 0x06, 0x01]))
        self.assertEqual(payload[4], 10)               # pan speed
        self.assertEqual(payload[5], 0)                # no tilt speed
        self.assertEqual(payload[6], 0x01)             # left
        self.assertEqual(payload[7], 0x03)             # tilt stop
        self.assertEqual(payload[8], 0xFF)

    def test_pan_upright(self):
        self.cam.pan_tilt("upright", pan_speed=12, tilt_speed=6)
        payload = self.wait_frames()[0]
        self.assertEqual(payload[4], 12)
        self.assertEqual(payload[5], 6)
        self.assertEqual(payload[6], 0x02)             # right
        self.assertEqual(payload[7], 0x01)             # up

    def test_zoom_in_and_stop(self):
        self.cam.zoom("in", speed=4)
        self.cam.zoom("stop")
        first, second = self.wait_frames(2)[:2]
        self.assertEqual(first, bytes([0x81, 0x01, 0x04, 0x07, 0x24, 0xFF]))
        self.assertEqual(second, bytes([0x81, 0x01, 0x04, 0x07, 0x00, 0xFF]))

    def test_zoom_out(self):
        self.cam.zoom("out", speed=7)
        self.assertEqual(self.wait_frames()[0],
                         bytes([0x81, 0x01, 0x04, 0x07, 0x37, 0xFF]))

    def test_focus_modes(self):
        self.cam.focus("auto")
        self.cam.focus("manual")
        auto, manual = self.wait_frames(2)[:2]
        self.assertEqual(auto, bytes([0x81, 0x01, 0x04, 0x38, 0x02, 0xFF]))
        self.assertEqual(manual, bytes([0x81, 0x01, 0x04, 0x38, 0x03, 0xFF]))

    def test_nudge_sends_stop(self):
        self.cam.nudge("right", duration_ms=80)
        frames = self.wait_frames(2)
        self.assertEqual(frames[0][6], 0x02)           # right
        self.assertEqual(frames[1], bytes([0x81, 0x01, 0x06, 0x01, 0, 0, 3, 3, 0xFF]))

    def test_probe_without_reply(self):
        info = self.cam.probe()
        self.assertFalse(info["ok"])
        self.assertIn("no reply", info["error"])

    def test_probe_with_reply(self):
        fake = FakeVisca(reply=b"\x01\x11\x00\x0b" + b"\x00" * 4
                         + b"\x90\x50\x01\x02\x03\x04\x05\xFF")
        self.addCleanup(fake.close)
        cam = ptz.Camera("127.0.0.1", fake.port, "visa-ip", timeout=0.5)
        info = cam.probe()
        self.assertTrue(info["ok"], info)
        self.assertIn("90 50", info["reply"])


class TestHTTPCamera(unittest.TestCase):
    def setUp(self):
        self.fake = FakeHTTPCamera()
        self.addCleanup(self.fake.close)
        self.cam = ptz.Camera("127.0.0.1", self.fake.port, "http", timeout=6)

    def last(self):
        deadline = time.time() + 3
        while time.time() < deadline and not self.fake.paths:
            time.sleep(0.02)
        return self.fake.paths[-1] if self.fake.paths else ""

    def test_preset_recall(self):
        self.cam.preset_recall(2)
        self.assertIn("/cgi-bin/ptzctrl.cgi?ptzcmd&poscall&2", self.last())

    def test_preset_set(self):
        self.cam.preset_set(5)
        self.assertIn("posset&5", self.last())

    def test_home(self):
        self.cam.home()
        self.assertIn("ptzcmd&home", self.last())

    def test_move_carries_speeds(self):
        self.cam.pan_tilt("left", pan_speed=9, tilt_speed=7)
        self.assertIn("ptzcmd&left&9&7", self.last())

    def test_zoom(self):
        self.cam.zoom("in")
        self.assertIn("zoom_in", self.last())

    def test_probe(self):
        info = self.cam.probe()
        self.assertTrue(info["ok"], info)
        self.assertEqual(info["status"], 200)


class TestExposureAndTracking(unittest.TestCase):
    def setUp(self):
        ptz._bright_cache.clear()
        ptz._bright_at.clear()
        ptz._track_cache.clear()

    # -- VISCA ------------------------------------------------------------
    def test_visca_exposure_steps(self):
        fake = FakeVisca()
        self.addCleanup(fake.close)
        cam = ptz.Camera("127.0.0.1", fake.port, "visa-ip", timeout=0.5)
        cam.exposure_comp("up")
        cam.exposure_comp("down")
        cam.exposure_comp("reset")
        deadline = time.time() + 3
        while time.time() < deadline and len(fake.frames) < 3:
            time.sleep(0.01)
        up, down, reset = fake.payloads()[:3]
        self.assertEqual(up, bytes([0x81, 0x01, 0x04, 0x0E, 0x02, 0xFF]))
        self.assertEqual(down, bytes([0x81, 0x01, 0x04, 0x0E, 0x03, 0xFF]))
        self.assertEqual(reset, bytes([0x81, 0x01, 0x04, 0x0E, 0x00, 0xFF]))

    def test_visca_rejects_bad_direction(self):
        fake = FakeVisca()
        self.addCleanup(fake.close)
        cam = ptz.Camera("127.0.0.1", fake.port, "visa-ip", timeout=0.5)
        with self.assertRaises(ptz.PTZError):
            cam.exposure_comp("sideways")

    # -- HTTP -------------------------------------------------------------
    def camera(self, **kw):
        fake = FakeHTTPCamera(**kw)
        self.addCleanup(fake.close)
        return fake, ptz.Camera("127.0.0.1", fake.port, "http", timeout=6)

    def wait(self, fake, n=1):
        deadline = time.time() + 3
        while time.time() < deadline and len(fake.paths) < n:
            time.sleep(0.02)
        return fake.paths

    def test_http_exposure_reads_then_writes(self):
        fake, cam = self.camera(imageattr="bright=7")
        res = cam.exposure_comp("up")
        self.assertEqual(res["level"], 8)
        paths = self.wait(fake, 2)
        self.assertTrue(any("get_imageattr" in p for p in paths), paths)
        self.assertTrue(any("post_image_value&bright&8" in p for p in paths), paths)

    def test_http_exposure_uses_cache_between_presses(self):
        fake, cam = self.camera(imageattr="bright=7")
        cam.exposure_comp("down")          # 6
        cam.exposure_comp("down")          # 5 (cache, not 6 again)
        posts = [p for p in self.wait(fake, 4) if "post_image_value" in p]
        self.assertTrue(any(p.endswith("bright&6") for p in posts), posts)
        self.assertTrue(any(p.endswith("bright&5") for p in posts), posts)

    def test_http_exposure_clamps(self):
        fake, cam = self.camera(imageattr="bright=14")
        self.assertEqual(cam.exposure_comp("up")["level"], 14)
        fake2, cam2 = self.camera(imageattr="bright=0")
        self.assertEqual(cam2.exposure_comp("down")["level"], 0)

    def test_http_exposure_step_size(self):
        fake, cam = self.camera(imageattr="bright=7")
        self.assertEqual(cam.exposure_comp("up", step=3)["level"], 10)

    def test_http_exposure_reset(self):
        fake, cam = self.camera(imageattr="bright=1")
        self.assertEqual(cam.exposure_comp("reset")["level"], 7)
        self.assertTrue(any("post_image_value&bright&7" in p for p in self.wait(fake, 1)))

    def test_http_exposure_without_readable_attr_still_moves(self):
        fake, cam = self.camera(imageattr="nothing useful here")
        res = cam.exposure_comp("up")
        self.assertEqual(res["level"], 8)          # falls back to the midpoint

    # -- auto tracking ----------------------------------------------------
    def test_autotrack_on_and_off(self):
        fake, cam = self.camera()
        self.assertEqual(cam.autotrack("on")["mode"], "on")
        self.assertEqual(cam.autotrack("off")["mode"], "off")
        paths = self.wait(fake, 2)
        self.assertTrue(any("ptzctrl.cgi?post_image_value&autotrack&2" in p for p in paths), paths)
        self.assertTrue(any("ptzctrl.cgi?post_image_value&autotrack&3" in p for p in paths), paths)

    def test_autotrack_toggle_flips(self):
        fake, cam = self.camera()
        self.assertEqual(cam.autotrack("toggle")["mode"], "on")
        self.assertEqual(cam.autotrack("toggle")["mode"], "off")
        self.assertEqual(cam.autotrack("toggle")["mode"], "on")

    def test_autotrack_falls_back_to_param_cgi(self):
        fake, cam = self.camera(fail_ptzctrl=True)
        self.assertEqual(cam.autotrack("on")["mode"], "on")
        paths = self.wait(fake, 2)
        self.assertTrue(any("ptzctrl.cgi" in p for p in paths), paths)
        self.assertTrue(any("param.cgi?post_image_value&autotrack&2" in p for p in paths), paths)

    def test_autotrack_reports_failure(self):
        fake, cam = self.camera(fail_ptzctrl=True)
        # make the param.cgi fallback fail too
        fake.fail_ptzctrl = True
        cam2 = ptz.Camera("127.0.0.1", 1, "http", timeout=0.4)   # nothing there
        with self.assertRaises(ptz.PTZError):
            cam2.autotrack("on")

    def test_autotrack_uses_web_port_when_moving_over_visca(self):
        fake, _ = self.camera()
        cam = ptz.Camera("127.0.0.1", 52381, "visa-ip", timeout=6,
                         web_port=fake.port)
        cam.autotrack("on")
        self.assertTrue(any("autotrack&2" in p for p in self.wait(fake, 1)))


class TestHold(unittest.TestCase):
    """Press-and-hold movement: keyDown moves, keyUp stops."""

    def setUp(self):
        from webdeck import actions
        actions._held.clear()
        ptz._bright_cache.clear()
        ptz._track_cache.clear()

    class R:
        def __init__(self, settings):
            self._s = settings

        def ptz_settings(self):
            return self._s

    def wait(self, fake, n=1, timeout=3):
        deadline = time.time() + timeout
        while time.time() < deadline and len(fake.frames if hasattr(fake, "frames") else fake.paths) < n:
            time.sleep(0.01)
        return fake

    def test_visca_hold_moves_then_stops(self):
        from webdeck import actions
        fake = FakeVisca()
        self.addCleanup(fake.close)
        rt = self.R({"host": "127.0.0.1", "port": fake.port, "protocol": "visa-ip"})
        out = actions.get("ptz.move").run(
            {"direction": "right", "pan_speed": 12, "tilt_speed": 6}, rt, "k1")
        self.assertEqual(out["flash"], "ok", out)
        self.assertIn("holding right", out["log"])
        self.wait(fake)
        payload = fake.payloads()[0]
        self.assertEqual(payload[:4], bytes([0x81, 0x01, 0x06, 0x01]))
        self.assertEqual(payload[4], 12)
        self.assertEqual(payload[6], 0x02)          # right

        out = actions.get("ptz.move").release({}, rt, "k1")
        self.assertIn("stopped", out["log"])
        deadline = time.time() + 3
        while time.time() < deadline and len(fake.frames) < 2:
            time.sleep(0.01)
        self.assertEqual(fake.payloads()[1],
                         bytes([0x81, 0x01, 0x06, 0x01, 0, 0, 3, 3, 0xFF]))

    def test_http_hold_moves_then_stops(self):
        from webdeck import actions
        fake = FakeHTTPCamera()
        self.addCleanup(fake.close)
        rt = self.R({"host": "127.0.0.1", "port": fake.port, "protocol": "http"})
        actions.get("ptz.move").run({"direction": "left", "pan_speed": 9,
                                     "tilt_speed": 7}, rt, "k2")
        actions.get("ptz.move").release({"direction": "left"}, rt, "k2")
        deadline = time.time() + 3
        while time.time() < deadline and len(fake.paths) < 2:
            time.sleep(0.02)
        self.assertTrue(any("left&9&7" in p for p in fake.paths), fake.paths)
        self.assertTrue(any("ptz_stop" in p for p in fake.paths), fake.paths)

    def test_nudge_mode_is_still_a_fixed_step(self):
        from webdeck import actions
        fake = FakeHTTPCamera()
        self.addCleanup(fake.close)
        rt = self.R({"host": "127.0.0.1", "port": fake.port, "protocol": "http"})
        out = actions.get("ptz.move").run({"direction": "up", "mode": "nudge",
                                           "duration": 90}, rt, "k3")
        self.assertEqual(out["flash"], "ok")
        self.assertNotIn("k3", actions._held)
        deadline = time.time() + 3
        while time.time() < deadline and len([p for p in fake.paths if "ptz_stop" in p]) < 1:
            time.sleep(0.02)
        self.assertTrue(any("ptz_stop" in p for p in fake.paths), fake.paths)

    def test_release_does_not_cut_a_nudge_short(self):
        from webdeck import actions
        fake = FakeHTTPCamera()
        self.addCleanup(fake.close)
        rt = self.R({"host": "127.0.0.1", "port": fake.port, "protocol": "http"})
        out = actions.get("ptz.move").run({"direction": "up", "mode": "nudge",
                                           "duration": 400}, rt, "n1")
        self.assertEqual(out["flash"], "ok")
        time.sleep(0.05)
        actions.get("ptz.move").release({"mode": "nudge"}, rt, "n1")
        stops = [p for p in fake.paths if "ptz_stop" in p]
        self.assertEqual(stops, [], "keyUp must not stop a timed nudge early")
        deadline = time.time() + 3
        while time.time() < deadline and not any("ptz_stop" in p for p in fake.paths):
            time.sleep(0.02)
        self.assertTrue(any("ptz_stop" in p for p in fake.paths), fake.paths)

    def test_watchdog_stops_a_key_that_is_never_released(self):
        from webdeck import actions
        fake = FakeHTTPCamera()
        self.addCleanup(fake.close)
        rt = self.R({"host": "127.0.0.1", "port": fake.port, "protocol": "http"})
        original = actions.HOLD_WATCHDOG_SECONDS
        actions.HOLD_WATCHDOG_SECONDS = 0.3
        try:
            actions.get("ptz.move").run({"direction": "right"}, rt, "k4")
            deadline = time.time() + 3
            while time.time() < deadline and not any("ptz_stop" in p for p in fake.paths):
                time.sleep(0.02)
            self.assertTrue(any("ptz_stop" in p for p in fake.paths), fake.paths)
            self.assertNotIn("k4", actions._held)
        finally:
            actions.HOLD_WATCHDOG_SECONDS = original

    def test_release_without_a_held_key_still_stops(self):
        from webdeck import actions
        fake = FakeHTTPCamera()
        self.addCleanup(fake.close)
        rt = self.R({"host": "127.0.0.1", "port": fake.port, "protocol": "http"})
        out = actions.get("ptz.move").release({"camera": 1}, rt, "never-pressed")
        self.assertIn("stopped", out["log"])
        deadline = time.time() + 3
        while time.time() < deadline and not fake.paths:
            time.sleep(0.02)
        self.assertTrue(any("ptz_stop" in p for p in fake.paths), fake.paths)

    def test_zoom_hold_uses_the_zoom_stop(self):
        from webdeck import actions
        fake = FakeVisca()
        self.addCleanup(fake.close)
        rt = self.R({"host": "127.0.0.1", "port": fake.port, "protocol": "visa-ip"})
        actions.get("ptz.zoom").run({"direction": "in", "speed": 5}, rt, "z1")
        actions.get("ptz.zoom").release({}, rt, "z1")
        deadline = time.time() + 3
        while time.time() < deadline and len(fake.frames) < 2:
            time.sleep(0.01)
        start, stop = fake.payloads()[:2]
        self.assertEqual(start, bytes([0x81, 0x01, 0x04, 0x07, 0x25, 0xFF]))
        self.assertEqual(stop, bytes([0x81, 0x01, 0x04, 0x07, 0x00, 0xFF]))

    def test_runtime_press_and_release_reach_the_camera(self):
        """The whole path: WS keyDown/keyUp -> runtime.press -> action."""
        import shutil
        import tempfile
        from webdeck import actions as actions_mod
        from webdeck.plugins import PluginManager
        from webdeck.runtime import Runtime

        fake = FakeHTTPCamera()
        self.addCleanup(fake.close)
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        rt = Runtime(os.path.join(tmp, "p.json"),
                     PluginManager(lambda: 1, extra_dirs=[]))
        rt.update_global_settings({"ptz": {"cameras": [
            {"host": "127.0.0.1", "port": fake.port, "protocol": "http"}]}})
        deck_id = rt.deck()["id"]
        rt.set_key(deck_id, 0, [], 0, {"kind": "builtin", "action": "ptz.move",
                                       "settings": {"direction": "right",
                                                    "mode": "hold"}})
        key_id = rt.deck(deck_id)["pages"][0]["keys"][0]["id"]
        rt.press(key_id, True)
        time.sleep(0.15)
        rt.press(key_id, False)
        deadline = time.time() + 3
        while time.time() < deadline and not any("ptz_stop" in p for p in fake.paths):
            time.sleep(0.02)
        self.assertTrue(any("right&" in p for p in fake.paths), fake.paths)
        self.assertTrue(any("ptz_stop" in p for p in fake.paths), fake.paths)
        inst = rt.deck(deck_id)["pages"][0]["keys"][0]
        self.assertIn("stopped", inst["last"])
        self.assertEqual(actions_mod._held, {})

    def test_hold_is_declared_and_non_hold_actions_ignore_keyup(self):
        from webdeck import actions
        self.assertTrue(actions.get("ptz.move").holds)
        self.assertTrue(actions.get("ptz.zoom").holds)
        self.assertFalse(actions.get("ptz.home").holds)
        fake = FakeHTTPCamera()
        self.addCleanup(fake.close)
        rt = self.R({"host": "127.0.0.1", "port": fake.port, "protocol": "http"})
        self.assertEqual(actions.get("ptz.home").release({}, rt, "x"), {})


class TestActions(unittest.TestCase):
    """The built-in actions wired to a runtime's global PTZ settings."""

    class R:
        def __init__(self, ptz_settings):
            self._p = ptz_settings

        def ptz_settings(self):
            return self._p

    def test_preset_action(self):
        fake = FakeHTTPCamera()
        self.addCleanup(fake.close)
        from webdeck import actions
        rt = self.R({"host": "127.0.0.1", "port": fake.port, "protocol": "http"})
        out = actions.get("ptz.preset").run({"preset": 4}, rt, 0)
        self.assertEqual(out["flash"], "ok", out)
        self.assertEqual(out["title"], "P4")
        self.assertTrue(any("poscall&4" in p for p in fake.paths))

    def test_snap_focus_action_visca(self):
        fake = FakeVisca()
        self.addCleanup(fake.close)
        from webdeck import actions
        rt = self.R({"host": "127.0.0.1", "port": fake.port, "protocol": "visa-ip"})
        out = actions.get("ptz.focus.snap").run({}, rt, 0)
        self.assertEqual(out["flash"], "ok", out)
        deadline = time.time() + 3
        while time.time() < deadline and not fake.frames:
            time.sleep(0.01)
        self.assertEqual(fake.payloads()[-1],
                         bytes([0x81, 0x01, 0x04, 0x18, 0x01, 0xFF]))

    def test_snap_focus_action_http(self):
        fake = FakeHTTPCamera()
        self.addCleanup(fake.close)
        from webdeck import actions
        rt = self.R({"host": "127.0.0.1", "port": fake.port, "protocol": "http"})
        out = actions.get("ptz.focus.snap").run({"camera": 1}, rt, 0)
        self.assertEqual(out["flash"], "ok", out)
        self.assertIn("focusone", out["log"])
        self.assertTrue(any("focusone" in p for p in fake.paths), fake.paths)

    def test_focus_action_snap_mode_does_the_same_thing(self):
        fake = FakeHTTPCamera()
        self.addCleanup(fake.close)
        from webdeck import actions
        rt = self.R({"host": "127.0.0.1", "port": fake.port, "protocol": "http"})
        out = actions.get("ptz.focus").run({"mode": "snap"}, rt, 0)
        self.assertEqual(out["flash"], "ok", out)
        self.assertIn("focusone", " ".join(fake.paths))

    def test_snap_focus_falls_through_when_a_path_is_missing(self):
        fake = FakeHTTPCamera(fail_ptzctrl=True)
        self.addCleanup(fake.close)
        camera = ptz.Camera("127.0.0.1", fake.port, "http", timeout=6)
        result = camera.snap_focus()
        self.assertIn("param.cgi", result["command"])
        self.assertTrue(any("param.cgi" in p for p in fake.paths))

    def test_snap_focus_reports_a_camera_that_ignores_it(self):
        fake = FakeHTTPCamera(fail_ptzctrl=True)
        self.addCleanup(fake.close)
        camera = ptz.Camera("127.0.0.1", fake.port, "http", timeout=6)
        # every candidate lives on ptzctrl or param; break param too
        camera.SNAP_FOCUS_CGI = (("/cgi-bin/ptzctrl.cgi", "ptzcmd&focusone"),)
        with self.assertRaises(ptz.PTZError):
            camera.snap_focus()

    def test_home_action_visca(self):
        fake = FakeVisca()
        self.addCleanup(fake.close)
        from webdeck import actions
        rt = self.R({"host": "127.0.0.1", "port": fake.port, "protocol": "visa-ip"})
        out = actions.get("ptz.home").run({}, rt, 0)
        self.assertEqual(out["flash"], "ok", out)
        deadline = time.time() + 3
        while time.time() < deadline and not fake.frames:
            time.sleep(0.01)
        self.assertEqual(fake.payloads()[0], bytes([0x81, 0x01, 0x06, 0x04, 0xFF]))

    def test_unreachable_camera_reports_alert(self):
        from webdeck import actions
        rt = self.R({"host": "127.0.0.1", "port": 9, "protocol": "http"})
        out = actions.get("ptz.preset").run({"preset": 1}, rt, 0)
        self.assertEqual(out["flash"], "alert")
        self.assertIn("PTZ", out["log"])

    def test_no_host_configured(self):
        from webdeck import actions
        rt = self.R({"host": "", "port": "", "protocol": "visa-ip"})
        out = actions.get("ptz.home").run({}, rt, 0)
        self.assertEqual(out["flash"], "alert")
        self.assertIn("camera 1 isn't set up", out["log"])
        self.assertIn("Settings ▸ PTZ", out["log"])

    # -- several cameras --------------------------------------------------
    class MultiR:
        def __init__(self, cameras):
            self.cams = cameras

        def ptz_camera(self, number=1):
            return self.cams[number - 1] if 0 < number <= len(self.cams) else {}

    def test_action_targets_the_chosen_camera(self):
        from webdeck import actions
        one, two = FakeHTTPCamera(), FakeHTTPCamera()
        self.addCleanup(one.close); self.addCleanup(two.close)
        rt = self.MultiR([
            {"host": "127.0.0.1", "port": one.port, "protocol": "http"},
            {"host": "127.0.0.1", "port": two.port, "protocol": "http"},
        ])
        out = actions.get("ptz.preset").run({"preset": 3, "camera": 2}, rt, 0)
        self.assertEqual(out["flash"], "ok", out)
        deadline = time.time() + 3
        while time.time() < deadline and not (one.paths or two.paths):
            time.sleep(0.02)
        self.assertEqual(one.paths, [], "camera 1 should not have been touched")
        self.assertTrue(any("poscall&3" in p for p in two.paths), two.paths)

    def test_unset_camera_number_fails_clearly(self):
        from webdeck import actions
        rt = self.MultiR([{"host": "127.0.0.1", "port": 9, "protocol": "http"}])
        out = actions.get("ptz.home").run({"camera": 3}, rt, 0)
        self.assertEqual(out["flash"], "alert")
        self.assertIn("camera 3 isn't set up", out["log"])

    def test_camera_number_is_clamped_to_five(self):
        from webdeck import actions
        one = FakeHTTPCamera()
        self.addCleanup(one.close)
        rt = self.MultiR([{"host": "127.0.0.1", "port": one.port, "protocol": "http"}])
        out = actions.get("ptz.home").run({"camera": 99}, rt, 0)
        self.assertEqual(out["flash"], "alert")
        self.assertIn("camera 5", out["log"])

    def test_every_ptz_action_has_a_camera_field(self):
        from webdeck import actions
        for action in ("ptz.preset", "ptz.preset.save", "ptz.home", "ptz.move",
                       "ptz.zoom", "ptz.focus", "ptz.tracking", "ptz.exposure"):
            fields = actions.get(action).to_json()["fields"]
            self.assertEqual(fields[0]["name"], "camera", action)

    def test_tracking_action(self):
        fake = FakeHTTPCamera()
        self.addCleanup(fake.close)
        ptz._track_cache.clear()
        from webdeck import actions
        rt = self.R({"host": "127.0.0.1", "port": fake.port, "protocol": "http"})
        out = actions.get("ptz.tracking").run({"mode": "on"}, rt, 0)
        self.assertEqual(out["flash"], "ok", out)
        self.assertEqual(out["title"], "TRACK on")
        self.assertIn("auto tracking on", out["log"])

    def test_exposure_action(self):
        fake = FakeHTTPCamera(imageattr="bright=7")
        self.addCleanup(fake.close)
        ptz._bright_cache.clear()
        ptz._bright_at.clear()
        from webdeck import actions
        rt = self.R({"host": "127.0.0.1", "port": fake.port, "protocol": "http"})
        out = actions.get("ptz.exposure").run({"direction": "up"}, rt, 0)
        self.assertEqual(out["flash"], "ok", out)
        self.assertEqual(out["title"], "exp +")
        self.assertIn("→ 8", out["log"])
        out = actions.get("ptz.exposure").run({"direction": "down"}, rt, 0)
        self.assertEqual(out["title"], "exp −")
        self.assertIn("→ 7", out["log"])

    def test_titles(self):
        from webdeck import actions
        self.assertEqual(actions.get("ptz.preset").to_json()["name"], "PTZ: Preset")
        self.assertIn("ptz.move", {b["id"] for b in actions.catalogue()})

        class RT:
            def ptz_settings(self):
                return {}

        # default titles come from the settings of each action
        from webdeck.runtime import Runtime
        import tempfile, shutil
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        from webdeck.plugins import PluginManager
        rt = Runtime(os.path.join(tmp, "p.json"), PluginManager(lambda: 1, extra_dirs=[]))
        deck_id = rt.deck()["id"]
        rt.set_key(deck_id, 0, [], 0, {"kind": "builtin", "action": "ptz.preset"})
        rt.update_key_settings(deck_id, 0, [], 0, {"preset": 6})
        key = rt.deck(deck_id)["pages"][0]["keys"][0]
        self.assertEqual(key["title"], "P6")

        # the state the browser gets carries the camera number for the label
        rt.update_key_settings(deck_id, 0, [], 0, {"preset": 6, "camera": 3})
        view = rt.key_view(rt.deck(deck_id)["pages"][0]["keys"][0])
        self.assertEqual(view["cam"], 3)
        rt.set_key(deck_id, 0, [], 1, {"kind": "builtin", "action": "label"})
        plain = rt.key_view(rt.deck(deck_id)["pages"][0]["keys"][1])
        self.assertNotIn("cam", plain)


if __name__ == "__main__":
    unittest.main(verbosity=2)
