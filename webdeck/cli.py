"""Command line:  python3 -m webdeck <command>"""

from __future__ import annotations

import argparse
import json
import os
import tempfile
import platform
import shutil
import socket
import subprocess
import sys
import time
import webbrowser

from . import actions, plugins
from .server import App

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _local_addresses():
    """IPv4 addresses another device could reach this machine on."""
    out = []
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("8.8.8.8", 80))          # no packets are sent
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127."):
                out.append(ip)
        finally:
            sock.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = str(info[4][0])
            if not ip.startswith("127.") and ip not in out:
                out.append(ip)
    except OSError:
        pass
    return out


def _open_urls(host, port, token=None):
    """URLs to show the user. 0.0.0.0 is a bind address, not a destination."""
    suffix = f"/?t={token}" if token else "/"
    if host in ("0.0.0.0", "::", ""):
        lan = _local_addresses()
        urls = [f"http://{ip}:{port}{suffix}" for ip in lan]
        urls.append(f"http://127.0.0.1:{port}{suffix}")
        return urls, True
    return [f"http://{host}:{port}{suffix}"], False


def cmd_run(args):
    app = App(host=args.host, port=args.port, ws_port=args.ws_port,
              config_path=args.config, plugin_dirs=args.plugin_dir,
              quiet=not args.verbose, token=args.token)
    app.start()

    urls, all_interfaces = _open_urls(args.host, args.port, args.token)
    decks = app.runtime.decks_summary()

    print(f"[webdeck] decks        " +
          ", ".join(f"{d['name']} → {d['url']}" for d in decks))
    print(f"[webdeck] configurator {urls[0].split('?')[0].rstrip('/')}/config")
    if all_interfaces:
        print("[webdeck] open this on your phone / another machine:")
    for i, url in enumerate(urls):
        label = "(this machine)" if "127.0.0.1" in url else ""
        print(f"[webdeck] {'UI' if i == 0 else '  '}           {url} {label}".rstrip())
    if args.token:
        print("[webdeck]            (token required — that link sets a cookie)")
    print(f"[webdeck] websockets {app.host}:{app.ws_port}  (plugins + UI)")
    print(f"[webdeck] config     {app.runtime.path}")
    print(f"[webdeck] plugins    {len(app.manager.plugins)} loaded"
          + ("" if app.manager.plugins else " — drop .sdPlugin bundles in "
             "~/.webdeck/plugins or ./plugins"))
    if plugins.PROBLEMS:
        print(f"[webdeck] skipped    {len(plugins.PROBLEMS)} unreadable bundle(s):")
        for prob in plugins.PROBLEMS:
            print(f"           - {prob['name']}: {prob['error']}")
    print("[webdeck] ctrl-c to stop")
    sys.stdout.flush()          # show the URLs even when piped to a file
    if args.open:
        try:
            webbrowser.open(urls[0])
        except Exception:
            pass
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\n[webdeck] stopping")
    finally:
        app.stop()
    return 0


def cmd_plugins(args):
    found = plugins.discover(args.plugin_dir)
    if not found:
        print("no plugins found. Searched:")
        for d in list(args.plugin_dir) + plugins.PLUGIN_DIRS:
            print("  " + os.path.expanduser(d))
        return 1
    for p in found:
        enc = "" if getattr(p, "encoding", "utf-8") in ("utf-8", "utf-8-sig") \
            else f"  [manifest encoded as {p.encoding}]"
        print(f"{p.name}  v{p.version}  ({p.id}){enc}")
        print(f"  path: {p.path}")
        print(f"  code: {p.code_paths.get('mac') or p.code_paths.get('win')}")
        print(f"  actions: {len(p.actions)}")
        for a in p.actions.values():
            mark = "" if a.visible else "  (hidden)"
            print(f"    - {a.name} [{a.uuid}]{mark}")
    if plugins.PROBLEMS:
        print("\nskipped (unreadable):")
        for prob in plugins.PROBLEMS:
            print(f"  {prob['name']}: {prob['error']}")
    return 0


def cmd_actions(args):
    for b in actions.catalogue():
        print(f"{b['icon']}  {b['name']}  ({b['id']})")
        for f in b["fields"]:
            print(f"     {f['name']}: {f['label']} [{f['type']}]")
    return 0


def cmd_decks(args):
    rt_path = args.config or os.path.expanduser("~/.webdeck/profiles.json")
    from .plugins import PluginManager
    from .runtime import Runtime
    rt = Runtime(rt_path, PluginManager(lambda: 1, extra_dirs=[]))
    for d in rt.decks_summary():
        print(f"{d['name']:20} {d['url']:24} {d['grid']['cols']}x{d['grid']['rows']}"
              f"  {d['pages']} page(s)  {d['keys']} keys   (id {d['id']})")
    return 0


