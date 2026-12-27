"""Camera preview tiles: stills from OBS sources and PTZ cameras, proxied."""

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

from test_obs import FakeOBS                                  # noqa: E402
from test_ptz import FakeHTTPCamera                           # noqa: E402
from webdeck import obs, ptz                                  # noqa: E402
from webdeck.plugins import PluginManager                     # noqa: E402
from webdeck.runtime import Runtime                           # noqa: E402
from webdeck.server import App                                # noqa: E402

JPEG = b"\xff\xd8"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.rt = Runtime(os.path.join(self.tmp, "p.json"),
                          PluginManager(lambda: 1, extra_dirs=[]))


class TestAuth(Base):
    def test_snapshot_with_credentials(self):
        ptz.reset_snapshot_cache()
        cam = FakeHTTPCamera(user="admin", password="secret")
        self.addCleanup(cam.close)
        # without the password the camera answers 401 and we say so
        bare = ptz.Camera("127.0.0.1", cam.port, "http", timeout=6)
        with self.assertRaises(ptz.PTZError) as caught:
            bare.snapshot()
        self.assertIn("401", str(caught.exception))
        self.assertIn("login", str(caught.exception))

        good = ptz.Camera("127.0.0.1", cam.port, "http", timeout=6,
                          user="admin", password="secret")
        self.assertTrue(good.snapshot().startswith(JPEG))

    def test_credentials_come_from_the_camera_settings(self):
        settings = {"host": "127.0.0.1", "port": 1, "protocol": "http",
                    "user": "operator", "password": "hunter2"}
        camera = ptz.camera_for(settings)
        self.assertEqual(camera.user, "operator")
        self.assertEqual(camera.password, "hunter2")

    def test_view_frame_uses_the_camera_password(self):
        cam = FakeHTTPCamera(user="admin", password="secret")
        self.addCleanup(cam.close)
        self.rt.update_global_settings({"ptz": {"cameras": [
            {"host": "127.0.0.1", "port": cam.port, "protocol": "http",
             "web_port": cam.port, "user": "admin", "password": "secret"}]},
            "views": {"tiles": [{"label": "Cam", "kind": "ptz", "target": "1"}]}})
        self.assertTrue(self.rt.view_frame(0).startswith(JPEG))


