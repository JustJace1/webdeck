"""Accounts: several people, one server, decks scoped per person."""

import http.cookiejar
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from webdeck import users as accounts                  # noqa: E402
from webdeck.server import App                        # noqa: E402


class TestPasswords(unittest.TestCase):
    def test_a_password_round_trips(self):
        salt, digest = accounts.hash_password("booth-pw")
        user = {"name": "booth", "salt": salt, "hash": digest}
        self.assertTrue(accounts.check_password(user, "booth-pw"))
        self.assertFalse(accounts.check_password(user, "booth"))
        self.assertFalse(accounts.check_password(user, ""))

    def test_the_password_is_never_stored(self):
        salt, digest = accounts.hash_password("hunter2")
        self.assertNotIn("hunter2", salt + digest)
        self.assertEqual(len(digest), 64)
        # same password, new salt -> a different hash
        salt2, digest2 = accounts.hash_password("hunter2")
        self.assertNotEqual(digest, digest2)

    def test_names_are_slugs(self):
        self.assertEqual(accounts.clean_name("Jace L."), "jace-l")
        self.assertEqual(accounts.clean_name("  booth  "), "booth")
        self.assertEqual(accounts.clean_name("!!!"), "")


class TestSessions(unittest.TestCase):
    def test_a_session_survives_a_round_trip(self):
        cookie = accounts.sign_session("s3cret", "booth")
        self.assertEqual(accounts.read_session("s3cret", cookie), "booth")

    def test_a_forged_session_is_refused(self):
        cookie = accounts.sign_session("s3cret", "booth")
        self.assertEqual(accounts.read_session("other-secret", cookie), "")
        name, expires, sig = cookie.split("|")
        bumped = f"{name}|{int(expires) + 99999}|{sig}"
        self.assertEqual(accounts.read_session("s3cret", bumped), "")
        self.assertEqual(accounts.read_session("s3cret", "booth|999|abc"), "")
        self.assertEqual(accounts.read_session("s3cret", ""), "")

    def test_an_expired_session_is_refused(self):
        cookie = accounts.sign_session("s3cret", "booth", seconds=-5)
        self.assertEqual(accounts.read_session("s3cret", cookie), "")


