"""CLI behaviour: startup output, LAN URLs, import command.

Regression: `python3 -m webdeck run --host 0.0.0.0 --token …` crashed with
`UnboundLocalError: local variable 'decks' referenced before assignment`, and the
printed link was `http://0.0.0.0:8090`, which nothing can open.
"""

import argparse
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from webdeck import cli                                  # noqa: E402


class TestURLs(unittest.TestCase):
    def test_wildcard_bind_is_not_a_url(self):
        urls, all_ifaces = cli._open_urls("0.0.0.0", 8090, "tok")
        self.assertTrue(all_ifaces)
        self.assertTrue(urls)
        for url in urls:
            self.assertNotIn("0.0.0.0", url)
        self.assertTrue(any(url.endswith("/?t=tok") for url in urls))
        self.assertTrue(any("127.0.0.1" in u for u in urls))

    def test_specific_host(self):
        urls, all_ifaces = cli._open_urls("127.0.0.1", 8090)
        self.assertFalse(all_ifaces)
        self.assertEqual(urls, ["http://127.0.0.1:8090/"])

    def test_no_token_no_suffix(self):
        urls, _ = cli._open_urls("192.168.1.9", 9000)
        self.assertEqual(urls, ["http://192.168.1.9:9000/"])

    def test_local_addresses_helper(self):
        ips = cli._local_addresses()
        self.assertIsInstance(ips, list)
        for ip in ips:
            self.assertFalse(ip.startswith("127."))


class TestRunStartup(unittest.TestCase):
    """Drive cmd_run for one pass and check what it prints."""

    def run_once(self, host="127.0.0.1", token="tok3n"):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        args = argparse.Namespace(
            host=host, port=0, ws_port=None,
            config=os.path.join(tmp, "p.json"), plugin_dir=[],
            token=token, verbose=False, open=False)
        out, err = io.StringIO(), io.StringIO()
        real_sleep = cli.time.sleep
        cli.time.sleep = lambda *_: (_ for _ in ()).throw(KeyboardInterrupt())
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli.cmd_run(args)
        finally:
            cli.time.sleep = real_sleep
        return code, out.getvalue(), err.getvalue()

    def test_prints_decks_and_urls_without_crashing(self):
        code, text, _err = self.run_once()
        self.assertEqual(code, 0)
        self.assertIn("[webdeck] decks", text)
        self.assertIn("→ /main", text)
        self.assertIn("/?t=tok3n", text)
        self.assertIn("[webdeck] configurator", text)

    def test_wildcard_host_prints_lan_ip(self):
        code, text, _err = self.run_once(host="0.0.0.0")
        self.assertEqual(code, 0)
        self.assertNotIn("http://0.0.0.0", text)
        self.assertIn("open this on your phone", text)

    def test_without_token(self):
        code, text, _err = self.run_once(token=None)
        self.assertEqual(code, 0)
        self.assertNotIn("?t=", text)


class TestImportCommand(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.config = os.path.join(self.tmp, "p.json")

    def write_profile(self, name="Demo"):
        payload = {"Name": name, "Pages": [{"Name": "Main", "Actions": {
            "a": {"ActionID": "com.elgato.streamdeck.system.website",
                  "Name": "Site", "Settings": {"url": "https://example.com"},
                  "Coordinates": {"column": 0, "row": 0}}}}]}
        path = os.path.join(self.tmp, name + ".streamDeckProfile")
        with open(path, "w") as fh:
            json.dump(payload, fh)
        return path

    def test_dry_run_prints_stats_and_creates_nothing(self):
        path = self.write_profile()
        args = argparse.Namespace(file=path, name=None, path=None,
                                  config=self.config, dry_run=True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.cmd_import(args)
        self.assertEqual(code, 0)
        self.assertIn('"keys": 1', out.getvalue())
        self.assertFalse(os.path.exists(self.config))

    def test_import_creates_a_deck(self):
        path = self.write_profile("Imported One")
        args = argparse.Namespace(file=path, name=None, path=None,
                                  config=self.config, dry_run=False)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.cmd_import(args)
        self.assertEqual(code, 0)
        self.assertIn("/imported-one", out.getvalue())
        with open(self.config) as fh:
            cfg = json.load(fh)
        # the runtime seeds a default "Main" deck; the import appends to it
        self.assertIn("Imported One", [d["name"] for d in cfg["decks"]])

    def test_decks_command_lists_paths(self):
        path = self.write_profile("Listed Deck")
        cli.cmd_import(argparse.Namespace(file=path, name=None, path=None,
                                         config=self.config, dry_run=False))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.cmd_decks(argparse.Namespace(config=self.config))
        self.assertIn("/listed-deck", out.getvalue())


if __name__ == "__main__":
    unittest.main(verbosity=2)