class TestStills(Base):
    def test_ptz_snapshot_returns_jpeg(self):
        cam = FakeHTTPCamera()
        self.addCleanup(cam.close)
        client = ptz.Camera("127.0.0.1", cam.port, "http", timeout=6)
        data = client.snapshot()
        self.assertTrue(data.startswith(JPEG), data[:8])
        self.assertTrue(any("snapshot" in p for p in cam.paths), cam.paths)

    def test_program_preview_follows_the_live_scene(self):
        fake = FakeOBS(password="", require_auth=False)
        self.addCleanup(fake.close)
        fake.scene = "Slides"
        data = obs.program_screenshot("127.0.0.1", fake.port, "", width=320)
        self.assertTrue(data.startswith(b"\xff\xd8"))
        self.assertEqual(fake.screenshot_for, "Slides")
        # switch what's live and the preview follows without a config change
        obs.OBSClient("127.0.0.1", fake.port, "").connect().request(
            "SetCurrentProgramScene", {"sceneName": "Gameplay"})
        obs.reset_clients() if hasattr(obs, "reset_clients") else None
        ptz.reset_snapshot_cache()
        obs.program_screenshot("127.0.0.1", fake.port, "", width=320)
        self.assertEqual(fake.screenshot_for, "Gameplay")

    def test_program_tile_needs_no_target(self):
        fake = FakeOBS(password="", require_auth=False)
        self.addCleanup(fake.close)
        fake.scene = "Main"
        rt = Runtime(os.path.join(self.tmp, "p.json"), None)
        rt.update_global_settings({
            "obs": {"host": "127.0.0.1", "port": fake.port},
            "views": {"tiles": [{"label": "live", "kind": "program"}]}})
        self.assertEqual(rt.view_tiles()[0]["kind"], "program")
        self.assertTrue(rt.view_frame(0).startswith(b"\xff\xd8"))
        self.assertEqual(fake.screenshot_for, "Main")

    def test_deck_tile_is_not_polled(self):
        rt = Runtime(os.path.join(self.tmp, "d.json"), None)
        rt.update_global_settings({"views": {"tiles": [
            {"label": "deck", "kind": "deck", "target": "/main"}]}})
        self.assertEqual(rt.view_tiles()[0]["kind"], "deck")
        with self.assertRaises(ValueError):
            rt.view_frame(0)

    def test_obs_source_screenshot(self):
        fake = FakeOBS(password="", require_auth=False)
        self.addCleanup(fake.close)
        data = obs.source_screenshot("127.0.0.1", fake.port, "", "Camera", width=320)
        self.assertTrue(data.startswith(JPEG), data[:8])
        self.assertEqual(fake.screenshot_for, "Camera")

    def test_snapshot_error_names_the_paths_it_tried(self):
        client = ptz.Camera("127.0.0.1", 9, "http", timeout=0.4)
        with self.assertRaises(ptz.PTZError) as caught:
            client.snapshot()
        message = str(caught.exception)
        self.assertIn("/snapshot.jpg", message)
        self.assertIn("127.0.0.1:9", message)

    def test_snapshot_falls_back_and_remembers_the_path(self):
        fake = FakeHTTPCamera()
        self.addCleanup(fake.close)

        class OnlySnapshot(FakeHTTPCamera):
            pass

        client = ptz.Camera("127.0.0.1", fake.port, "http", timeout=6)
        ptz._snapshot_path.clear()
        ptz._snapshot_fail.clear()
        self.assertTrue(client.snapshot().startswith(JPEG))
        self.assertEqual(ptz._snapshot_path[("127.0.0.1", fake.port, "")],
                         client.SNAPSHOT_PATHS[0])

    def test_obs_screenshot_needs_a_source(self):
        with self.assertRaises(obs.OBSError):
            obs.source_screenshot("127.0.0.1", 4455, "", "")


class TestSlowCamera(Base):
    """A camera slower than the poll interval must not blank the tile."""

    def test_a_slow_still_still_arrives(self):
        import threading
        import time as _time
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class Slow(BaseHTTPRequestHandler):
            def do_GET(self):
                if "snapshot" not in self.path:
                    self.send_response(404)
                    self.end_headers()
                    return
                _time.sleep(2.5)
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(JPEG)))
                self.end_headers()
                self.wfile.write(JPEG)

            def log_message(self, *a):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Slow)
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        ptz.reset_snapshot_cache()
        camera = ptz.Camera("127.0.0.1", srv.server_address[1], "http")
        self.assertTrue(camera.snapshot().startswith(JPEG[:2]))


class TestSnapshotProbe(Base):
    def test_probe_finds_the_working_path(self):
        ptz.reset_snapshot_cache()
        fake = FakeHTTPCamera(user="admin", password="secret")
        self.addCleanup(fake.close)
        results = ptz.probe_snapshots("127.0.0.1", fake.port, user="admin",
                                      password="secret")
        working = [r for r in results if r["ok"]]
        self.assertTrue(working, results)
        self.assertEqual(working[0]["path"], "/snapshot.jpg")
        self.assertGreater(working[0]["bytes"], 0)
        # and the paths that just return text are not mistaken for stills
        self.assertTrue(any(not r["ok"] for r in results), results)

    def test_probe_explains_a_locked_camera(self):
        fake = FakeHTTPCamera(user="admin", password="secret")
        self.addCleanup(fake.close)
        results = ptz.probe_snapshots("127.0.0.1", fake.port)
        self.assertFalse(any(r["ok"] for r in results))
        self.assertTrue(all("login" in (r.get("error") or "") for r in results))

    def test_configured_path_is_tried_alone(self):
        ptz.reset_snapshot_cache()
        fake = FakeHTTPCamera()
        self.addCleanup(fake.close)
        camera = ptz.Camera("127.0.0.1", fake.port, "http", timeout=6,
                            snapshot_path="/cgi-bin/snapshot.cgi")
        self.assertTrue(camera.snapshot().startswith(JPEG))
        self.assertEqual(len([p for p in fake.paths if "snapshot" in p]), 1,
                         fake.paths)


