"""HTTP + WebSocket front end.

Routes
------
    /                   deck picker
    /config             configurator (create decks, edit keys, import profiles)
    /<deck-path>        a deck (whatever path it was given, e.g. /streaming)
    /api/...            JSON API
    /pi/<instance-id>   a plugin's property inspector
    /plugin-asset/...   files from a plugin bundle

The WebSocket server is shared: plugins register on it, the deck UI and the
configurator subscribe to it, and property inspectors bridge through it.
"""

from __future__ import annotations

import json
import mimetypes
from html import escape as html_escape
import os
import subprocess
import sys
import threading
import time
import urllib.request
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import actions, icons, importer, observe, plugins, ws
from . import users as accounts
from .runtime import Runtime

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
STATIC_FILES = {"webdeck.css", "deck.html", "config.html", "decks.html"}
MDI_FILES = {"materialdesignicons.min.css", "fonts/materialdesignicons-webfont.woff2",
             "LICENSE.txt"}

# woff2 is served from the icon folder; some Pythons don't know the type
mimetypes.add_type("font/woff2", ".woff2")

PI_SHIM = """
<script>
/* webdeck: the Stream Deck app injects both of these into a property
   inspector — a call to connectElgatoStreamDeckSocket() with the real
   arguments, plus a fallback implementation. Deliberately no top-level
   `var uuid` / `var websocket`: most PI templates declare those themselves
   with `let`, and re-declaring them would break their script. */
(function () {
  var wd = {
    port: __WS_PORT__,
    uuid: "__INSTANCE_ID__",
    action: "__ACTION_UUID__",
    settings: __SETTINGS__,
    info: __INFO__,
    actionInfo: __ACTION_INFO__
  };
  window.__webdeck = wd;

  if (typeof window.connectElgatoStreamDeckSocket !== "function") {
    window.connectElgatoStreamDeckSocket = function (port, piUuid, registerEvent, info, actionInfo) {
      var sock = new WebSocket("ws://" + location.hostname + ":" + (port || wd.port) + "/pi");
      window.websocket = sock;
      sock.onopen = function () {
        sock.send(JSON.stringify({ event: registerEvent || "registerPropertyInspector",
                                   uuid: wd.uuid, action: wd.action,
                                   payload: { settings: wd.settings } }));
      };
      return sock;
    };
  }

  function connect() {
    try {
      window.connectElgatoStreamDeckSocket(
        wd.port, wd.uuid, "registerPropertyInspector", wd.info, wd.actionInfo);
    } catch (e) { console.error("webdeck PI connect:", e); }
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", connect);
  } else {
    connect();
  }
  window.addEventListener("load", function () {
    if (!window.websocket) connect();
  });
})();
</script>
"""

LOGIN_PAGE = """<!DOCTYPE html><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>webdeck</title>
<style>body{font:14px -apple-system,system-ui,sans-serif;background:#0b0c10;color:#e7eaf0;
display:grid;place-items:center;height:100vh;margin:0}
form{background:#14161c;border:1px solid #262a34;border-radius:14px;padding:22px;display:grid;gap:10px}
input,button{font:14px ui-monospace,monospace;padding:9px 11px;border-radius:9px;
border:1px solid #262a34;background:#0e1116;color:#e7eaf0}
button{background:#5b8cff;border-color:#5b8cff;color:#06101f;font-weight:600;cursor:pointer}
p{margin:0;color:#8b93a3;font-size:12px}</style>
<form method="get"><p>webdeck needs its access token</p>
<input name="t" type="password" placeholder="token" autofocus>
<button>Unlock</button></form>"""

LOGIN_USERS = """<!DOCTYPE html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>webdeck</title>
<style>body{font:14px -apple-system,system-ui,sans-serif;background:#0b0c10;color:#e7eaf0;
display:grid;place-items:center;height:100vh;margin:0}
form{background:#14161c;border:1px solid #262a34;border-radius:14px;padding:22px;display:grid;gap:10px;min-width:240px}
input,button{font:14px ui-monospace,monospace;padding:9px 11px;border-radius:9px;
border:1px solid #262a34;background:#0e1116;color:#e7eaf0}
button{background:#5b8cff;border-color:#5b8cff;color:#06101f;font-weight:600;cursor:pointer}
p{margin:0;color:#8b93a3;font-size:12px}.err{color:#ff8f8f;font-size:12px}</style>
<form method="post" action="/login">
  <p>Sign in to webdeck</p>
  __ERROR__
  <input name="name" placeholder="your name" autocomplete="username" autofocus>
  <input name="password" type="password" placeholder="password" autocomplete="current-password">
  <input type="hidden" name="next" value="__NEXT__">
  <button style="font:inherit;font-size:13px">Sign in</button>
</form></html><script>history.replaceState(null,"","/login")</script>"""


