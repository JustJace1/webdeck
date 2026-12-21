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

    def __init__(self):
        self.paths = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                outer.paths.append(self.path)
                body = b"ok" if "ptzctrl" in self.path else b"Detect=1"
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
        self.cam = ptz.Camera("127.0.0.1", self.fake.port, "http", timeout=2)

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
        self.assertIn("no camera host", out["log"])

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