class TestRuntime(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        from webdeck.plugins import PluginManager
        from webdeck.runtime import Runtime
        self.rt = Runtime(os.path.join(self.tmp, "p.json"),
                          PluginManager(lambda: 1, extra_dirs=[]))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_no_accounts_means_everyone(self):
        self.assertFalse(self.rt.has_accounts())
        self.assertEqual(self.rt.account_list(), [])

    def test_add_change_and_remove(self):
        self.rt.set_account("booth", password="pw", decks=["main"])
        self.assertTrue(self.rt.has_accounts())
        self.assertTrue(self.rt.check_login("booth", "pw"))
        self.assertIsNone(self.rt.check_login("booth", "wrong"))
        self.assertIsNone(self.rt.check_login("nobody", "pw"))

        # a blank password keeps the old one
        self.rt.set_account("booth", decks=["main", "streaming"])
        self.assertTrue(self.rt.check_login("booth", "pw"))
        self.assertTrue(self.rt.remove_account("booth"))
        self.assertFalse(self.rt.has_accounts())

    def test_the_hash_never_leaves(self):
        self.rt.set_account("booth", password="pw", decks=["main"])
        listed = self.rt.account_list()[0]
        self.assertEqual(sorted(listed), ["admin", "decks", "name"])
        self.assertNotIn("hash", json.dumps(listed))

    def test_an_admin_gets_every_deck(self):
        user = self.rt.set_account("jace", password="pw", admin=True)
        self.assertEqual(user["decks"], ["*"])
        self.assertTrue(self.rt.may_use(self.rt.account("jace"), "anything"))

    def test_a_plain_user_gets_only_their_decks(self):
        self.rt.set_account("booth", password="pw", decks=["main"])
        user = self.rt.account("booth")
        self.assertTrue(self.rt.may_use(user, "main"))
        self.assertFalse(self.rt.may_use(user, "streaming"))
        self.assertTrue(self.rt.may_use(None, "anything"))     # owner

    def test_the_secret_is_created_once(self):
        first = self.rt.auth_secret()
        self.assertTrue(len(first) >= 32)
        self.assertEqual(first, self.rt.auth_secret())


class TestOverHTTP(unittest.TestCase):
    """A client that isn't on this machine has to sign in."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.app = App(port=0, config_path=os.path.join(cls.tmp, "p.json"), quiet=True)
        cls.app.manager.host_port_getter = lambda: cls.app.ws_server.address()[1]
        cls.app.start()
        server = cls.app.http
        cls.base = f"http://127.0.0.1:{server.server_address[1]}"
        # pretend every request arrives from another machine
        cls.handler = server.RequestHandlerClass  # type: ignore[attr-defined]
        cls.handler._is_local = lambda self: False
        rt = cls.app.runtime
        rt.set_account("booth", password="booth-pw", decks=["main"])
        rt.set_account("boss", password="boss-pw", admin=True)
        cls.locked = rt.create_deck("Locked", "locked")

    @classmethod
    def tearDownClass(cls):
        cls.app.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # -- helpers ----------------------------------------------------------
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        """A 302 is the answer here (login/logout), not something to follow."""

        def redirect_request(self, *args, **kwargs):
            return None

    def open(self, path, cookie=None, data=None):
        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(jar), self.NoRedirect)
        req = urllib.request.Request(self.base + path, data=data)
        if cookie:
            req.add_header("Cookie", cookie)
        try:
            with opener.open(req, timeout=10) as res:
                return res.status, res.headers, res.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as err:
            return err.code, err.headers, err.read().decode("utf-8", "replace")

    def sign_in(self, name, password):
        data = urllib.parse.urlencode({"name": name, "password": password,
                                       "next": "/"}).encode()
        status, headers, _body = self.open("/login", data=data)
        self.assertEqual(status, 302, headers)
        cookie = headers.get("Set-Cookie") or ""
        self.assertIn("wd_user=", cookie)
        return cookie.split(";")[0]

    # -- tests ------------------------------------------------------------
    def test_a_stranger_gets_a_sign_in_page(self):
        status, _headers, body = self.open("/api/decks")
        self.assertEqual(status, 401)
        self.assertIn("Sign in to webdeck", body)

    def test_a_wrong_password_does_not_sign_you_in(self):
        data = urllib.parse.urlencode({"name": "booth", "password": "nope"}).encode()
        status, headers, body = self.open("/login", data=data)
        self.assertEqual(status, 401)
        self.assertIn("don't match", body)

    def test_signing_in_limits_the_deck_list(self):
        cookie = self.sign_in("booth", "booth-pw")
        status, _headers, body = self.open("/api/decks", cookie=cookie)
        self.assertEqual(status, 200)
        paths = [d["path"] for d in json.loads(body)]
        self.assertIn("main", paths)

    def test_a_deck_you_may_not_open_is_refused(self):
        extra = self.locked
        cookie = self.sign_in("booth", "booth-pw")
        status, _headers, _body = self.open("/" + extra["path"], cookie=cookie)
        self.assertEqual(status, 403)
        # ... and the API behind it
        status, _headers, _body = self.open(f"/api/deck/{extra['id']}", cookie=cookie)
        self.assertEqual(status, 403)

    def test_guests_cannot_reach_the_settings(self):
        cookie = self.sign_in("booth", "booth-pw")
        for path in ("/config", "/api/settings", "/api/users"):
            status, _headers, _body = self.open(path, cookie=cookie)
            self.assertEqual(status, 403, path)

    def test_an_owner_gets_everything(self):
        cookie = self.sign_in("boss", "boss-pw")
        status, _headers, body = self.open("/api/decks", cookie=cookie)
        self.assertEqual(status, 200)
        status, _headers, _body = self.open("/api/settings", cookie=cookie)
        self.assertEqual(status, 200)
        status, _headers, _body = self.open("/config", cookie=cookie)
        self.assertEqual(status, 200)

    def test_removing_someone_ends_their_session(self):
        cookie = self.sign_in("booth", "booth-pw")
        self.assertEqual(self.open("/api/decks", cookie=cookie)[0], 200)
        self.app.runtime.remove_account("booth")
        self.assertEqual(self.open("/api/decks", cookie=cookie)[0], 401)
        # put them back for the other tests in this class
        self.app.runtime.set_account("booth", password="booth-pw", decks=["main"])

    def test_sign_out_clears_the_cookie(self):
        status, headers, _body = self.open("/logout")
        self.assertEqual(status, 302)
        self.assertIn("Max-Age=0", headers.get("Set-Cookie") or "")

    def test_the_mac_itself_is_never_locked_out(self):
        self.handler._is_local = lambda self: True
        try:
            status, _headers, _body = self.open("/api/decks")
            self.assertEqual(status, 200)
        finally:
            self.handler._is_local = lambda self: False


if __name__ == "__main__":
    unittest.main()