def cmd_users(args):
    """List, add or remove accounts — the same thing the Users drawer does."""
    from .plugins import PluginManager
    from .runtime import Runtime
    rt_path = args.config or os.path.expanduser("~/.webdeck/profiles.json")
    rt = Runtime(rt_path, PluginManager(lambda: 1, extra_dirs=[]))

    if args.action == "list" or not args.action:
        users = rt.account_list()
        if not users:
            print("no accounts — anyone who can reach the server sees every deck")
            print("add one with: webdeck users add <name> --decks main,streaming")
            return 0
        for u in users:
            decks = "every deck" if u["decks"] == ["*"] else ", ".join(u["decks"]) or "-"
            print(f"{u['name']:16} {decks:32} {'owner' if u['admin'] else ''}")
        return 0

    if args.action == "add":
        password = args.password
        if not password:
            import getpass
            password = getpass.getpass(f"password for {args.name}: ")
            again = getpass.getpass("again: ")
            if password != again:
                print("those don't match — nothing changed")
                return 1
        if not password:
            print("a password is required")
            return 1
        user = rt.set_account(args.name, password=password,
                              decks=args.decks or None,
                              admin=True if args.admin else None)
        decks = "every deck" if user["decks"] == ["*"] else ", ".join(user["decks"])
        print(f"{user['name']} can sign in for: {decks}"
              f"{' (owner)' if user['admin'] else ''}")
        return 0

    if args.action == "remove":
        if rt.remove_account(args.name):
            print(f"removed {args.name}")
            return 0
        print(f"no account called {args.name}")
        return 1
    return 2


def cmd_import(args):
    from . import importer
    parsed = importer.parse_profile(args.file, args.name)
    if args.dry_run:
        print(json.dumps({"name": parsed["name"], "cols": parsed["cols"],
                          "rows": parsed["rows"], "stats": parsed["stats"],
                          "notes": parsed["notes"]}, indent=2))
        return 0
    from .plugins import PluginManager
    from .runtime import Runtime
    rt_path = args.config or os.path.expanduser("~/.webdeck/profiles.json")
    rt = Runtime(rt_path, PluginManager(lambda: 1, extra_dirs=[]))
    deck = rt.create_deck(parsed["name"], args.path, parsed["cols"], parsed["rows"],
                          parsed["pages"])
    print(f"imported {parsed['stats']['keys']} keys across "
          f"{parsed['stats']['pages']} page(s) → /{deck['path']}")
    for note in parsed["notes"]:
        print(f"  note: {note}")
    unmapped = parsed["stats"]["unmapped"]
    if unmapped:
        print(f"  {len(unmapped)} action(s) left as-is because the plugin is missing")
    return 0


def cmd_manifest(args):
    """Recover a manifest from an Elgato binary container, or explain why not."""
    data, message = plugins.extract_manifest(args.dir, args.write, into=args.into)
    print(message)
    if data is None:
        return 1
    if args.json:
        print(json.dumps(data, indent=2))
    else:
        actions = data.get("Actions") or []
        print(f"  {data.get('Name')}  v{data.get('Version')}  "
              f"({len(actions)} action(s), SDK {data.get('SDKVersion')})")
        for a in actions[:40]:
            print(f"    - {a.get('Name')}  [{a.get('UUID')}]")
    return 0


def cmd_doctor(args):
    ok = True

    def row(status, text):
        nonlocal ok
        if status == "FAIL":
            ok = False
        print(f"  [{status}] {text}")

    print("webdeck doctor")
    row("OK", f"platform {platform.system()} {platform.release()}")
    row("OK", f"python {platform.python_version()}")

    node = shutil.which("node")
    if node:
        ver = subprocess.run([node, "-v"], capture_output=True, text=True).stdout.strip()
        row("OK", f"node {ver} at {node} (needed to run .sdPlugin plugins)")
    else:
        row("WARN", "no node on PATH — plugin actions will not run "
                    "(built-ins still work); install Node.js to use plugins")

    found = plugins.discover(args.plugin_dir)
    if found:
        row("OK", f"{len(found)} plugin(s) found")
        for p in found:
            print(f"        - {p.name} v{p.version} ({len(p.actions)} actions)")
    else:
        row("WARN", "no .sdPlugin bundles found (put them in ~/.webdeck/plugins)")
    for prob in plugins.PROBLEMS:
        row("WARN", f"skipped {prob['name']}: {prob['error'][:120]}")

    if os.environ.get("WEBDECK_TOKEN"):
        row("OK", "WEBDECK_TOKEN is set — remote browsers must supply it")
    elif args.host in ("0.0.0.0", "::"):
        row("WARN", "listening on all interfaces without a token: anyone on your "
                    "network can press keys (including Run command). "
                    "Add --token <secret>.")

    cfg = args.config or os.path.expanduser("~/.webdeck/profiles.json")
    legal = os.path.isdir(os.path.dirname(cfg)) or True
    row("OK" if legal else "FAIL", f"config path {cfg}")

    for label, fn in (("osascript (media/keystroke/volume)", "osascript"),
                      ("open (apps/urls)", "open")):
        if sys.platform == "darwin":
            row("OK" if shutil.which(fn) else "WARN", f"{label}: {shutil.which(fn) or 'missing'}")

    print("\n  overall:", "ready" if ok else "needs attention")
    return 0 if ok else 1