class TestViewTiles(Base):
    def setUp(self):
        super().setUp()
        self.cam = FakeHTTPCamera()
        self.addCleanup(self.cam.close)
        self.fake = FakeOBS(password="", require_auth=False)
        self.addCleanup(self.fake.close)
        self.rt.update_global_settings({
            "obs": {"host": "127.0.0.1", "port": self.fake.port},
            "ptz": {"cameras": [{"host": "127.0.0.1", "port": self.cam.port,
                                 "protocol": "http", "web_port": self.cam.port}]},
            "views": {"tiles": [
                {"label": "Programme", "kind": "obs", "target": "Camera"},
                {"label": "Cam 1", "kind": "ptz", "target": "1"},
                {"label": "Broken", "kind": "obs", "target": ""},
            ]},
        })

    def test_tiles_round_trip(self):
        tiles = self.rt.view_tiles()
        self.assertEqual([t["label"] for t in tiles], ["Programme", "Cam 1", "Broken"])
        self.assertEqual(tiles[1]["kind"], "ptz")

    def test_tiles_are_capped(self):
        self.rt.update_global_settings({"views": {"tiles": [
            {"label": str(n), "kind": "obs", "target": f"S{n}"} for n in range(10)]}})
        self.assertEqual(len(self.rt.view_tiles()), Runtime.MAX_VIEWS)

    def test_obs_tile_frame(self):
        data = self.rt.view_frame(0)
        self.assertTrue(data.startswith(JPEG), data[:8])
        self.assertEqual(self.fake.screenshot_for, "Camera")

    def test_ptz_tile_frame(self):
        data = self.rt.view_frame(1)
        self.assertTrue(data.startswith(JPEG), data[:8])
        self.assertTrue(any("snapshot" in p for p in self.cam.paths), self.cam.paths)

    def test_tile_without_target_is_refused(self):
        with self.assertRaises(ValueError):
            self.rt.view_frame(2)

    def test_unknown_tile(self):
        with self.assertRaises(KeyError):
            self.rt.view_frame(9)

    def test_frames_are_cached_briefly(self):
        self.rt.view_frame(0)
        first = len(self.fake.requests)
        self.rt.view_frame(0)
        self.assertEqual(len(self.fake.requests), first, "second call should be cached")

    def test_obs_frame_is_fresh_on_the_next_one_second_poll(self):
        self.rt.view_frame(0)
        first = len(self.fake.requests)
        time.sleep(1.0)
        self.rt.view_frame(0)
        self.assertGreater(len(self.fake.requests), first, "a slide would look stuck")


