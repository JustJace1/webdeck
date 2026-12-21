"""Camera preview tiles: stills from OBS sources and PTZ cameras, proxied."""

import json
import os
import shutil
import sys
import tempfile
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
        bare = ptz.Camera("127.0.0.1", cam.port, "http", timeout=2)
        with self.assertRaises(ptz.PTZError) as caught:
            bare.snapshot()
        self.assertIn("401", str(caught.exception))
        self.assertIn("login", str(caught.exception))

        good = ptz.Camera("127.0.0.1", cam.port, "http", timeout=2,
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
        client = ptz.Camera("127.0.0.1", cam.port, "http", timeout=2)
        data = client.snapshot()
        self.assertTrue(data.startswith(JPEG), data[:8])
        self.assertTrue(any("snapshot" in p for p in cam.paths), cam.paths)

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

        client = ptz.Camera("127.0.0.1", fake.port, "http", timeout=2)
        ptz._snapshot_path.clear()
        ptz._snapshot_fail.clear()
        self.assertTrue(client.snapshot().startswith(JPEG))
        self.assertEqual(ptz._snapshot_path[("127.0.0.1", fake.port, "")],
                         client.SNAPSHOT_PATHS[0])

    def test_obs_screenshot_needs_a_source(self):
        with self.assertRaises(obs.OBSError):
            obs.source_screenshot("127.0.0.1", 4455, "", "")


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
        camera = ptz.Camera("127.0.0.1", fake.port, "http", timeout=2,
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