def cmd_selftest(args):
    import unittest
    suite = unittest.TestLoader().discover(os.path.join(ROOT, "tests"), top_level_dir=ROOT)
    return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1


def build_parser():
    p = argparse.ArgumentParser(prog="webdeck",
                                description="A Stream Deck in your browser, with real "
                                            ".sdPlugin plugin support.")
    sub = p.add_subparsers(dest="cmd", required=True)

    run = sub.add_parser("run", help="start the UI")
    run.add_argument("--host", default="127.0.0.1")
    run.add_argument("--port", type=int, default=8090, help="HTTP/UI port")
    run.add_argument("--ws-port", type=int, default=None,
                     help="websocket port (default: HTTP port + 1)")
    run.add_argument("--config", default=None, help="profiles.json path")
    run.add_argument("--plugin-dir", action="append", default=[],
                     help="extra folder containing .sdPlugin bundles (repeatable)")
    run.add_argument("--open", action="store_true", help="open the browser")
    run.add_argument("--token", default=None,
                     help="shared secret required by browsers on other machines "
                          "(default: $WEBDECK_TOKEN). Local plugin processes and "
                          "requests from 127.0.0.1 are always allowed.")
    run.add_argument("-v", "--verbose", action="store_true")
    run.set_defaults(func=cmd_run)

    pl = sub.add_parser("plugins", help="list discovered plugins and their actions")
    pl.add_argument("--plugin-dir", action="append", default=[])
    pl.set_defaults(func=cmd_plugins)

    ac = sub.add_parser("actions", help="list built-in actions")
    ac.set_defaults(func=cmd_actions)

    us = sub.add_parser("users", help="who may open which deck")
    us.add_argument("action", nargs="?", default="list",
                    choices=["list", "add", "remove"])
    us.add_argument("name", nargs="?", default="")
    us.add_argument("--password", default=None)
    us.add_argument("--decks", default="", help="comma-separated deck paths")
    us.add_argument("--admin", action="store_true", help="owner: every deck")
    us.add_argument("--config", default=None)
    us.set_defaults(func=cmd_users)

    dl = sub.add_parser("decks", help="list decks")
    dl.add_argument("--config", default=None)
    dl.set_defaults(func=cmd_decks)

    im = sub.add_parser("import", help="import a .streamDeckProfile as a new deck")
    im.add_argument("file", help="path to a .streamDeckProfile (or an extracted bundle)")
    im.add_argument("--name", default=None, help="deck name")
    im.add_argument("--path", default=None, help="URL path (default: from the name)")
    im.add_argument("--config", default=None)
    im.add_argument("--dry-run", action="store_true",
                    help="parse and report without creating the deck")
    im.set_defaults(func=cmd_import)

    mf = sub.add_parser("manifest",
                        help="read a plugin's manifest, including Elgato's binary "
                             "container format")
    mf.add_argument("dir", help="path to a *.sdPlugin bundle, or a "
                                ".streamDeckPlugin installer to read it from")
    mf.add_argument("--into", default=None,
                    help="bundle to write manifest.webdeck.json into "
                         "(when reading an installer)")
    mf.add_argument("--write", action="store_true",
                    help="save what was recovered as manifest.webdeck.json")
    mf.add_argument("--json", action="store_true", help="print the whole manifest")
    mf.set_defaults(func=cmd_manifest)

    doc = sub.add_parser("doctor", help="check the environment")
    doc.add_argument("--plugin-dir", action="append", default=[])
    doc.add_argument("--config", default=None)
    doc.add_argument("--host", default="127.0.0.1")
    doc.set_defaults(func=cmd_doctor)

    snap = sub.add_parser("snapshot",
                          help="find a camera's still-image URL (for preview tiles)")
    snap.add_argument("host", help="camera IP or hostname")
    snap.add_argument("--port", type=int, default=80)
    snap.add_argument("--user", default="")
    snap.add_argument("--password", default="")
    snap.add_argument("--save", action="store_true",
                      help="write the working path into every matching camera")
    snap.add_argument("--config", default=None)
    snap.set_defaults(func=cmd_snapshot)

    stream = sub.add_parser("stream",
                            help="check an rtsp:// URL with ffmpeg (and grab a frame)")
    stream.add_argument("url")
    stream.add_argument("--save", default=None, metavar="FILE.jpg",
                        help="write one frame here")
    stream.set_defaults(func=cmd_stream)

    st = sub.add_parser("selftest", help="run the test suite")
    st.set_defaults(func=cmd_selftest)
    return p