class TestViewStatus(unittest.TestCase):
    """The wall asks why a tile is blank, so the reason lands on the tile."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        ptz.reset_snapshot_cache()
        cls.cam = FakeHTTPCamera()
        cls.app = App(port=0, config_path=os.path.join(cls.tmp, "p.json"),
                      quiet=True, watch_obs=False)
        cls.app.runtime.update_global_settings({
            "ptz": {"cameras": [{"host": "127.0.0.1", "port": cls.cam.port,
                                 "protocol": "http",
                                 "web_port": cls.cam.port}]},
            "views": {"tiles": [{"label": "ok", "kind": "ptz", "target": "1"}]}})
        cls.app.start()
        cls.base = f"http://127.0.0.1:{cls.app.http.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.app.stop()
        cls.cam.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=10) as resp:
            return json.loads(resp.read())

    def point_at(self, port):
        ptz.reset_snapshot_cache()
        self.app.runtime.update_global_settings({
            "ptz": {"cameras": [{"host": "127.0.0.1", "port": port,
                                 "protocol": "http", "web_port": port}]}})

    def test_working_tile_reports_ok(self):
        self.point_at(self.cam.port)
        self.assertTrue(self.get("/api/view-status/0")["ok"])

    def test_broken_tile_reports_the_reason(self):
        self.point_at(9)
        try:
            out = self.get("/api/view-status/0")
        finally:
            self.point_at(self.cam.port)
        self.assertFalse(out["ok"])
        self.assertTrue(out["error"].strip())
        self.assertIn("127.0.0.1", out["error"])


class TestStreams(unittest.TestCase):
    """MJPEG proxying and the RTSP relay (with a stand-in for ffmpeg)."""

    @classmethod
    def setUpClass(cls):
        import importlib
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        cls.tmp = tempfile.mkdtemp()
        jpeg = b"\xff\xd8STREAMJPEG\xff\xd9"
        part = (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                + str(len(jpeg)).encode() + b"\r\n\r\n" + jpeg + b"\r\n")

        class Cam(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type",
                                 "multipart/x-mixed-replace; boundary=frame")
                self.end_headers()
                for _ in range(3):
                    self.wfile.write(part)

            def log_message(self, *a):
                pass

        cls.cam = ThreadingHTTPServer(("127.0.0.1", 0), Cam)
        cls.cam.daemon_threads = True
        threading.Thread(target=cls.cam.serve_forever, daemon=True).start()
        cam_url = f"http://127.0.0.1:{cls.cam.server_address[1]}/mjpg/video.mjpg"

        # a stand-in ffmpeg, written inside the temp dir so CI has one too
        cls.ffmpeg = os.path.join(cls.tmp, "fake-ffmpeg")
        with open(cls.ffmpeg, "w") as fh:
            fh.write(
                f"#!{sys.executable}\n"
                "import sys, time\n"
                f"JPEG = {jpeg!r}\n"
                "out = sys.stdout.buffer\n"
                "out.write(b'--ffmpeg\\r\\nContent-Type: image/jpeg\\r\\n"
                "Content-Length: ' + str(len(JPEG)).encode() + b'\\r\\n\\r\\n')\n"
                "out.write(JPEG)\n"
                "out.write(b'\\r\\n')\n"
                "out.flush()\n"
                "time.sleep(0.2)\n")
        os.chmod(cls.ffmpeg, 0o755)
        os.environ["WEBDECK_FFMPEG"] = cls.ffmpeg
        cls.app = App(port=0, config_path=os.path.join(cls.tmp, "p.json"),
                      quiet=True, watch_obs=False)
        cls.app.runtime.update_global_settings({"views": {"tiles": [
            {"label": "Mjpeg", "kind": "mjpeg", "target": cam_url},
            {"label": "Rtsp", "kind": "rtsp", "target": "rtsp://127.0.0.1/x"},
            {"label": "Still", "kind": "obs", "target": "Camera"},
        ]}})
        cls.app.start()
        cls.base = f"http://127.0.0.1:{cls.app.http.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.app.stop()
        cls.cam.shutdown()
        cls.cam.server_close()
        os.environ.pop("WEBDECK_FFMPEG", None)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def read_some(self, path, limit=4096):
        with urllib.request.urlopen(self.base + path, timeout=10) as resp:
            return resp.status, resp.headers.get("Content-Type"), resp.read(limit)

    def test_mjpeg_is_proxied(self):
        status, ctype, body = self.read_some("/api/stream/0.mjpg")
        self.assertEqual(status, 200)
        self.assertIn("multipart/x-mixed-replace", ctype or "")
        self.assertIn(b"STREAMJPEG", body)

    def test_rtsp_is_relayed_through_ffmpeg(self):
        status, ctype, body = self.read_some("/api/stream/1.mjpg")
        self.assertEqual(status, 200)
        self.assertIn("multipart/x-mixed-replace", ctype or "")
        self.assertIn(b"\xff\xd8", body, body[:60])

    def test_a_url_target_is_a_stream_whatever_the_kind_says(self):
        """An rtsp:// target saved as kind 'obs' must never reach OBS."""
        original = self.app.runtime.view_tiles()
        try:
            self.app.runtime.update_global_settings({"views": {"tiles": [
                {"label": "x", "kind": "obs", "target": "rtsp://127.0.0.1:554/1"},
                {"label": "y", "kind": "obs",
                 "target": "http://127.0.0.1:9/mjpg/video.mjpg"}]}})
            tiles = self.app.runtime.view_tiles()
            self.assertEqual(tiles[0]["kind"], "rtsp")
            self.assertEqual(tiles[1]["kind"], "mjpeg")
            status, ctype, body = self.read_some("/api/stream/0.mjpg")
            self.assertEqual(status, 200)
            self.assertIn("multipart", ctype or "")
            self.assertIn(b"\xff\xd8", body)
        finally:
            self.app.runtime.update_global_settings({"views": {"tiles": original}})

    def test_layout_defaults_to_auto_and_clamps_odd_values(self):
        original = self.app.runtime.view_tiles()
        try:
            self.app.runtime.update_global_settings({"views": {
                "tiles": original, "layout": "sideways"}})
            self.assertEqual(self.app.runtime.view_layout(), "auto")
            for want in ("square", "1", "2", "3"):
                self.app.runtime.update_global_settings({"views": {
                    "tiles": original, "layout": want}})
                self.assertEqual(self.app.runtime.view_layout(), want)
                self.assertEqual(
                    self.app.runtime.masked_settings()["views"]["layout"], want)
            # a tiles-only save keeps the choice
            self.app.runtime.update_global_settings({"views": {"tiles": original}})
            self.assertEqual(self.app.runtime.view_layout(), "3")
        finally:
            self.app.runtime.update_global_settings({"views": {
                "tiles": original, "layout": "auto"}})

    def test_tile_spans_are_kept_and_clamped(self):
        original = self.app.runtime.view_tiles()
        try:
            self.app.runtime.update_global_settings({"views": {"tiles": [
                {"label": "wide", "kind": "program", "cols": 2, "rows": 2},
                {"label": "silly", "kind": "program", "cols": 99, "rows": 0},
            ]}})
            tiles = self.app.runtime.view_tiles()
            self.assertEqual((tiles[0]["cols"], tiles[0]["rows"]), (2, 2))
            self.assertEqual((tiles[1]["cols"], tiles[1]["rows"]), (4, 1))
        finally:
            self.app.runtime.update_global_settings({"views": {"tiles": original}})

    def test_clock_tiles_keep_their_format(self):
        original = self.app.runtime.view_tiles()
        try:
            self.app.runtime.update_global_settings({"views": {"tiles": [
                {"label": "12", "kind": "clock"},
                {"label": "24", "kind": "clock", "format": "24"},
                {"label": "odd", "kind": "clock", "format": "sundial"},
            ]}})
            tiles = self.app.runtime.view_tiles()
            self.assertEqual([t["kind"] for t in tiles], ["clock"] * 3)
            self.assertEqual([t["format"] for t in tiles], ["12", "24", "12"])
            # a clock is drawn in the browser, so there's no still to fetch
            with self.assertRaises(ValueError):
                self.app.runtime.view_frame(0)
        finally:
            self.app.runtime.update_global_settings({"views": {"tiles": original}})

    def test_a_tile_can_hold_two_panes(self):
        original = self.app.runtime.view_tiles()
        fake = FakeHTTPCamera()
        self.addCleanup(fake.close)
        try:
            self.app.runtime.update_global_settings({
                "ptz": {"cameras": [{"host": "127.0.0.1", "port": fake.port,
                                     "protocol": "http",
                                     "web_port": fake.port}]},
                "views": {"tiles": [{"label": "both", "kind": "ptz", "target": "1",
                                     "split": "down",
                                     "panes": [{"label": "a", "kind": "ptz",
                                                "target": "1"},
                                               {"label": "b", "kind": "ptz",
                                                "target": "1"}]}]}})
            tile = self.app.runtime.view_tiles()[0]
            self.assertEqual(tile["split"], "down")
            self.assertEqual(len(tile["panes"]), 2)
            self.assertEqual(tile["panes"][1]["label"], "b")
            # each pane is its own picture, on its own endpoint
            data = self.app.runtime.view_frame(0, pane=1)
            self.assertTrue(data.startswith(b"\xff\xd8"))
            self.assertEqual(self.app.runtime.view_status(0, 1)["ok"], True)
        finally:
            self.app.runtime.update_global_settings({"views": {"tiles": original}})

    def test_a_pane_can_be_a_clock(self):
        original = self.app.runtime.view_tiles()
        try:
            self.app.runtime.update_global_settings({"views": {"tiles": [
                {"label": "cam + time", "kind": "ptz", "target": "1",
                 "split": "across",
                 "panes": [{"label": "cam", "kind": "ptz", "target": "1"},
                           {"label": "time", "kind": "clock", "format": "24"}]}]}})
            tile = self.app.runtime.view_tiles()[0]
            self.assertEqual(tile["panes"][1]["kind"], "clock")
            self.assertEqual(tile["panes"][1]["format"], "24")
            # a clock pane is drawn by the browser, so there's no still for it
            with self.assertRaises(ValueError):
                self.app.runtime.view_frame(0, pane=1)
        finally:
            self.app.runtime.update_global_settings({"views": {"tiles": original}})

    def test_panes_are_cleaned_and_capped(self):
        original = self.app.runtime.view_tiles()
        try:
            self.app.runtime.update_global_settings({"views": {"tiles": [
                {"label": "x", "kind": "program", "split": "sideways",
                 "panes": [{"kind": "nonsense", "target": "1"}] * 9}]}})
            tile = self.app.runtime.view_tiles()[0]
            self.assertEqual(len(tile["panes"]), 4)
            self.assertEqual(tile["panes"][0]["kind"], "ptz")
            self.assertEqual(tile["split"], "across")
        finally:
            self.app.runtime.update_global_settings({"views": {"tiles": original}})

    def test_a_single_pane_is_not_a_split(self):
        original = self.app.runtime.view_tiles()
        try:
            self.app.runtime.update_global_settings({"views": {"tiles": [
                {"label": "x", "kind": "program",
                 "panes": [{"kind": "program", "target": ""}]}]}})
            self.assertNotIn("panes", self.app.runtime.view_tiles()[0])
        finally:
            self.app.runtime.update_global_settings({"views": {"tiles": original}})

    def test_columns_override_is_clamped(self):
        original = self.app.runtime.view_columns()
        try:
            for want, expect in ((3, 3), (0, 0), (99, 6), (-2, 0)):
                self.app.runtime.update_global_settings({"views": {
                    "tiles": self.app.runtime.view_tiles(), "columns": want}})
                self.assertEqual(self.app.runtime.view_columns(), expect)
                self.assertEqual(
                    self.app.runtime.masked_settings()["views"]["columns"], expect)
        finally:
            self.app.runtime.update_global_settings({"views": {
                "tiles": self.app.runtime.view_tiles(), "columns": original}})

    def test_api_views_reports_the_layout(self):
        payload = json.loads(urllib.request.urlopen(
            self.base + "/api/views", timeout=5).read())
        self.assertIn("layout", payload)
        self.assertIn("columns", payload)

    def test_relay_shape_follows_the_settings(self):
        original = self.app.runtime.view_tiles()
        try:
            self.app.runtime.update_global_settings({"views": {
                "tiles": original + [{"label": "r", "kind": "rtsp",
                                      "target": "rtsp://x/1"}],
                "stream_height": 720, "stream_fps": 6}})
            self.assertEqual(self.app.runtime.stream_shape(), (720, 6))
            self.assertEqual(self.app.runtime.masked_settings()["views"]["stream_fps"], 6)
        finally:
            self.app.runtime.update_global_settings({"views": {
                "tiles": original, "stream_height": 480, "stream_fps": 12}})

    def test_relay_shape_is_clamped(self):
        original = self.app.runtime.view_tiles()
        try:
            self.app.runtime.update_global_settings({"views": {
                "tiles": original, "stream_height": 4000, "stream_fps": 99}})
            height, fps = self.app.runtime.stream_shape()
            self.assertLessEqual(height, 1080)
            self.assertLessEqual(fps, 30)
        finally:
            self.app.runtime.update_global_settings({"views": {
                "tiles": original, "stream_height": 480, "stream_fps": 12}})

    def test_a_still_tile_is_not_a_stream(self):
        try:
            status, _ctype, body = self.read_some("/api/stream/2.mjpg")
        except urllib.error.HTTPError as exc:
            status, body = exc.code, exc.read()
        self.assertEqual(status, 400)
        self.assertIn(b"isn't a stream", body)

    def test_missing_tile_is_404(self):
        try:
            status, _ctype, _body = self.read_some("/api/stream/9.mjpg")
        except urllib.error.HTTPError as exc:
            status = exc.code
        self.assertEqual(status, 404)

    def test_rtsp_without_ffmpeg_says_so(self):
        # own tile, so an earlier test that edited the tile list can't change
        # which index this request lands on
        original = self.app.runtime.view_tiles()
        os.environ["WEBDECK_FFMPEG"] = "/nonexistent/ffmpeg"
        try:
            self.app.runtime.update_global_settings({"views": {"tiles": [
                {"label": "rtsp", "kind": "rtsp",
                 "target": "rtsp://127.0.0.1:1/x"}]}})
            try:
                status, _ctype, body = self.read_some("/api/stream/0.mjpg")
            except urllib.error.HTTPError as exc:
                status, body = exc.code, exc.read()
            self.assertEqual(status, 502, body[:120])
            self.assertIn(b"ffmpeg", body)
        finally:
            os.environ["WEBDECK_FFMPEG"] = self.ffmpeg
            self.app.runtime.update_global_settings({"views": {"tiles": original}})


