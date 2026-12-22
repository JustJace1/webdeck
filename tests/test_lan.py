"""LAN exposure: --host 0.0.0.0 plus token protection.

The token exists because exposing the deck to a network also exposes every
"Run command" key to that network. Local plugin processes and same-machine
browsers stay allowed; everyone else needs the token.
"""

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

from webdeck.server import App, cookie_token           # noqa: E402

TOKEN = "s3cret-token"


class TokenCase(unittest.TestCase):
    token = TOKEN

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.app = App(host="0.0.0.0", port=0, config_path=os.path.join(cls.tmp, "p.json"),
                      quiet=True, token=cls.token)
        cls.app.manager.host_port_getter = lambda: cls.app.ws_server.address()[1]
        cls.app.start()
        cls.base = f"http://127.0.0.1:{cls.app.http.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.app.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None            # surface the 302 instead of following it

    def raw_http(self, path, headers=None):
        """GET without following redirects (urllib follows them by default)."""
        opener = urllib.request.build_opener(self._NoRedirect)
        try:
            with opener.open(urllib.request.Request(self.base + path,
                                                    headers=headers or {}), timeout=5) as r:
                return r.status, r.read(), dict(r.headers)
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(), dict(exc.headers)

    def http(self, path, headers=None, method="GET", body=None):
        req = urllib.request.Request(self.base + path, method=method,
                                     data=body,
                                     headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, r.read(), dict(r.headers)
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(), dict(exc.headers)

    # -- helpers ---------------------------------------------------------
    def test_no_token_is_rejected(self):
        status, body, _ = self.http("/")
        self.assertEqual(status, 401)
        self.assertIn(b"access token", body)

    def test_api_is_rejected_without_token(self):
        status, _, _ = self.http("/api/state")
        self.assertEqual(status, 401)

    def test_wrong_token_is_rejected(self):
        status, _, _ = self.http("/?t=nope")
        self.assertEqual(status, 401)

    def test_token_in_url_sets_cookie_and_redirects(self):
        status, _, headers = self.raw_http(f"/?t={TOKEN}")
        self.assertEqual(status, 302)
        self.assertEqual(headers.get("Set-Cookie"), f"wd_token={TOKEN}; Path=/; SameSite=Lax")
        self.assertEqual(headers.get("Location"), "/")

    def test_cookie_grants_access(self):
        status, body, _ = self.http("/", headers={"Cookie": f"wd_token={TOKEN}"})
        self.assertEqual(status, 200)
        self.assertIn(b"webdeck", body)

    def test_cookie_grants_api_access(self):
        status, body, _ = self.http("/api/state", headers={"Cookie": f"wd_token={TOKEN}"})
        self.assertEqual(status, 200)
        self.assertIn(b"ws_port", body)

    def test_post_requires_token(self):
        status, _, _ = self.http("/api/settings", method="POST",
                                 body=json.dumps({"obs": {}}).encode(),
                                 headers={"Content-Type": "application/json"})
        self.assertEqual(status, 401)
        status, _, _ = self.http("/api/settings", method="POST",
                                 body=json.dumps({"obs": {}}).encode(),
                                 headers={"Content-Type": "application/json",
                                          "Cookie": f"wd_token={TOKEN}"})
        self.assertEqual(status, 200)

    def test_websocket_policy(self):
        class FakeConn:
            def __init__(self, addr, headers=None, path="/ui"):
                self.addr = (addr, 5555)
                self.meta = {"headers": {k.lower(): v for k, v in (headers or {}).items()},
                             "path": path}

        allowed = self.app.ws_authorised
        # local plugin process / same-machine browser
        self.assertTrue(allowed(FakeConn("127.0.0.1")))
        self.assertTrue(allowed(FakeConn("::1")))
        # remote without credentials
        self.assertFalse(allowed(FakeConn("192.168.1.40")))
        # remote with query token or cookie
        self.assertTrue(allowed(FakeConn("192.168.1.40", path=f"/ui?t={TOKEN}")))
        self.assertTrue(allowed(FakeConn("192.168.1.40",
                                         headers={"Cookie": f"wd_token={TOKEN}"})))
        self.assertFalse(allowed(FakeConn("192.168.1.40",
                                          headers={"Cookie": "wd_token=wrong"})))

    def test_a_cache_buster_cannot_break_a_signed_in_browser(self):
        # the wall used to ask for frames as ?w=640&t=<timestamp>; that "t" was
        # taken for a bad token and every tile got 401 despite a valid cookie
        status, body, _ = self.http("/api/state?t=1700000000",
                                    headers={"Cookie": f"wd_token={TOKEN}"})
        self.assertEqual(status, 200)
        self.assertIn(b"ws_port", body)

    def test_cookie_wins_over_the_token_in_the_query(self):
        status, _, headers = self.raw_http(f"/?t={TOKEN}",
                                           headers={"Cookie": f"wd_token={TOKEN}"})
        self.assertEqual(status, 200)
        self.assertIsNone(headers.get("Location"))

    def test_cookie_parser(self):
        self.assertEqual(cookie_token({"cookie": f"a=1; wd_token={TOKEN}; b=2"}), TOKEN)
        self.assertEqual(cookie_token({}), "")


class NoTokenCase(unittest.TestCase):
    """Same app, no token: everything is open (the old behaviour)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.app = App(host="0.0.0.0", port=0, config_path=os.path.join(cls.tmp, "p.json"),
                      quiet=True, token="")
        cls.app.manager.host_port_getter = lambda: cls.app.ws_server.address()[1]
        cls.app.start()
        cls.base = f"http://127.0.0.1:{cls.app.http.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.app.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def http(self, path, headers=None, method="GET", body=None):
        req = urllib.request.Request(self.base + path, method=method, data=body,
                                     headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, r.read(), dict(r.headers)
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(), dict(exc.headers)

    def test_no_token_means_open(self):
        status, _, _ = self.http("/")
        self.assertEqual(status, 200)

    def test_api_open(self):
        status, _, _ = self.http("/api/state")
        self.assertEqual(status, 200)

    def test_websocket_accepts_remote_without_token(self):
        class FakeConn:
            addr = ("192.168.1.40", 5555)
            meta = {"headers": {}, "path": "/ui"}

        self.assertTrue(self.app.ws_authorised(FakeConn()))


class TestEnvToken(unittest.TestCase):
    def test_env_var_is_used(self):
        os.environ["WEBDECK_TOKEN"] = "from-env"
        try:
            tmp = tempfile.mkdtemp()
            app = App(port=0, config_path=os.path.join(tmp, "p.json"), quiet=True)
            self.assertEqual(app.token, "from-env")
            app.token = ""
            shutil.rmtree(tmp, ignore_errors=True)
        finally:
            os.environ.pop("WEBDECK_TOKEN", None)


if __name__ == "__main__":
    unittest.main(verbosity=2)