def cmd_stream(args):
    """Probe an RTSP URL with ffmpeg — the same path the preview tiles use."""
    import shutil as _shutil
    import subprocess as _sp

    ffmpeg = (os.environ.get("WEBDECK_FFMPEG") or _shutil.which("ffmpeg"))
    if not ffmpeg:
        print("ffmpeg not found — install it (brew install ffmpeg) or set WEBDECK_FFMPEG")
        return 1
    cmd = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "info"]
    if args.url.lower().startswith("rtsp://"):
        cmd += ["-rtsp_transport", "tcp"]
    cmd += ["-i", args.url, "-frames:v", "1", "-y"]
    cmd.append(args.save or os.path.join(tempfile.gettempdir(), "webdeck-frame.jpg"))
    print("· ffmpeg " + " ".join(cmd[5:]))
    try:
        proc = _sp.run(cmd, capture_output=True, timeout=25)
    except _sp.TimeoutExpired:
        print("timed out after 25 s — the camera never sent a frame "
              "(wrong path? no video because the stream needs a different "
              "transport?)")
        return 1
    err = proc.stderr.decode("utf-8", "replace")
    streams = [ln.strip() for ln in err.splitlines()
               if "Stream #" in ln and "->" not in ln]
    if streams:
        print("  video:", streams[0])
    if proc.returncode == 0 and streams:
        out = args.save or os.path.join(tempfile.gettempdir(), "webdeck-frame.jpg")
        size = os.path.getsize(out) if os.path.exists(out) else 0
        print(f"\nWorks. Wrote {size} bytes to {out}")
        print("Put this URL on an RTSP stream tile in the configurator.")
        return 0
    tail = [ln for ln in err.splitlines() if ln.strip()][-4:]
    print("\nThat URL gave no video:")
    for line in tail:
        print("   ", line)
    return 1


def cmd_snapshot(args):
    """Probe a camera for a JPEG still and report which path answered."""
    from . import ptz
    from .runtime import Runtime
    from .plugins import PluginManager

    results = ptz.probe_snapshots(args.host, args.port,
                                  user=args.user, password=args.password)
    working = [r for r in results if r["ok"]]
    streams = [r for r in results if r.get("stream")]
    for r in results:
        if r.get("stream"):
            mark, detail = "▶", f"{r['type']} — a live stream"
        elif r["ok"]:
            mark, detail = "✓", f"{r['type']} · {r['bytes']} bytes"
        elif r.get("error"):
            mark, detail = "·", r["error"]
        else:
            mark, detail = "·", f"{r['status']} {r['type']}"
        print(f"  {mark} {r['path']:<45} {detail}")

    if streams:
        print(f"\nLive stream found: {streams[0]['path']}")
        print("Add it as an **MJPEG stream** tile in the configurator (Settings ▸ "
              "Cameras) — the browser plays multipart MJPEG natively.")
    if not working and not streams:
        print("\nNo still image found. The camera may only offer a video stream "
              "(RTSP/MJPEG) — check its web UI for a 'snapshot' or 'picture' path "
              "and pass it with --path via the configurator's snapshot field.")
        return 1

    print(f"\nUse this path: {working[0]['path']}")
    print("(probed with GET — some cameras answer 404 to a HEAD request, so "
          "`curl -I` can say 404 while the still works fine)")
    if args.save:
        runtime = Runtime(args.config or os.path.expanduser("~/.webdeck/profiles.json"),
                          PluginManager(lambda: 1, extra_dirs=[]))
        cameras = runtime.ptz_cameras()
        hit = 0
        for index, camera in enumerate(cameras):
            if str(camera.get("host") or "").strip() == args.host:
                camera["snapshot_path"] = working[0]["path"]
                cameras[index] = camera
                hit += 1
        if hit:
            runtime.update_global_settings({"ptz": {"cameras": cameras}})
            print(f"Saved into {hit} camera setting(s).")
        else:
            print("No camera in the config uses that address — set it in Settings ▸ PTZ.")
    return 0


def main(argv=None):
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