class TestViewEndpoint(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.fake = FakeOBS(password="", require_auth=False)
        cls.cam = FakeHTTPCamera()
        cls.app = App(port=0, config_path=os.path.join(cls.tmp, "p.json"),
                      quiet=True, watch_obs=False)
        cls.app.runtime.update_global_settings({
            "obs": {"host": "127.0.0.1", "port": cls.fake.port},
            "ptz": {"cameras": [{"host": "127.0.0.1", "port": cls.cam.port,
                                 "protocol": "http", "web_port": cls.cam.port}]},
            "views": {"tiles": [
                {"label": "Prog", "kind": "obs", "target": "Camera"},
                {"label": "Cam", "kind": "ptz", "target": "1"},
            ]},
        })
        cls.app.start()
        cls.base = f"http://127.0.0.1:{cls.app.http.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.app.stop()
        cls.fake.close()
        cls.cam.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def get(self, path):
        try:
            with urllib.request.urlopen(self.base + path, timeout=10) as resp:
                return resp.status, resp.headers.get("Content-Type"), resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers.get("Content-Type"), exc.read()

    def test_tile_endpoint_returns_a_jpeg(self):
        status, ctype, body = self.get("/api/view/0.jpg?w=320")
        self.assertEqual(status, 200)
        self.assertEqual(ctype, "image/jpeg")
        self.assertTrue(body.startswith(JPEG), body[:8])

    def test_ptz_tile_endpoint(self):
        status, ctype, body = self.get("/api/view/1.jpg")
        self.assertEqual(status, 200)
        self.assertTrue(body.startswith(JPEG))

    def test_missing_tile_is_404(self):
        status, _ctype, _body = self.get("/api/view/5.jpg")
        self.assertEqual(status, 404)

    def test_tiles_listing(self):
        status, ctype, body = self.get("/api/views")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual([t["label"] for t in payload["tiles"]], ["Prog", "Cam"])

    def test_views_page_served(self):
        status, ctype, body = self.get("/views")
        self.assertEqual(status, 200)
        self.assertIn(b"cameras", body.lower())


if __name__ == "__main__":
    unittest.main(verbosity=2)