def cookie_token(headers) -> str:
    for part in (headers.get("cookie") or "").split(";"):
        name, _, value = part.strip().partition("=")
        if name == "wd_token":
            return value
    return ""


class App:
    def __init__(self, host="127.0.0.1", port=8090, ws_port=None,
                 config_path=None, plugin_dirs=(), quiet=False, token=None,
                 watch_obs=True):
        self.host = host
        self.token = (token if token is not None
                      else os.environ.get("WEBDECK_TOKEN", "") or "").strip()
        self.port = port
        self.ws_port = ws_port if ws_port is not None else (0 if port == 0 else port + 1)
        self.config_path = config_path or os.path.expanduser("~/.webdeck/profiles.json")
        self.quiet = quiet

        self.manager = plugins.PluginManager(lambda: self.ws_port,
                                             extra_dirs=list(plugin_dirs))
        self.runtime = Runtime(self.config_path, self.manager, on_change=self.broadcast)
        self.ui_clients: set = set()
        self.ui_lock = threading.Lock()
        self.watch_obs = watch_obs
        self.obs_monitor = observe.OBSMonitor(self.runtime)

        self.ws_server = ws.WSServer(host, self.ws_port, self._on_ws_connection)
        self.http = None

    # -- lifecycle --------------------------------------------------------
    def start(self):
        self.ws_port = self.ws_server.address()[1]
        if self.watch_obs:
            self.obs_monitor.start()
        threading.Thread(target=self.ws_server.serve_forever, daemon=True).start()
        self.http = ThreadingHTTPServer((self.host, self.port), self._handler())
        self.http.daemon_threads = True
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        return self

    def stop(self):
        try:
            self.obs_monitor.stop()
        except Exception:                        # noqa: BLE001
            pass
        try:
            self.manager.stop_all()
        finally:
            if self.http:
                self.http.shutdown()
                self.http.server_close()
            self.ws_server.shutdown()
            self.ws_server.server_close()

    def url(self):
        return f"http://{self.host}:{self.port}"

    # -- websocket --------------------------------------------------------
    @staticmethod
    def _is_loopback(conn) -> bool:
        addr = (conn.addr or ("", 0))[0]
        return addr in ("127.0.0.1", "::1", "localhost")

    # -- who is asking ---------------------------------------------------
    def account_of(self, who):
        return None if who in (None, "", "owner") else self.runtime.account(who)

    def is_admin(self, who):
        if who in (None, "", "owner"):
            return True
        return bool((self.account_of(who) or {}).get("admin"))

    def may_use(self, who, deck_path):
        if who in (None, "", "owner"):
            return True
        return self.runtime.may_use(self.account_of(who), deck_path)

    def deck_path(self, deck_id):
        for deck in self.runtime.config.get("decks") or []:
            if deck.get("id") == deck_id:
                return deck.get("path")
        return None

    def session_cookie(self, headers):
        """The signed session cookie, if the user in it still exists."""
        for part in (headers.get("cookie") or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == "wd_user":
                who = accounts.read_session(self.runtime.auth_secret(), value)
                return who if who and self.runtime.account(who) else ""
        return ""

    def login_cookie(self, name):
        value = accounts.sign_session(self.runtime.auth_secret(), name)
        return (f"wd_user={value}; Path=/; Max-Age={accounts.SESSION_DAYS * 86400}; "
                "SameSite=Lax; HttpOnly")

    def ws_authorised(self, conn) -> bool:
        if self.session_cookie(conn.meta.get("headers") or {}):
            return True
        if not self.token:
            return True
        if self._is_loopback(conn):
            return True
        path = conn.meta.get("path") or "/"
        query = urllib.parse.parse_qs(urllib.parse.urlparse(path).query)
        if query.get("t", [""])[0] == self.token:
            return True
        return cookie_token(conn.meta.get("headers") or {}) == self.token

    def _on_ws_connection(self, conn):
        if not self.ws_authorised(conn):
            conn.close(1008)
            return
        conn.meta.setdefault("kind", "unknown")
        threading.Thread(target=conn.serve,
                         args=(self._on_ws_message, self._on_ws_close),
                         daemon=True).start()

    def _on_ws_message(self, conn, text):
        kind = conn.meta.get("kind")
        if kind == "plugin":
            self.manager._on_message(conn, text)
            return
        if kind == "unknown":
            try:
                msg = json.loads(text)
            except json.JSONDecodeError:
                return
            event = msg.get("event")
            if event == "registerPlugin":
                conn.meta["kind"] = "plugin"
                self.manager._on_message(conn, text)
                return
            if event == "registerPropertyInspector":
                conn.meta["kind"] = "pi"
                conn.meta["instance"] = msg.get("uuid")
                self.runtime.pi_open(msg.get("uuid"), conn)
                return
            if msg.get("t") == "hello":
                conn.meta["kind"] = "ui"
                conn.meta["deck"] = msg.get("deck")
                conn.meta["page"] = int(msg.get("page") or 0)
                with self.ui_lock:
                    self.ui_clients.add(conn)
                conn.send_json(self._state_for(conn))
                return
            return
        if kind == "pi":
            self.runtime.pi_message(conn.meta.get("instance"), text)
            return
        if kind == "ui":
            self._ui_command(conn, text)

    def _state_for(self, conn):
        deck_id = conn.meta.get("deck")
        page = conn.meta.get("page", 0)
        return {"t": "state",
                **self.runtime.page_snapshot(deck_id, page),
                "decks": self.runtime.decks_summary()}

    def _on_ws_close(self, conn):
        kind = conn.meta.get("kind")
        if kind == "ui":
            with self.ui_lock:
                self.ui_clients.discard(conn)
        elif kind == "pi":
            self.runtime.pi_close(conn.meta.get("instance"))
        elif kind == "plugin":
            self.manager._on_close(conn)

    def _ui_command(self, conn, text):
        try:
            msg = json.loads(text)
        except json.JSONDecodeError:
            return
        t = msg.get("t")
        try:
            if t == "press":
                hint = self.runtime.press(msg.get("id"), bool(msg.get("down", True)),
                                          conn.meta.get("deck"))
                if hint and hint.get("page") is not None:
                    # a page key moves only the client that pressed it
                    target = hint["page"]
                    total = len(self.runtime.page_names(conn.meta.get("deck"))) or 1
                    if target in ("next", "prev"):
                        step = 1 if target == "next" else -1
                        conn.meta["page"] = (int(conn.meta.get("page") or 0)
                                             + step) % total
                    else:
                        conn.meta["page"] = int(target) % total
                    conn.send_json({"t": "page", "index": conn.meta["page"]})
                    conn.send_json(self._state_for(conn))
                elif hint:
                    conn.send_json({"t": "navigate", **hint})
            elif t == "page":
                conn.meta["page"] = int(msg.get("index") or 0)
                conn.send_json(self._state_for(conn))
            elif t == "select":
                if msg.get("deck"):
                    conn.meta["deck"] = msg["deck"]
                    conn.meta["page"] = 0
                conn.send_json(self._state_for(conn))
            elif t == "sync":
                conn.send_json(self._state_for(conn))
            elif t == "restart_plugin":
                pid = msg.get("plugin")
                sess = self.manager.sessions.pop(pid, None)
                if sess:
                    sess.stop()
                conn.send_json({"t": "toast", "text": f"restarted {pid}"})
        except Exception as exc:                     # noqa: BLE001
            conn.send_json({"t": "toast", "text": f"error: {exc}"})

    def broadcast(self):
        with self.ui_lock:
            clients = list(self.ui_clients)
        dead = []
        for c in clients:
            try:
                c.send_json(self._state_for(c))
            except Exception:
                dead.append(c)
        if dead:
            with self.ui_lock:
                for c in dead:
                    self.ui_clients.discard(c)

    # -- http --------------------------------------------------------------
    def _handler(self):
        app = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "webdeck/0.2"

            def log_message(self, fmt, *args):
                if not app.quiet:
                    sys.stderr.write(f"{self.address_string()} {fmt % args}\n")

            # -- plumbing ---------------------------------------------
            def _send(self, code, body: bytes, ctype="application/json"):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass

            def _json(self, obj, code=200):
                self._send(code, json.dumps(obj).encode(), "application/json")

            def _file(self, path, default="application/octet-stream"):
                try:
                    with open(path, "rb") as fh:
                        data = fh.read()
                except OSError:
                    return self._json({"error": "not found"}, 404)
                ctype = mimetypes.guess_type(path)[0] or default
                if path.endswith((".html", ".css")):
                    ctype += "; charset=utf-8"
                self._send(200, data, ctype)

            # -- live streams (camera MJPEG, or RTSP relayed by ffmpeg) ------
            def _stream_mjpeg(self, url):
                try:
                    upstream = urllib.request.urlopen(url, timeout=10)
                except Exception as exc:             # noqa: BLE001
                    return self._json({"error": f"cannot open the stream: {exc}"}, 502)
                ctype = (upstream.headers.get("Content-Type")
                         or "multipart/x-mixed-replace; boundary=frame")
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                try:
                    while True:
                        chunk = upstream.read(8192)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                except OSError:
                    pass
                finally:
                    try:
                        upstream.close()
                    except Exception:                # noqa: BLE001
                        pass
                return True

            def _stream_rtsp(self, url):
                ffmpeg = app.runtime.ffmpeg_path()
                if not ffmpeg:
                    return self._json({
                        "error": "RTSP needs ffmpeg — install it (brew install "
                                 "ffmpeg) or set WEBDECK_FFMPEG"}, 502)
                cmd = [ffmpeg, "-nostdin", "-loglevel", "error"]
                if url.lower().startswith("rtsp://"):
                    cmd += ["-rtsp_transport", "tcp"]
                height, fps = app.runtime.stream_shape()
                cmd += ["-i", url, "-an", "-vf", f"scale=-2:{height}",
                        "-r", str(fps), "-q:v", "7", "-f", "mpjpeg", "-"]
                try:
                    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                            stderr=subprocess.DEVNULL, bufsize=0)
                except OSError as exc:
                    return self._json({"error": f"cannot run ffmpeg: {exc}"}, 502)
                try:
                    first = proc.stdout.read(8192)
                    if not first:
                        return self._json({
                            "error": "ffmpeg produced no video — check the rtsp URL "
                                     "and its user:pass@ part"}, 502)
                    boundary = "--ffmpeg"
                    for line in first.split(b"\n")[:4]:
                        if line.startswith(b"--"):
                            boundary = line.strip().decode("latin-1")
                            break
                    self.send_response(200)
                    self.send_header("Content-Type",
                                     f"multipart/x-mixed-replace; boundary={boundary}")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(first)
                    while True:
                        chunk = proc.stdout.read(8192)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                except OSError:
                    pass
                finally:
                    try:
                        proc.kill()
                    except Exception:                # noqa: BLE001
                        pass
                return True

            def _do_login(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length).decode("utf-8", "replace") if length else ""
                form = {k: v[0] for k, v in
                        urllib.parse.parse_qs(raw, keep_blank_values=True).items()}
                name = form.get("name") or form.get("username") or ""
                user = app.runtime.check_login(name, form.get("password") or "")
                if not user:
                    return self._ask_to_sign_in("that name and password don't match")
                nxt = form.get("next") or "/"
                if not nxt.startswith("/"):
                    nxt = "/"
                self.send_response(302)
                self.send_header("Location", nxt)
                self.send_header("Set-Cookie", app.login_cookie(user["name"]))
                self.send_header("Content-Length", "0")
                self.end_headers()

            def _body(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b"{}"
                try:
                    return json.loads(raw or b"{}")
                except json.JSONDecodeError:
                    return {}

            def _headers_lower(self):
                return {k.lower(): v for k, v in self.headers.items()}

            def _is_local(self):
                host = (self.client_address or ("",))[0]
                return host in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

            def _ask_to_sign_in(self, message=""):
                parsed = urllib.parse.urlparse(self.path)
                query = urllib.parse.parse_qs(parsed.query)
                next_url = parsed.path or "/"
                if query:
                    next_url += "?" + urllib.parse.urlencode(
                        {k: v[0] for k, v in query.items() if k != "t"})
                if app.runtime.has_accounts():
                    page = (LOGIN_USERS
                            .replace("__ERROR__", f'<p class="err">{message}</p>' if message else "")
                            .replace("__NEXT__", html_escape(next_url)))
                else:
                    page = LOGIN_PAGE
                body = page.encode()
                self.send_response(401)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return False

            def _auth(self):
                """Decide who is asking and remember it on the handler.

                ``self.who`` is "owner" for the Mac itself (loopback), for the
                access token, and when there are no accounts at all; otherwise
                it's the username from the signed session cookie.
                """
                self.who = ""
                headers = self._headers_lower()
                # the cookie wins: pages that cache-bust with a query param used to
                # get 401s here because their 't' was taken for a bad token
                if app.token and cookie_token(headers) == app.token:
                    self.who = "owner"
                    return True
                signed_in = app.session_cookie(headers)
                if signed_in:
                    self.who = signed_in
                    return True
                if self._is_local() and not app.token:
                    # a loopback-only server has nothing to protect: plugin
                    # processes and the Mac's own pages never log in. Once a
                    # token is set the server is on the LAN, and everyone signs in.
                    self.who = "owner"
                    return True
                if not app.token and not app.runtime.has_accounts():
                    self.who = "owner"
                    return True
                parsed = urllib.parse.urlparse(self.path)
                query = urllib.parse.parse_qs(parsed.query)
                supplied = query.get("t", [""])[0]
                if not app.token or supplied != app.token:
                    return self._ask_to_sign_in()
                self.who = "owner"
                if query.get("t"):
                    target = parsed.path or "/"
                    rest = parsed.query.replace("t=" + app.token, "").strip("&")
                    if rest:
                        target += "?" + rest
                    self.send_response(302)
                    self.send_header("Location", target)
                    self.send_header("Set-Cookie",
                                     f"wd_token={app.token}; Path=/; SameSite=Lax")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return False
                return True

            ADMIN_GET = ("/config", "/api/settings", "/api/actions", "/api/plugins",
                         "/api/users", "/api/clipboard")
            ADMIN_PREFIX = ("/api/settings", "/api/import", "/api/plugin-asset",
                            "/pi/", "/api/deck/create")

            def _forbid(self, what="that"):
                body = (f"<!DOCTYPE html><meta charset=utf-8><body style='font:14px "
                        f"system-ui;background:#0b0c10;color:#e7eaf0;display:grid;"
                        f"place-items:center;height:100vh'>"
                        f"<div><h2>Not for this account</h2><p>You're signed in as "
                        f"<b>{html_escape(self.who)}</b>, which can't open {html_escape(what)}."
                        f"</p><p><a style='color:#5b8cff' href='/'>all your decks</a></p>"
                        f"</div>").encode()
                return self._send(403, body, "text/html; charset=utf-8")

            # -- GET ---------------------------------------------------
            def do_GET(self):
                parsed = urllib.parse.urlparse(self.path)
                bare = urllib.parse.unquote(parsed.path)
                query = urllib.parse.parse_qs(parsed.query)
                if bare == "/logout":
                    self.send_response(302)
                    self.send_header("Location", "/login")
                    self.send_header("Set-Cookie",
                                     "wd_user=; Path=/; Max-Age=0; SameSite=Lax")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if bare == "/login" and app.runtime.has_accounts():
                    signed = app.session_cookie(self._headers_lower())
                    if signed:
                        self.send_response(302)
                        self.send_header("Location", query.get("next", ["/"])[0] or "/")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    return self._ask_to_sign_in()
                if not self._auth():
                    return
                path = bare
                if not app.is_admin(self.who) and (
                        path in self.ADMIN_GET
                        or path.startswith(self.ADMIN_PREFIX)):
                    return self._forbid("the configurator")

                if path == "/api/decks":
                    decks = app.runtime.decks_summary()
                    if not app.is_admin(self.who):
                        decks = [d for d in decks
                                 if app.may_use(self.who, d.get("path"))]
                    return self._json(decks)
                if path == "/api/users":
                    return self._json({"users": app.runtime.account_list(),
                                       "decks": app.runtime.deck_paths(),
                                       "on": app.runtime.has_accounts()})
                if path == "/api/whoami":
                    user = app.account_of(self.who) or {}
                    return self._json({
                        "who": self.who or "owner",
                        "owner": app.is_admin(self.who),
                        "accounts": app.runtime.has_accounts(),
                        "decks": user.get("decks") or ["*"]})
                if path == "/api/clipboard":
                    return self._json(app.runtime.clipboard_info())
                if path == "/api/views":
                    return self._json({"tiles": app.runtime.view_tiles(),
                                       "layout": app.runtime.view_layout(),
                                       "columns": app.runtime.view_columns()})
                if path.startswith("/api/stream/"):
                    parts = path.split("/")[-1].split(".")
                    try:
                        index = int(parts[0])
                        pane = int(parts[1]) if len(parts) > 2 else None
                        kind, url = app.runtime.stream_target(index, pane)
                    except KeyError:
                        return self._json({"error": "no such tile"}, 404)
                    except ValueError:
                        return self._json({"error": "bad tile"}, 400)
                    if kind == "mjpeg":
                        return self._stream_mjpeg(url)
                    if kind == "rtsp":
                        return self._stream_rtsp(url)
                    return self._json({"error": "that tile isn't a stream"}, 400)
                if path.startswith("/api/view-status/"):
                    parts = path.split("/")[-1].split(".")
                    try:
                        index = int(parts[0])
                        pane = int(parts[1]) if len(parts) > 2 else None
                        return self._json(app.runtime.view_status(index, pane))
                    except ValueError:
                        return self._json({"ok": False, "error": "bad tile"}, 400)
                if path.startswith("/api/view/"):
                    parts = path.split("/")[-1].split(".")
                    try:
                        index = int(parts[0])
                        pane = int(parts[1]) if len(parts) > 2 else None
                        width = int(query.get("w", ["640"])[0] or 640)
                    except ValueError:
                        return self._json({"error": "bad tile"}, 400)
                    try:
                        data = app.runtime.view_frame(index, width=width, pane=pane)
                    except KeyError:
                        return self._json({"error": "no such tile"}, 404)
                    except Exception as exc:         # noqa: BLE001
                        return self._json({"error": str(exc)}, 502)
                    return self._send(200, data, "image/jpeg")
                if path == "/api/state":
                    page = int(query.get("page", ["0"])[0] or 0)
                    return self._json({"ws_port": app.ws_port,
                                       **app.runtime.page_snapshot(
                                           query.get("deck", [None])[0], page),
                                       "decks": app.runtime.decks_summary()})
                if path == "/api/actions":
                    from . import actions as actions_mod
                    return self._json({
                        "builtins": actions_mod.catalogue(),
                        "plugins": [p.to_json() for p in app.manager.plugins],
                    })
                if path == "/api/plugins":
                    return self._json([p.to_json() for p in app.manager.plugins])
                if path == "/api/settings":
                    return self._json(app.runtime.masked_settings())
                if path.startswith("/api/icons"):
                    want = query.get("q", [""])[0].strip().lower()
                    found = sorted(icons.names())
                    if want:
                        found = [n for n in found if want in n][:300]
                    return self._json({"count": len(found), "names": found})
                if path.startswith("/api/options"):
                    source = query.get("source", [""])[0]
                    target = query.get("input", [""])[0]
                    return self._json(app.runtime.obs_options(source, target))
                if path.startswith("/api/deck/"):
                    deck_id = path.split("/")[-1]
                    if not app.may_use(self.who, app.deck_path(deck_id)):
                        return self._json({"error": "not your deck"}, 403)
                    return self._json(app.runtime.deck_config(deck_id))

                if path == "/" or path == "/index.html":
                    return self._file(os.path.join(STATIC_DIR, "decks.html"), "text/html")
                if path == "/config" or path.startswith("/config/"):
                    return self._file(os.path.join(STATIC_DIR, "config.html"), "text/html")
                if path == "/views" or path.startswith("/views/"):
                    return self._file(os.path.join(STATIC_DIR, "views.html"), "text/html")
                if path.startswith("/static/mdi/"):
                    # the icon font is two files, not one per key
                    rel = path[len("/static/mdi/"):]
                    if rel in MDI_FILES:
                        return self._file(os.path.join(STATIC_DIR, "mdi", rel))
                    return self._json({"error": "not found"}, 404)
                if path.startswith("/static/"):
                    name = path.split("/")[-1]
                    if name in STATIC_FILES:
                        return self._file(os.path.join(STATIC_DIR, name))
                    return self._json({"error": "not found"}, 404)
                if path.startswith("/plugin-asset/"):
                    return self._plugin_asset(path)
                if path.startswith("/pi/"):
                    return self._property_inspector(path)

                deck = app.runtime.deck_by_path(path)
                if deck:
                    if not app.may_use(self.who, deck.get("path")):
                        return self._forbid(f"the deck “{deck.get('name')}”")
                    return self._file(os.path.join(STATIC_DIR, "deck.html"), "text/html")
                body = ("<!DOCTYPE html><meta charset=utf-8>"
                        "<body style='font:14px system-ui;background:#0b0c10;"
                        "color:#e7eaf0;display:grid;place-items:center;height:100vh'>"
                        f"<div><h2>No deck at {path}</h2><p>"
                        "<a style='color:#5b8cff' href='/'>all decks</a> &middot; "
                        "<a style='color:#5b8cff' href='/config'>configure</a>"
                        "</p></div>").encode()
                self._send(404, body, "text/html; charset=utf-8")

            # -- POST / DELETE -----------------------------------------
            POST_ADMIN = ("/api/users", "/api/settings", "/api/import/dump",
                          "/api/import", "/api/decks", "/api/deck/create")

            def _post_allowed(self, path, body):
                """Deck-scoped edits need that deck; settings and users are admin."""
                if app.is_admin(self.who):
                    return True
                if path in self.POST_ADMIN or path.startswith("/api/import") \
                        or path.startswith("/api/users") \
                        or path.startswith("/api/settings"):
                    return False
                deck_id = body.get("deck")
                if not deck_id and path.startswith("/api/deck/"):
                    deck_id = path.split("/")[3]
                if deck_id:
                    return app.may_use(self.who, app.deck_path(deck_id))
                return True

            def do_POST(self):
                path = urllib.parse.urlparse(self.path).path
                if path == "/login":
                    return self._do_login()
                if not self._auth():
                    return
                body = self._body()
                rt = app.runtime
                if app.runtime.has_accounts() and path.startswith("/api/users") \
                        and not app.is_admin(self.who):
                    return self._json({"error": "only an owner can manage accounts"}, 403)
                if not self._post_allowed(path, body):
                    return self._json({"error": "not your deck"}, 403)
                try:
                    if path == "/api/decks":
                        deck = rt.create_deck(body.get("name") or "Deck",
                                              body.get("path"),
                                              int(body.get("cols") or 5),
                                              int(body.get("rows") or 3))
                        return self._json(deck)
                    if path.startswith("/api/deck/") and path.endswith("/update"):
                        deck_id = path.split("/")[3]
                        return self._json(rt.update_deck(
                            deck_id, name=body.get("name"), path=body.get("path"),
                            cols=body.get("cols"), rows=body.get("rows")))
                    if path.startswith("/api/deck/") and path.endswith("/page"):
                        deck_id = path.split("/")[3]
                        rt.add_page(deck_id, body.get("name"))
                        return self._json(rt.deck_config(deck_id))
                    if path == "/api/users":
                        if not app.is_admin(self.who):
                            return self._json({"error": "only an owner can add people"}, 403)
                        user = rt.set_account(body.get("name"),
                                              password=body.get("password") or None,
                                              decks=body.get("decks"),
                                              admin=body.get("admin"))
                        return self._json(user)
                    if path == "/api/users/delete":
                        if not app.is_admin(self.who):
                            return self._json({"error": "only an owner can remove people"}, 403)
                        return self._json({"removed": rt.remove_account(body.get("name"))})
                    if path == "/api/key":
                        inst = rt.set_key(body.get("deck"), body.get("page", 0),
                                          body.get("path") or [], body.get("index"),
                                          body.get("spec") or {})
                        return self._json(inst)
                    if path == "/api/key/settings":
                        inst = rt.update_key_settings(body.get("deck"),
                                                      body.get("page", 0),
                                                      body.get("path") or [],
                                                      body.get("index"),
                                                      body.get("settings") or {})
                        return self._json(inst or {})
                    if path == "/api/key/name":
                        inst = rt.rename_key(body.get("deck"), body.get("page", 0),
                                             body.get("path") or [], body.get("index"),
                                             body.get("name"))
                        return self._json(inst or {})
                    if path == "/api/key/icon":
                        inst = rt.set_key_icon(body.get("deck"), body.get("page", 0),
                                               body.get("path") or [], body.get("index"),
                                               body.get("icon"))
                        return self._json(inst or {})
                    if path == "/api/key/steps":
                        inst = rt.update_multi_steps(body.get("deck"), body.get("page", 0),
                                                     body.get("path") or [],
                                                     body.get("index"),
                                                     body.get("steps") or [])
                        return self._json(inst or {})
                    if path == "/api/key/copy":
                        return self._json(rt.copy_key(
                            body.get("deck"), body.get("page", 0),
                            body.get("path") or [], body.get("index")))
                    if path == "/api/key/paste":
                        return self._json(rt.paste_key(
                            body.get("deck"), body.get("page", 0),
                            body.get("path") or [], body.get("index")))
                    if path == "/api/clipboard":
                        return self._json(rt.clipboard_info())
                    if path == "/api/key/move":
                        rt.move_key(body.get("deck"), body.get("page", 0),
                                    body.get("path") or [],
                                    body.get("from"), body.get("to"))
                        return self._json({"ok": True})
                    if path == "/api/key/delete":
                        rt.remove_key(body.get("deck"), body.get("page", 0),
                                      body.get("path") or [], body.get("index"))
                        return self._json({"ok": True})
                    if path == "/api/settings":
                        return self._json(rt.update_global_settings(body))
                    if path == "/api/settings/test":
                        service = (body or {}).get("service", "obs")
                        if service == "ptz":
                            from . import ptz as ptz_mod
                            settings = rt.ptz_camera((body or {}).get("camera") or 1)
                            if not (settings.get("host") or "").strip():
                                return self._json({
                                    "ok": False, "protocol": settings.get("protocol"),
                                    "error": "no address set for this camera"})
                            camera = ptz_mod.camera_for(settings)
                            ptz_mod.reset_snapshot_cache(camera.host,
                                                         camera.security_port())
                            info = camera.probe()
                            # preview tiles use the still, so check that too
                            try:
                                frame = camera.snapshot()
                                info["snapshot"] = {"ok": True, "bytes": len(frame)}
                            except Exception as exc:         # noqa: BLE001
                                info["snapshot"] = {"ok": False,
                                                    "error": str(exc)}
                            return self._json(info)
                        from . import obs as obs_mod
                        cfg = rt.obs_settings()
                        try:
                            info = obs_mod.probe(cfg.get("host") or "127.0.0.1",
                                                 int(cfg.get("port") or 4455),
                                                 cfg.get("password") or "")
                            return self._json({"ok": True, **info})
                        except Exception as exc:      # noqa: BLE001
                            return self._json({"ok": False, "error": str(exc)})
                    if path == "/api/import":
                        raw = body.get("data") or ""
                        import base64
                        data = base64.b64decode(raw.split(",")[-1]) if raw else b""
                        parsed = importer.parse_profile(data, body.get("name"))
                        deck = rt.create_deck(parsed["name"], None,
                                              parsed["cols"], parsed["rows"],
                                              parsed["pages"])
                        return self._json({"deck": deck, "notes": parsed["notes"],
                                           "stats": parsed["stats"]})
                    if path == "/api/import/dump":
                        import base64
                        raw = body.get("data") or ""
                        data = base64.b64decode(raw.split(",")[-1]) if raw else b""
                        return self._json(importer.dump_structure(data))
                    return self._json({"error": "not found"}, 404)
                except (ValueError, KeyError, IndexError, importer.ImportError_) as exc:
                    return self._json({"error": str(exc)}, 400)
                except Exception as exc:                 # noqa: BLE001
                    return self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)

            def do_DELETE(self):
                if not self._auth():
                    return
                if not app.is_admin(self.who):
                    return self._json({"error": "only an owner can delete a deck"}, 403)
                parsed = urllib.parse.urlparse(self.path)
                query = urllib.parse.parse_qs(parsed.query)
                path = parsed.path
                rt = app.runtime
                try:
                    if path.startswith("/api/deck/") and path.endswith("/page"):
                        deck_id = path.split("/")[3]
                        rt.delete_page(deck_id, int(query.get("index", ["0"])[0]))
                        return self._json(rt.deck_config(deck_id))
                    if path.startswith("/api/deck/"):
                        rt.delete_deck(path.split("/")[-1])
                        return self._json({"ok": True})
                    return self._json({"error": "not found"}, 404)
                except Exception as exc:                 # noqa: BLE001
                    return self._json({"error": str(exc)}, 400)

            # -- plugin assets / property inspectors -------------------
            def _plugin_asset(self, path):
                parts = path.split("/")
                if len(parts) < 4:
                    return self._json({"error": "bad path"}, 400)
                plugin_id = parts[2]
                rel = "/".join(parts[3:])
                plugin = app.manager.by_id.get(plugin_id)
                if not plugin:
                    return self._json({"error": "unknown plugin"}, 404)
                full = os.path.normpath(os.path.join(plugin.path, rel))
                if not (full == plugin.path or full.startswith(plugin.path + os.sep)):
                    return self._json({"error": "forbidden"}, 403)
                return self._file(full)

            def _property_inspector(self, path):
                parts = path.split("/", 3)
                instance_id = parts[2] if len(parts) > 2 else ""
                inst = app.runtime.find(instance_id)
                if not inst:
                    return self._json({"error": "no such key"}, 404)
                if inst.get("kind") != "plugin":
                    return self._json({"error": "not a plugin action"}, 400)
                plugin = app.manager.by_id.get(inst.get("plugin"))
                act = app.manager.action(inst.get("action"))
                if not plugin or not act or not act.pi_path:
                    return self._json({"error": "no property inspector"}, 404)

                sub = parts[3] if len(parts) > 3 else ""
                if sub:
                    full = os.path.normpath(os.path.join(plugin.path, sub))
                    if not (full == plugin.path or full.startswith(plugin.path + os.sep)):
                        return self._json({"error": "forbidden"}, 403)
                    return self._file(full)

                pi_full = os.path.normpath(os.path.join(plugin.path, act.pi_path))
                try:
                    with open(pi_full, encoding="utf-8", errors="replace") as fh:
                        html = fh.read()
                except OSError:
                    return self._json({"error": "PI file missing"}, 404)

                info = {"application": {"version": "6.0.0", "platform": "mac",
                                        "language": "en"},
                        "plugin": {"uuid": inst.get("plugin"), "version": "1.0.0"},
                        "devicePixelRatio": 2,
                        "devices": [{"id": "webdeck", "name": "webdeck",
                                     "size": {"columns": 5, "rows": 3},
                                     "type": 0}]}
                action_info = {"action": inst["action"], "context": inst["id"],
                               "device": "webdeck",
                               "payload": {"settings": inst.get("settings") or {},
                                           "coordinates": {"column": 0, "row": 0},
                                           "controller": "Keypad"}}
                shim = (PI_SHIM
                        .replace("__WS_PORT__", str(app.ws_port))
                        .replace("__INSTANCE_ID__", inst["id"])
                        .replace("__ACTION_UUID__", inst["action"])
                        .replace("__SETTINGS__", json.dumps(inst.get("settings") or {}))
                        .replace("__INFO__", json.dumps(info))
                        .replace("__ACTION_INFO__", json.dumps(action_info)))
                head = f'<base href="/pi/{instance_id}/">'
                if "<head" in html.lower():
                    idx = html.lower().index(">", html.lower().index("<head")) + 1
                    html = html[:idx] + head + shim + html[idx:]
                else:
                    html = head + shim + html
                return self._send(200, html.encode(), "text/html; charset=utf-8")

        return Handler
