"""Deck model v2: several decks, pages, folders, multi-actions, plugin routing.

Everything is addressable by instance id, because a key can now live inside a
folder and an index alone no longer identifies it.

Config file shape (``~/.webdeck/profiles.json``)::

    {
      "version": 2,
      "settings": {"obs": {...}},
      "decks": [
        {"id": "a1b2", "name": "Main", "path": "main",
         "grid": {"cols": 5, "rows": 3},
         "pages": [{"name": "Home", "keys": [instance|null, ...]}]}
      ]
    }

Instance kinds: ``builtin``, ``plugin``, ``folder``, ``multi``.
"""

from __future__ import annotations

import copy
import json
import os
import re
import sys
import threading
import time
import uuid

from . import actions, icons, plugins
from . import users as accounts

DEFAULT_GRID = {"cols": 5, "rows": 3}
RESERVED_PATHS = {"", "api", "config", "pi", "static", "plugin-asset", "docs",
                  "import", "favicon.ico", "index.html"}


def _now():
    return time.time()


def _slug(text, fallback="deck"):
    text = (text or "").strip().lower()
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return text or fallback


class Runtime:
    def __init__(self, config_path, manager: plugins.PluginManager, on_change=None):
        self.path = config_path
        self.manager = manager
        self.on_change = on_change
        self.lock = threading.RLock()
        self.pis: dict[str, object] = {}          # instance id -> PI websocket
        self.clipboard = None                     # copied key, for paste
        # live OBS picture, filled in by observe.OBSMonitor
        self.obs_live = {"connected": False, "scene": None,
                         "muted": {}, "filters": {}, "visible": {}}
        self.timers = {}                          # instance id -> countdown
        self._timer_thread = None
        self._view_cache = {}                     # (tile, width) -> (ts, jpeg)
        self.log: list[str] = []
        self.config = self._default_config()
        self.load()

    # ------------------------------------------------------------------
    # config plumbing
    # ------------------------------------------------------------------
    def _default_config(self):
        cols, rows = DEFAULT_GRID["cols"], DEFAULT_GRID["rows"]
        return {
            "version": 2,
            "settings": {
                "obs": {"host": "127.0.0.1", "port": 4455, "password": ""},
                "ptz": {"cameras": [
                    {"host": "", "port": "", "protocol": "visa-ip", "web_port": 80},
                ]},
                "views": {"tiles": []},
            },
            "decks": [{
                "id": uuid.uuid4().hex[:8],
                "name": "Main",
                "path": "main",
                "grid": {"cols": cols, "rows": rows},
                "pages": [{"name": "Home", "keys": [None] * (cols * rows)}],
            }],
            "global_settings": {},
        }

    def load(self):
        try:
            with open(self.path, encoding="utf-8") as fh:
                cfg = json.load(fh)
            if not isinstance(cfg, dict):
                raise ValueError("config is not an object")
            self.config = self._migrate(cfg)
            self._normalise()
        except FileNotFoundError:
            self.save()
        except (json.JSONDecodeError, ValueError) as exc:
            print(f"[webdeck] ignoring bad config {self.path}: {exc}", file=sys.stderr)
            self.config = self._default_config()

    def _migrate(self, cfg):
        """v1 configs had pages at the top level; wrap them in a single deck."""
        if cfg.get("decks"):
            cfg.setdefault("version", 2)
            return cfg
        pages = cfg.get("pages")
        if not isinstance(pages, list) or not pages:
            return self._default_config()
        grid = cfg.get("grid") or dict(DEFAULT_GRID)
        deck = {
            "id": uuid.uuid4().hex[:8],
            "name": "Main",
            "path": "main",
            "grid": {"cols": int(grid.get("cols", 5)), "rows": int(grid.get("rows", 3))},
            "pages": pages,
        }
        return {
            "version": 2,
            "settings": cfg.get("settings") or
                        {"obs": {"host": "127.0.0.1", "port": 4455, "password": ""}},
            "decks": [deck],
            "global_settings": cfg.get("global_settings") or {},
        }

    def _normalise(self):
        settings = self.config.setdefault("settings", {})
        obs = settings.setdefault("obs", {})
        obs.setdefault("host", "127.0.0.1")
        obs.setdefault("port", 4455)
        obs.setdefault("password", "")
        self._normalise_ptz(settings)
        self._normalise_views(settings)
        auth = self.config.setdefault("auth", {})
        if not isinstance(auth, dict):
            auth = self.config["auth"] = {}
        auth.setdefault("secret", "")
        kept = []
        for user in auth.get("users") or []:
            if not isinstance(user, dict):
                continue
            name = accounts.clean_name(user.get("name"))
            if not name or any(u["name"] == name for u in kept):
                continue          # no blanks, no duplicates
            kept.append({"name": name, "salt": str(user.get("salt") or ""),
                         "hash": str(user.get("hash") or ""),
                         "decks": accounts.clean_decks(user.get("decks")),
                         "admin": bool(user.get("admin"))})
        auth["users"] = kept
        decks = self.config.setdefault("decks", [])
        if not decks:
            self.config["decks"] = self._default_config()["decks"]
            decks = self.config["decks"]
        seen_paths = set()
        for deck in decks:
            deck.setdefault("id", uuid.uuid4().hex[:8])
            deck.setdefault("name", "Deck")
            deck["path"] = self._unique_path(_slug(deck.get("path") or deck["name"]),
                                             seen_paths)
            seen_paths.add(deck["path"])
            grid = deck.setdefault("grid", dict(DEFAULT_GRID))
            grid["cols"] = max(1, int(grid.get("cols", 5)))
            grid["rows"] = max(1, int(grid.get("rows", 3)))
            size = grid["cols"] * grid["rows"]
            pages = deck.setdefault("pages", [])
            if not pages:
                pages.append({"name": "Home", "keys": [None] * size})
            for page in pages:
                page.setdefault("name", "Page")
                keys = page.setdefault("keys", [])
                if len(keys) < size:
                    keys.extend([None] * (size - len(keys)))
                elif len(keys) > size:
                    del keys[size:]
                self._normalise_keys(keys, size)

    def _normalise_keys(self, keys, size):
        for i, inst in enumerate(keys):
            if not inst or not isinstance(inst, dict):
                keys[i] = None
                continue
            inst.setdefault("id", uuid.uuid4().hex[:8])
            inst.setdefault("kind", "builtin")
            inst.setdefault("settings", {})
            inst.setdefault("title", "")
            inst.setdefault("image", None)
            inst.setdefault("state", 0)
            inst.setdefault("last", "")
            if inst["kind"] == "folder":
                kids = inst.setdefault("keys", [])
                if len(kids) < size:
                    kids.extend([None] * (size - len(kids)))
                elif len(kids) > size:
                    del kids[size:]
                self._normalise_keys(kids, size)
            if inst["kind"] == "multi":
                inst.setdefault("steps", [])

    def _unique_path(self, base, taken):
        candidate, n = base, 2
        while candidate in taken or candidate in RESERVED_PATHS:
            candidate = f"{base}-{n}"
            n += 1
        return candidate

    def save(self):
        tmp = self.path + ".tmp"
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self.config, fh, indent=2)
            os.replace(tmp, self.path)
        except OSError as exc:
            print(f"[webdeck] could not save config: {exc}", file=sys.stderr)

    # ------------------------------------------------------------------
    # accounts (several people, one server)
    # ------------------------------------------------------------------
    def _auth(self):
        return self.config.setdefault("auth", {"secret": "", "users": []})

    def has_accounts(self):
        return bool(self._auth().get("users"))

    def account_list(self):
        """Masked — a hash never leaves the server."""
        with self.lock:
            return [accounts.public(u) for u in self._auth().get("users") or []]

    def account(self, name):
        want = accounts.clean_name(name)
        for user in self._auth().get("users") or []:
            if user.get("name") == want:
                return user
        return None

    def auth_secret(self):
        with self.lock:
            secret = self._auth().get("secret") or ""
            if not secret:
                secret = accounts.secrets.token_hex(32)
                self._auth()["secret"] = secret
                self.save()
            return secret

    def deck_paths(self):
        with self.lock:
            return [d.get("path") for d in self.config.get("decks") or []]

    def set_account(self, name, password=None, decks=None, admin=None):
        """Create a user, or change one. A blank password keeps the old hash."""
        slug = accounts.clean_name(name)
        if not slug:
            raise ValueError("a user needs a name (letters, numbers, . _ -)")
        with self.lock:
            user = self.account(slug)
            if user is None:
                user = {"name": slug, "salt": "", "hash": "", "decks": [],
                        "admin": False}
                self._auth()["users"].append(user)
            if password:
                user["salt"], user["hash"] = accounts.hash_password(password)
            if decks is not None:
                user["decks"] = accounts.clean_decks(decks)
            if admin is not None:
                user["admin"] = bool(admin)
            if not user["decks"]:
                user["decks"] = ["*"] if user["admin"] else []
            self.save()
        self.notify()
        return accounts.public(user)

    def remove_account(self, name):
        slug = accounts.clean_name(name)
        with self.lock:
            keep = [u for u in self._auth().get("users") or []
                    if u.get("name") != slug]
            removed = len(keep) != len(self._auth().get("users") or [])
            self._auth()["users"] = keep
            if removed:
                self.save()
        if removed:
            self.notify()
        return removed

    def check_login(self, name, password):
        """-> the account dict, or None. Timing is deliberately uninformative."""
        user = self.account(name)
        if not accounts.check_password(user, password):
            return None
        return user

    def may_use(self, user, deck_path):
        """Owner (None) sees everything; a user only their decks."""
        if user is None:
            return True
        if user.get("admin"):
            return True
        allowed = user.get("decks") or []
        return "*" in allowed or deck_path in allowed

    # ------------------------------------------------------------------
    # global settings (OBS connection etc.)
    # ------------------------------------------------------------------
    def obs_settings(self):
        return self.config.get("settings", {}).get("obs", {}) or {}

    # -- PTZ cameras -----------------------------------------------------
    @staticmethod
    def _clean_camera(raw, inherit=None):
        cam = {"host": "", "port": "", "protocol": "visa-ip", "web_port": 80,
               "user": "", "password": "", "snapshot_path": ""}
        if isinstance(inherit, dict):
            for field in ("host", "protocol", "user", "snapshot_path"):
                cam[field] = inherit.get(field) or cam[field]
            for field in ("port", "web_port"):
                cam[field] = inherit.get(field, cam[field])
            cam["password"] = inherit.get("password") or ""
        if not isinstance(raw, dict):
            return cam
        cam["host"] = str(raw.get("host") or "").strip()
        proto = str(raw.get("protocol") or "visa-ip").strip().lower()
        cam["protocol"] = proto if proto in ("visa-ip", "http") else "visa-ip"
        for field in ("port", "web_port"):
            value = raw.get(field)
            if value in (None, ""):
                continue
            try:
                cam[field] = int(value)
            except (TypeError, ValueError):
                pass
        if raw.get("user") not in (None, ""):
            cam["user"] = str(raw["user"]).strip()
        if raw.get("snapshot_path") not in (None, ""):
            cam["snapshot_path"] = str(raw["snapshot_path"]).strip()
        password = raw.get("password")
        if password == "__clear__":
            cam["password"] = ""
        elif password not in (None, ""):
            cam["password"] = str(password)
        return cam

    def _normalise_ptz(self, settings):
        """Cameras live in a list (max MAX_PTZ_CAMERAS); migrate the old shape."""
        from .ptz import MAX_CAMERAS

        ptz = settings.setdefault("ptz", {})
        cameras = ptz.get("cameras")
        if cameras is None:
            legacy = {k: v for k, v in ptz.items() if k != "cameras"}
            ptz.clear()
            ptz["cameras"] = [legacy] if any(
                v not in (None, "") for v in legacy.values()) else []
            cameras = ptz["cameras"]
        if not isinstance(cameras, list):
            cameras = []
        ptz["cameras"] = [self._clean_camera(c) for c in cameras][:MAX_CAMERAS]

    # -- camera preview tiles --------------------------------------------
    MAX_VIEWS = 6

    @classmethod
    def _clean_tile(cls, raw):
        tile = {"label": "", "kind": "obs", "target": ""}
        if not isinstance(raw, dict):
            return tile
        tile["label"] = str(raw.get("label") or "").strip()[:24]
        kind = str(raw.get("kind") or "obs").strip().lower()
        kinds = {"obs": "obs", "ptz": "ptz", "mjpeg": "mjpeg", "rtsp": "rtsp",
                 "program": "program", "live": "program", "obs-live": "program",
                 "obs_live": "program", "deck": "deck", "clock": "clock"}
        tile["kind"] = kinds.get(kind, "obs")
        tile["target"] = str(raw.get("target") or "").strip()
        # how many grid cells a tile occupies — lets a program preview be wide
        # and two cameras stack next to it
        for field, low, high in (("cols", 1, 4), ("rows", 1, 3)):
            try:
                tile[field] = max(low, min(int(raw.get(field) or 1), high))
            except (TypeError, ValueError):
                tile[field] = 1
        # clock tiles: 12-hour by default, 24-hour if asked
        tile["format"] = "24" if str(raw.get("format") or "").strip() == "24" else "12"
        # a split tile holds two (or four) pictures in the space of one cell
        panes = raw.get("panes")
        if isinstance(panes, list) and len(panes) > 1:
            cleaned = []
            for pane in panes[:4]:
                pane = pane if isinstance(pane, dict) else {}
                kind = str(pane.get("kind") or "ptz").strip().lower()
                cleaned.append({
                    "label": str(pane.get("label") or "").strip()[:16],
                    "kind": kind if kind in ("obs", "ptz", "mjpeg", "rtsp",
                                             "program", "clock") else "ptz",
                    "target": str(pane.get("target") or "").strip(),
                    "format": "24" if str(pane.get("format") or "").strip() == "24"
                              else "12",
                })
            tile["panes"] = cleaned
            tile["split"] = "down" if str(raw.get("split") or "") == "down" else "across"
        # a URL can only be a stream, whatever kind it was saved as — this is how
        # an rtsp:// address ended up being sent to OBS as a source name
        lowered = tile["target"].lower()
        if tile["kind"] in ("obs", "program") and lowered.startswith("rtsp://"):
            tile["kind"] = "rtsp"
        elif tile["kind"] in ("obs", "program") and lowered.startswith(("http://", "https://")):
            tile["kind"] = "mjpeg"
        return tile

    def _normalise_views(self, settings):
        views = settings.setdefault("views", {})
        tiles = views.get("tiles")
        if not isinstance(tiles, list):
            tiles = []
        views["tiles"] = [self._clean_tile(t) for t in tiles][:self.MAX_VIEWS]

    def view_tiles(self):
        raw = (self.config.get("settings", {}).get("views") or {}).get("tiles") or []
        return [self._clean_tile(t) for t in raw]

    def view_tile(self, index):
        tiles = self.view_tiles()
        if not (0 <= int(index) < len(tiles)):
            raise KeyError("no such preview tile")
        return tiles[int(index)]

    LAYOUTS = ("auto", "square", "1", "2", "3")

    def view_columns(self):
        """Column count for the wall: 0 means 'work it out from the layout'."""
        views = self.config.get("settings", {}).get("views") or {}
        try:
            return max(0, min(int(views.get("columns") or 0), 6))
        except (TypeError, ValueError):
            return 0

    def view_layout(self):
        """How the camera wall arranges its tiles: auto, square, or a column count."""
        views = self.config.get("settings", {}).get("views") or {}
        layout = str(views.get("layout") or "auto").strip().lower()
        return layout if layout in self.LAYOUTS else "auto"

    def stream_shape(self):
        """(height, fps) for relayed streams, from the views settings."""
        views = self.config.get("settings", {}).get("views") or {}
        try:
            height = int(views.get("stream_height") or 480)
        except (TypeError, ValueError):
            height = 480
        try:
            fps = int(views.get("stream_fps") or 12)
        except (TypeError, ValueError):
            fps = 12
        return max(180, min(height, 1080)), max(1, min(fps, 30))

    def ffmpeg_path(self):
        """ffmpeg for RTSP tiles: env, then config, then PATH."""
        import shutil as _shutil
        for candidate in (os.environ.get("WEBDECK_FFMPEG"),
                          (self.config.get("settings", {}).get("views") or {})
                          .get("ffmpeg"), "ffmpeg"):
            if not candidate:
                continue
            found = _shutil.which(candidate) or (candidate
                                                 if os.path.exists(candidate) else None)
            if found:
                return found
        return None

    def pane_source(self, index, pane=None):
        """The source a tile (or one of its panes) shows."""
        tile = self.view_tile(index)
        if pane is not None:
            panes = tile.get("panes") or []
            if not (0 <= int(pane) < len(panes)):
                raise KeyError("no such pane")
            return panes[int(pane)]
        return tile

    def stream_target(self, index, pane=None):
        """(kind, url) for a live-stream tile or pane, or (None, None)."""
        source = self.pane_source(index, pane)
        if source.get("kind") in ("mjpeg", "rtsp"):
            target = (source.get("target") or "").strip()
            if target:
                return source["kind"], target
        return None, None

    def view_frame(self, index, width=640, pane=None):
        """A JPEG for preview tile `index` (or one of its panes)."""
        tiles = self.view_tiles()
        if not (0 <= int(index) < len(tiles)):
            raise KeyError("no such preview tile")
        tile = self.pane_source(index, pane)
        target = (tile.get("target") or "").strip()
        # a program tile follows whatever OBS is live, so it needs no target
        if not target and tile.get("kind") != "program":
            raise ValueError("that tile has no source yet")

        cache_key = (int(index), int(width), pane)
        cached = self._view_cache.get(cache_key)
        # OBS pictures (program, a slides source) must be new on each 1 s poll;
        # a camera's own web server is slower, so it gets asked less often
        fresh_for = 1.5 if tile.get("kind") == "ptz" else 0.6
        if cached and time.time() - cached[0] < fresh_for:
            return cached[1]

        if tile.get("kind") == "deck":
            raise ValueError("deck tiles show the deck itself, not a still")
        if tile.get("kind") == "clock":
            raise ValueError("clock tiles are drawn in the browser")
        if tile.get("kind") == "program":
            from . import obs as obs_mod
            cfg = self.obs_settings()
            data = obs_mod.program_screenshot(
                cfg.get("host") or "127.0.0.1", int(cfg.get("port") or 4455),
                cfg.get("password") or "", width=int(width))
        elif tile.get("kind") == "ptz":
            from . import ptz as ptz_mod
            settings = self.ptz_camera(int(target))
            if not (settings.get("host") or "").strip():
                raise ValueError(f"camera {target} isn't set up")
            data = ptz_mod.camera_for(settings).snapshot()
        else:
            from . import obs as obs_mod
            cfg = self.obs_settings()
            data = obs_mod.source_screenshot(
                cfg.get("host") or "127.0.0.1", int(cfg.get("port") or 4455),
                cfg.get("password") or "", target, width=int(width))
        self._view_cache[cache_key] = (time.time(), data)
        return data

    def view_status(self, index, pane=None):
        """Why a tile has (or hasn't) got a picture — for the wall's error text."""
        try:
            data = self.view_frame(index, pane=pane)
        except KeyError as exc:
            return {"ok": False, "error": str(exc).strip("'")}
        except Exception as exc:                 # noqa: BLE001 - shown to the user
            return {"ok": False, "error": str(exc) or exc.__class__.__name__}
        return {"ok": True, "bytes": len(data)}

    def ptz_settings(self):
        return self.config.get("settings", {}).get("ptz", {}) or {}

    # ------------------------------------------------------------------
    # live OBS state + countdown timers
    # ------------------------------------------------------------------
    def obs_state(self):
        with self.lock:
            return {"connected": self.obs_live["connected"],
                    "scene": self.obs_live["scene"],
                    "muted": dict(self.obs_live["muted"]),
                    "filters": {k: dict(v) for k, v in self.obs_live["filters"].items()},
                    "visible": {k: dict(v) for k, v in self.obs_live["visible"].items()}}

    def obs_apply(self, changes):
        """Merge a live update from OBS and repaint the decks."""
        if not changes:
            return
        with self.lock:
            if changes.get("connected") is not None:
                self.obs_live["connected"] = bool(changes["connected"])
            if changes.get("scene") is not None:
                self.obs_live["scene"] = changes["scene"]
            for name, state in (changes.get("muted") or {}).items():
                self.obs_live["muted"][name] = bool(state)
            for source, filters in (changes.get("filters") or {}).items():
                self.obs_live["filters"].setdefault(source, {}).update(
                    {k: bool(v) for k, v in (filters or {}).items()})
            for scene, items in (changes.get("visible") or {}).items():
                self.obs_live["visible"].setdefault(scene, {}).update(
                    {k: bool(v) for k, v in (items or {}).items()})
        self.notify()

    def obs_offline(self):
        with self.lock:
            was = self.obs_live["connected"]
            self.obs_live["connected"] = False
        if was:
            self.notify()

    def start_timer(self, instance_id, seconds, on_end=None, meta=None):
        """(Re)start the countdown shown on a key. Pressing again restarts it.

        ``on_end`` runs once, in the background, when the countdown reaches zero;
        ``meta`` rides along so an action can remember what to do (e.g. which
        scene to go back to) without holding the runtime open.
        """
        if not instance_id:
            return
        seconds = max(1, int(seconds))
        entry = {"ends": time.time() + seconds, "total": seconds,
                 "on_end": on_end, "fired": False}
        entry.update(meta or {})
        with self.lock:
            self.timers[instance_id] = entry
        self._ensure_ticker()
        self.notify()

    def clear_timer(self, instance_id):
        self.timers.pop(instance_id, None)

    def timer_view(self, instance_id):
        entry = self.timers.get(instance_id)
        if not entry:
            return None
        remaining = max(0.0, entry["ends"] - time.time())
        if entry.get("done") and remaining < 1.0:
            remaining = 0.0
        total = entry["total"] or 1
        return {"remaining": round(remaining, 1), "total": total,
                "pct": round(100.0 * remaining / total, 1)}

    def _ensure_ticker(self):
        if self._timer_thread and self._timer_thread.is_alive():
            return
        self._timer_thread = threading.Thread(target=self._tick_timers,
                                              name="timers", daemon=True)
        self._timer_thread.start()

    def _tick_timers(self):
        last_second = {}
        while True:
            time.sleep(0.25)
            due = []
            with self.lock:
                live = {k: v for k, v in self.timers.items()
                        if v["ends"] > time.time() - 5}
                if not live:
                    self._timer_thread = None
                    return
                changed = False
                now = time.time()
                for key_id, entry in live.items():
                    second = int(max(0, entry["ends"] - now))
                    if last_second.get(key_id) != second:
                        last_second[key_id] = second
                        changed = True
                    if now >= entry["ends"] and not entry.get("done"):
                        # one last notify at exactly zero, otherwise the client
                        # keeps whatever it received just under 1s (0:01)
                        entry["done"] = True
                        changed = True
                    if (now >= entry["ends"] and not entry.get("fired")
                            and entry.get("on_end")):
                        entry["fired"] = True
                        due.append(entry["on_end"])
            for callback in due:
                threading.Thread(target=self._run_timer_end,
                                 args=(callback,), daemon=True).start()
            if changed or due:
                self.notify()

    @staticmethod
    def _run_timer_end(callback):
        try:
            callback()
        except Exception:                        # noqa: BLE001
            pass

    def ptz_cameras(self):
        return list(self.ptz_settings().get("cameras") or [])

    def ptz_camera(self, number=1):
        """Camera by 1-based number; empty dict when that slot isn't set up."""
        try:
            n = int(number or 1)
        except (TypeError, ValueError):
            n = 1
        cameras = self.ptz_cameras()
        if 1 <= n <= len(cameras):
            return dict(cameras[n - 1])
        return {}

    def masked_settings(self):
        obs = dict(self.obs_settings())
        password = obs.pop("password", "") or ""
        obs["has_password"] = bool(password)
        obs["password"] = ""
        cameras = []
        for cam in self.ptz_cameras():
            safe = dict(cam)
            has_password = bool(safe.pop("password", ""))
            safe["has_password"] = has_password
            cameras.append(safe)
        views = self.config.get("settings", {}).get("views") or {}
        return {"obs": obs,
                "ptz": {"cameras": cameras},
                "views": {"tiles": [dict(t) for t in self.view_tiles()],
                          "layout": self.view_layout(),
                          "columns": self.view_columns(),
                          "stream_height": views.get("stream_height") or 480,
                          "stream_fps": views.get("stream_fps") or 12}}

    def update_global_settings(self, incoming):
        from . import obs as obs_mod
        obs_in = (incoming or {}).get("obs") or {}
        current = dict(self.obs_settings())
        before = dict(current)
        for field in ("host", "port"):
            if obs_in.get(field) not in (None, ""):
                current[field] = int(obs_in[field]) if field == "port" \
                    else str(obs_in[field]).strip()
        password = obs_in.get("password")
        if password == "__clear__":
            current["password"] = ""
        elif password not in (None, "", "********"):
            current["password"] = password
        ptz_in = (incoming or {}).get("ptz")
        if ptz_in is not None:
            from .ptz import MAX_CAMERAS

            existing_cams = self.ptz_cameras()
            if isinstance(ptz_in.get("cameras"), list):
                # an empty password field means "keep the one you have"
                cameras = [
                    self._clean_camera(c, existing_cams[i] if i < len(existing_cams)
                                       else None)
                    for i, c in enumerate(ptz_in["cameras"])]
            else:
                # single-camera payload: patch camera 1 in place
                cameras = [dict(c) for c in self.ptz_cameras()]
                if not cameras:
                    cameras = [self._clean_camera({})]
                cam = dict(cameras[0])
                for field in ("host", "protocol"):
                    if ptz_in.get(field) not in (None, ""):
                        cam[field] = str(ptz_in[field]).strip()
                for field in ("port", "web_port"):
                    if ptz_in.get(field) not in (None, ""):
                        try:
                            cam[field] = int(ptz_in[field])
                        except (TypeError, ValueError):
                            pass
                cameras[0] = self._clean_camera(cam)
            with self.lock:
                self.config.setdefault("settings", {})["ptz"] = {
                    "cameras": cameras[:MAX_CAMERAS]}
        views_in = (incoming or {}).get("views")
        if views_in is not None and isinstance(views_in.get("tiles"), list):
            tiles = [self._clean_tile(t) for t in views_in["tiles"]]
            previous = (self.config.get("settings", {}).get("views") or {})
            # a payload that only carries tiles must not wipe the other keys
            views = {"tiles": tiles[:self.MAX_VIEWS]}
            for key in ("layout", "columns", "stream_height", "stream_fps"):
                if previous.get(key) not in (None, ""):
                    views[key] = previous[key]
            for key in ("stream_height", "stream_fps"):
                if views_in.get(key) not in (None, ""):
                    try:
                        views[key] = int(views_in[key])
                    except (TypeError, ValueError):
                        pass
            layout = str(views_in.get("layout") or "").strip().lower()
            if layout in self.LAYOUTS:
                views["layout"] = layout
            if views_in.get("columns") not in (None, ""):
                try:
                    views["columns"] = max(0, min(int(views_in["columns"]), 6))
                except (TypeError, ValueError):
                    pass
            with self.lock:
                self.config.setdefault("settings", {})["views"] = views
        with self.lock:
            self.config.setdefault("settings", {})["obs"] = current
            self.save()
        if (before.get("host"), before.get("port"), before.get("password")) != \
                (current.get("host"), current.get("port"), current.get("password")):
            obs_mod.reset_clients()
        self.notify()
        return self.masked_settings()

    def obs_options(self, source, target=""):
        from . import obs as obs_mod
        cfg = self.obs_settings()
        host = cfg.get("host") or "127.0.0.1"
        port = int(cfg.get("port") or 4455)
        password = cfg.get("password") or ""
        try:
            if source == "obs.scenes":
                return {"options": obs_mod.list_scenes(host, port, password)}
            if source == "obs.sources":
                return {"options": obs_mod.list_sources(host, port, password)}
            if source == "obs.filters":
                if not target:
                    return {"options": [], "error": "pick a source first"}
                return {"options": obs_mod.list_filters(host, port, password, target)}
            return {"options": [], "error": f"unknown option source {source}"}
        except Exception as exc:                 # noqa: BLE001
            return {"options": [], "error": f"OBS unreachable: {exc}"}

    # ------------------------------------------------------------------
    # decks
    # ------------------------------------------------------------------
    def decks(self):
        return self.config.get("decks", [])

    def deck(self, deck_id=None):
        decks = self.decks()
        if deck_id:
            for d in decks:
                if d["id"] == deck_id:
                    return d
        return decks[0] if decks else None

    def page_names(self, deck_id=None):
        deck = self.deck(deck_id)
        if not deck:
            return []
        return [p.get("name") or f"Page {i}" for i, p in enumerate(deck["pages"])]

    def deck_of(self, instance_id):
        """Which deck a key lives on — a key can be on any deck."""
        for deck in self.decks():
            if self.find(instance_id, deck):
                return deck
        return None

    def deck_by_path(self, path):
        path = (path or "").strip("/").lower()
        for d in self.decks():
            if d["path"] == path:
                return d
        return None

    def create_deck(self, name, path=None, cols=5, rows=3, pages=None):
        with self.lock:
            taken = {d["path"] for d in self.decks()}
            deck = {
                "id": uuid.uuid4().hex[:8],
                "name": (name or "Deck").strip() or "Deck",
                "path": self._unique_path(_slug(path or name or "deck"), taken),
                "grid": {"cols": max(1, int(cols)), "rows": max(1, int(rows))},
                "pages": pages or [],
            }
            size = deck["grid"]["cols"] * deck["grid"]["rows"]
            if not deck["pages"]:
                deck["pages"] = [{"name": "Home", "keys": [None] * size}]
            self.config["decks"].append(deck)
            self._normalise()
            self.save()
        self.notify()
        return deck

    def update_deck(self, deck_id, **changes):
        deck = self.deck(deck_id)
        if not deck:
            raise KeyError(deck_id)
        with self.lock:
            if changes.get("name"):
                deck["name"] = str(changes["name"]).strip() or deck["name"]
            if changes.get("path"):
                taken = {d["path"] for d in self.decks() if d is not deck}
                deck["path"] = self._unique_path(_slug(changes["path"]), taken)
            if changes.get("cols") is not None or changes.get("rows") is not None:
                deck["grid"]["cols"] = max(1, int(changes.get("cols")
                                                  or deck["grid"]["cols"]))
                deck["grid"]["rows"] = max(1, int(changes.get("rows")
                                                  or deck["grid"]["rows"]))
            self._normalise()
            self.save()
        self.notify()
        return deck

    def delete_deck(self, deck_id):
        with self.lock:
            if len(self.decks()) <= 1:
                raise ValueError("cannot delete the last deck")
            self.config["decks"] = [d for d in self.decks() if d["id"] != deck_id]
            self.save()
        self.notify()

    def add_page(self, deck_id, name=None):
        deck = self.deck(deck_id)
        size = deck["grid"]["cols"] * deck["grid"]["rows"]
        with self.lock:
            deck["pages"].append({"name": name or f"Page {len(deck['pages'])}",
                                  "keys": [None] * size})
            self.save()
        self.notify()
        return deck

    def delete_page(self, deck_id, index):
        deck = self.deck(deck_id)
        with self.lock:
            if len(deck["pages"]) <= 1:
                raise ValueError("cannot delete the last page")
            if 0 <= int(index) < len(deck["pages"]):
                deck["pages"].pop(int(index))
                self.save()
        self.notify()

    # ------------------------------------------------------------------
    # finding instances (they may be nested inside folders)
    # ------------------------------------------------------------------
    def walk(self, deck=None):
        """Yield (container_list, index, instance) for every key in a deck.

        ``deck`` may be a deck dict, a deck id or None (the first deck).
        """
        if isinstance(deck, str):
            deck = self.deck(deck)
        deck = deck or self.deck()
        for page in deck["pages"]:
            for item in self._walk_keys(page["keys"]):
                yield item

    def _walk_keys(self, keys):
        for i, inst in enumerate(keys):
            if inst:
                yield keys, i, inst
                if inst.get("kind") == "folder":
                    for sub in self._walk_keys(inst.get("keys") or []):
                        yield sub

    def find(self, instance_id, deck=None):
        if not instance_id:
            return None
        wanted = str(instance_id).split("#")[0]
        if isinstance(deck, str):
            deck = self.deck(deck)
        for _keys, _i, inst in self.walk(deck or self.deck()):
            if inst.get("id") == wanted:
                return inst
        return None

    def _keys_at(self, deck_id, page_index, path):
        """Resolve an edit location: deck page + folder path (instance ids)."""
        deck = self.deck(deck_id)
        if not deck:
            raise KeyError(deck_id)
        page_index = int(page_index or 0)
        if not (0 <= page_index < len(deck["pages"])):
            raise IndexError("page out of range")
        keys = deck["pages"][page_index]["keys"]
        size = deck["grid"]["cols"] * deck["grid"]["rows"]
        for hop in path or []:
            inst = next((k for k in keys if k and k.get("id") == hop), None)
            if not inst or inst.get("kind") != "folder":
                raise KeyError(f"no folder {hop}")
            keys = inst.setdefault("keys", [])
            if len(keys) < size:
                keys.extend([None] * (size - len(keys)))
        return deck, keys

    # ------------------------------------------------------------------
    # editing keys
    # ------------------------------------------------------------------
    def make_instance(self, spec):
        kind = spec.get("kind", "builtin")
        inst = {
            "id": uuid.uuid4().hex[:8],
            "kind": kind,
            "action": spec.get("action"),
            "settings": dict(spec.get("settings") or {}),
            "title": "",
            "image": None,
            "state": 0,
            "last": "",
        }
        if spec.get("name"):
            inst["name"] = spec["name"]
        if kind == "builtin":
            bi = actions.get(inst["action"])
            if not bi:
                raise ValueError(f"unknown builtin action {inst['action']}")
            if not inst["settings"]:
                inst["settings"] = bi.defaults()
            inst["title"] = self._builtin_title(bi, inst["settings"])
            if spec.get("icon"):
                # a per-key icon wins over the action's own
                inst["icon"] = str(spec["icon"]).strip()[:60]
        elif kind == "plugin":
            act = self.manager.action(inst["action"])
            if not act:
                raise ValueError(f"unknown plugin action {inst['action']}")
            inst["plugin"] = spec.get("plugin") or act.manifest.id
        elif kind == "folder":
            inst["name"] = spec.get("name") or "Folder"
            inst["keys"] = list(spec.get("keys") or [])
            inst["icon"] = spec.get("icon") or "mdi-folder-outline"
            inst["title"] = inst["name"]
        elif kind == "multi":
            inst["steps"] = list(spec.get("steps") or [])
            inst["name"] = spec.get("name") or "Multi action"
            inst["title"] = inst["name"]
            inst["icon"] = spec.get("icon") or "mdi-vector-combine"
        else:
            raise ValueError(f"unknown key kind {kind}")
        return inst

    def set_key(self, deck_id, page_index, path, index, spec):
        with self.lock:
            deck, keys = self._keys_at(deck_id, page_index, path)
            if not (0 <= int(index) < len(keys)):
                raise IndexError("key out of range")
            inst = self.make_instance(spec)
            if inst.get("kind") == "folder":
                # a fresh folder must have one slot per key on the deck grid
                size = deck["grid"]["cols"] * deck["grid"]["rows"]
                kids = inst.setdefault("keys", [])
                if len(kids) < size:
                    kids.extend([None] * (size - len(kids)))
            keys[int(index)] = inst
            self.save()
        self._activate(inst, deck)
        self.notify()
        return inst

    def remove_key(self, deck_id, page_index, path, index):
        with self.lock:
            _deck, keys = self._keys_at(deck_id, page_index, path)
            if not (0 <= int(index) < len(keys)):
                return
            inst = keys[int(index)]
            keys[int(index)] = None
            self.save()
        if inst:
            self.timers.pop(inst.get("id"), None)
        if inst and inst.get("kind") == "plugin":
            self._send_plugin(inst, "willDisappear", self._appear_payload(inst))
        self.notify()

    # -- copy / paste ----------------------------------------------------
    def _clone_key(self, spec):
        """Deep copy with fresh ids (folder children included, or ids collide)."""
        clone = json.loads(json.dumps(spec))

        def reid(node):
            if not isinstance(node, dict):
                return node
            node["id"] = uuid.uuid4().hex[:8]
            node["state"] = 0
            node["last"] = ""
            node.pop("flash", None)
            node.pop("flash_at", None)
            for child in node.get("keys") or []:
                reid(child)
            return node

        return reid(clone)

    def clipboard_info(self):
        clip = self.clipboard
        if not clip:
            return {"has": False}
        label = (clip.get("title") or clip.get("name")
                 or clip.get("action") or "key")
        return {"has": True, "label": label, "kind": clip.get("kind")}

    def copy_key(self, deck_id, page_index, path, index):
        with self.lock:
            _deck, keys = self._keys_at(deck_id, page_index, path)
            if not (0 <= int(index) < len(keys)):
                raise IndexError("key out of range")
            inst = keys[int(index)]
            if not inst:
                raise ValueError("that key is empty")
            self.clipboard = json.loads(json.dumps(inst))
        return self.clipboard_info()

    def paste_key(self, deck_id, page_index, path, index):
        if not self.clipboard:
            raise ValueError("nothing has been copied yet")
        with self.lock:
            deck, keys = self._keys_at(deck_id, page_index, path)
            if not (0 <= int(index) < len(keys)):
                raise IndexError("key out of range")
            inst = self._clone_key(self.clipboard)
            if inst.get("kind") == "folder":
                size = deck["grid"]["cols"] * deck["grid"]["rows"]
                kids = inst.setdefault("keys", [])
                if len(kids) < size:
                    kids.extend([None] * (size - len(kids)))
                elif len(kids) > size:
                    del kids[size:]
            keys[int(index)] = inst
            self.save()
        self._activate(inst, deck)
        self.notify()
        return inst

    def move_key(self, deck_id, page_index, path, src, dst):
        """Swap two slots of the current page/folder.

        Dragging a key onto another key swaps them; dragging onto an empty slot
        leaves the empty slot behind, which is what "move" should do.
        """
        src, dst = int(src), int(dst)
        if src == dst:
            return
        with self.lock:
            _deck, keys = self._keys_at(deck_id, page_index, path)
            if not (0 <= src < len(keys) and 0 <= dst < len(keys)):
                raise IndexError("key out of range")
            keys[src], keys[dst] = keys[dst], keys[src]
            self.save()
        self.notify()

    def update_key_settings(self, deck_id, page_index, path, index, settings):
        with self.lock:
            _deck, keys = self._keys_at(deck_id, page_index, path)
            inst = keys[int(index)] if 0 <= int(index) < len(keys) else None
            if not inst:
                return None
            inst["settings"] = settings or {}
            if inst.get("kind") == "builtin":
                bi = actions.get(inst["action"])
                if bi:
                    inst["title"] = self._builtin_title(bi, inst["settings"])
            self.save()
        if inst.get("kind") == "plugin":
            self._send_plugin(inst, "didReceiveSettings",
                              {"payload": {"settings": inst["settings"]}})
        self.notify()
        return inst

    def rename_key(self, deck_id, page_index, path, index, name):
        with self.lock:
            _deck, keys = self._keys_at(deck_id, page_index, path)
            inst = keys[int(index)] if 0 <= int(index) < len(keys) else None
            if not inst:
                return None
            inst["name"] = str(name or "")
            if inst.get("kind") in ("folder", "multi"):
                inst["title"] = inst["name"]
            self.save()
        self.notify()
        return inst

    def set_key_icon(self, deck_id, page_index, path, index, icon):
        """A key's icon: an MDI name ("mdi-play", "play"), an emoji, or "" to go
        back to whatever the action draws by default."""
        with self.lock:
            _deck, keys = self._keys_at(deck_id, page_index, path)
            inst = keys[int(index)] if 0 <= int(index) < len(keys) else None
            if not inst:
                return None
            text = str(icon or "").strip()[:60]
            if text:
                inst["icon"] = text
            else:
                inst.pop("icon", None)
            self.save()
        self.notify()
        return inst

    def update_multi_steps(self, deck_id, page_index, path, index, steps):
        with self.lock:
            _deck, keys = self._keys_at(deck_id, page_index, path)
            inst = keys[int(index)] if 0 <= int(index) < len(keys) else None
            if not inst or inst.get("kind") != "multi":
                raise ValueError("not a multi-action")
            inst["steps"] = list(steps or [])
            self.save()
        self.notify()
        return inst

    # ------------------------------------------------------------------
    # plugin plumbing
    # ------------------------------------------------------------------
    def _builtin_title(self, bi, settings):
        if bi.id in ("label", "button"):
            return settings.get("title", "")
        short = {
            "obs.record.toggle": "REC", "obs.record.start": "REC",
            "obs.record.stop": "rec", "obs.stream.toggle": "LIVE",
            "obs.stream.start": "LIVE", "obs.stream.stop": "live",
            "obs.replay.save": "replay", "obs.virtualcam.toggle": "cam",
            "obs.source.mute.toggle": "mute", "obs.source.visibility.toggle": "source",
            "ptz.home": "home", "ptz.focus.snap": "snap", "ptz.tracking": "track",
            "ptz.exposure": "exposure",
        }
        if bi.id in short:
            return short[bi.id]
        if bi.id == "obs.scene.set":
            return (settings.get("scene") or "scene")[:12]
        if bi.id == "obs":
            return settings.get("command", "obs")[:10]
        if bi.id == "obs.source.mute.toggle":
            return (settings.get("source") or "mute")[:14]
        if bi.id in ("obs.source.visibility.toggle", "obs.source.visibility.timer"):
            return (settings.get("source") or "source")[:14]
        if bi.id in ("obs.source.filter.toggle", "obs.source.filter.timer"):
            return (settings.get("filter") or "filter")[:14]
        if bi.id in ("obs.scene.set", "obs.scene.timer"):
            return (settings.get("scene") or "scene")[:14]
        if bi.id.startswith("ptz."):
            if bi.id in ("ptz.preset", "ptz.preset.save"):
                return f"P{settings.get('preset', '')}"
            if bi.id == "ptz.move":
                return str(settings.get("direction", "move"))[:8]
            if bi.id == "ptz.zoom":
                return "zoom " + str(settings.get("direction", "in"))
            if bi.id == "ptz.focus":
                return "focus " + str(settings.get("mode", "auto"))
            if bi.id == "ptz.tracking":
                return "TRACK " + str(settings.get("mode", "toggle"))
            if bi.id == "ptz.exposure":
                return {"up": "exp +", "down": "exp −",
                        "reset": "exp 0"}.get(str(settings.get("direction", "up")), "exp")
            return "PTZ"
        if bi.id == "app":
            return os.path.splitext(os.path.basename(settings.get("app", "")))[0][:10]
        return settings.get("title") or ""

    def _obs_bits(self, view, inst):
        """Whatever the key needs to show about OBS right now."""
        action = str(inst.get("action") or "")
        if inst.get("kind") != "builtin" or not action.startswith("obs."):
            return
        settings = inst.get("settings") or {}
        live = self.obs_live
        view["obs_connected"] = bool(live["connected"])

        if action in ("obs.scene.set", "obs.scene.timer"):
            wanted = settings.get("scene")
            view["active"] = bool(wanted) and wanted == live["scene"]
        elif action == "obs.source.mute.toggle":
            name = settings.get("source")
            if name:
                view["title"] = str(name)[:14]
                muted = live["muted"].get(name)
                if muted is not None:
                    view["muted"] = bool(muted)
                    view["subtitle"] = "muted" if muted else "live"
        elif action in ("obs.source.visibility.toggle", "obs.source.visibility.timer"):
            source = settings.get("source")
            scene = settings.get("scene") or live["scene"]
            if source:
                view["title"] = str(source)[:14]
                shown = (live["visible"].get(scene) or {}).get(source)
                if shown is not None:
                    view["active"] = bool(shown)
                    view["subtitle"] = "shown" if shown else "hidden"
        elif action in ("obs.source.filter.toggle", "obs.source.filter.timer"):
            source, name = settings.get("source"), settings.get("filter")
            if name:
                view["title"] = str(name)[:14]
            if source and name:
                enabled = (live["filters"].get(source) or {}).get(name)
                if enabled is not None:
                    view["active"] = bool(enabled)
                    view["subtitle"] = "on" if enabled else "off"

        timer = self.timer_view(inst.get("id"))
        if timer:
            view["timer"] = timer

    def _session(self, inst):
        sess = self.manager.session(inst["plugin"])
        if sess.on_event is None:
            sess.on_event = self._make_plugin_handler(sess)
        return sess

    def _send_plugin(self, inst, event, payload=None, context=None):
        try:
            sess = self._session(inst)
        except plugins.PluginError as exc:
            inst["last"] = f"plugin error: {exc}"
            self.notify()
            return
        sess.send(context or inst["id"], event, payload)

    def _activate(self, inst, deck=None):
        if inst.get("kind") != "plugin":
            return
        try:
            sess = self._session(inst)
        except plugins.PluginError as exc:
            inst["last"] = f"plugin error: {exc}"
            self.notify()
            return
        sess.send(inst["id"], "willAppear", self._appear_payload(inst, deck))
        sess.send(inst["id"], "didReceiveSettings",
                  {"payload": {"settings": inst.get("settings", {})}})

    def _appear_payload(self, inst, deck=None):
        return {"payload": {"settings": inst.get("settings", {}),
                            "coordinates": {"column": 0, "row": 0},
                            "state": inst.get("state", 0),
                            "isInMultiAction": False}}

    def _make_plugin_handler(self, sess):
        def handler(msg):
            self._on_plugin_event(sess, msg)
        return handler

    def _on_plugin_event(self, sess, msg):
        event = msg.get("event")
        context = msg.get("context") or ""
        payload = msg.get("payload") or {}
        inst = self.find(context)
        if inst is None:
            return
        changed = False
        if event == "setTitle":
            inst["title"] = payload.get("title", "")
            changed = True
        elif event == "setImage":
            inst["image"] = payload.get("image")
            changed = True
        elif event == "setState":
            inst["state"] = int(payload.get("state", 0) or 0)
            changed = True
        elif event == "setSettings":
            inst["settings"] = payload
            changed = True
            sess.send(context, "didReceiveSettings", {"payload": {"settings": payload}})
        elif event == "getSettings":
            sess.send(context, "didReceiveSettings",
                      {"payload": {"settings": inst.get("settings", {})}})
        elif event == "setGlobalSettings":
            self.config.setdefault("global_settings", {})[sess.plugin.id] = payload
            changed = True
            self.save()
        elif event == "getGlobalSettings":
            gs = self.config.get("global_settings", {}).get(sess.plugin.id, {})
            sess.send(context, "didReceiveGlobalSettings", {"payload": {"settings": gs}})
        elif event == "logMessage":
            inst["last"] = str(payload.get("message", ""))[:200]
            changed = True
        elif event in ("showAlert", "showOk"):
            inst["flash"] = "alert" if event == "showAlert" else "ok"
            inst["flash_at"] = _now()
            changed = True
        elif event == "openUrl":
            self._open_url(payload.get("url", ""))
        elif event == "sendToPropertyInspector":
            pi = self.pis.get(inst["id"])
            if pi:
                try:
                    pi.send_json({"event": "sendToPropertyInspector",
                                  "action": inst["action"], "context": inst["id"],
                                  "payload": payload})
                except OSError:
                    pass
        if changed:
            self.notify()

    @staticmethod
    def _open_url(url):
        import subprocess
        if not url:
            return
        try:
            if sys.platform == "darwin":
                subprocess.Popen(["open", url])
            else:
                import webbrowser
                webbrowser.open(url)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # pressing
    # ------------------------------------------------------------------
    def press(self, instance_id, down=True, deck_id=None):
        """Returns a navigation hint ({"action": "open"/"back"}) or None."""
        deck = self.deck(deck_id)
        inst = self.find(instance_id, deck)
        if not inst:
            return None
        kind = inst.get("kind")
        if kind == "folder":
            return {"action": "open", "id": inst["id"],
                    "name": inst.get("name") or "Folder"}
        if kind == "plugin":
            self._send_plugin(inst, "keyDown" if down else "keyUp",
                              {"action": inst["action"],
                               "payload": {"settings": inst.get("settings", {}),
                                           "coordinates": {"column": 0, "row": 0},
                                           "state": inst.get("state", 0),
                                           "isInMultiAction": False}})
            return None
        if kind == "multi":
            if down:
                threading.Thread(target=self._run_multi, args=(inst,),
                                 daemon=True).start()
            return None
        if not down:
            bi = actions.get(inst.get("action"))
            if bi is not None and bi.holds:
                self._run_builtin(inst, bi, release=True)
            else:
                self.notify()
            return None
        bi = actions.get(inst.get("action"))
        if not bi:
            return None
        if bi.id == "back":
            return {"action": "back"}
        result = self._run_builtin(inst, bi)
        # a page key carries the destination back to the client that pressed it
        if result and result.get("page") is not None:
            value = result["page"]
            if isinstance(value, str) and value in ("next", "prev"):
                return {"page": value}
            try:
                return {"page": int(value)}
            except (TypeError, ValueError):
                return None
        return None

    def _run_builtin(self, inst, bi, runtime=None, release=False):
        try:
            settings = inst.get("settings")
            holder = runtime or self
            if release:
                result = bi.release(settings, holder, inst.get("id"))
            else:
                result = bi.run(settings, holder, inst.get("id"))
        except Exception as exc:                 # noqa: BLE001
            result = {"flash": "alert", "log": f"{type(exc).__name__}: {exc}"}
        if result.get("title") is not None:
            inst["title"] = result["title"]
        if result.get("log"):
            inst["last"] = str(result["log"])[:200]
        if result.get("flash"):
            inst["flash"] = result["flash"]
            inst["flash_at"] = _now()
        self.notify()
        return result

    def _run_multi(self, inst):
        steps = inst.get("steps") or []
        inst["last"] = "running"
        self.notify()
        for n, step in enumerate(steps):
            step = step or {}
            delay = float(step.get("delay") or 0)
            if delay:
                time.sleep(min(delay, 30))
            sub = step.get("action") or {}
            if sub.get("kind") == "plugin" and sub.get("action"):
                plugin = sub.get("plugin") or ""
                if not plugin:
                    act = self.manager.plugin_of_action(sub["action"])
                    plugin = act.id if act else ""
                if not plugin:
                    continue
                fake = {"plugin": plugin, "id": f"{inst['id']}#{n}",
                        "action": sub["action"],
                        "settings": sub.get("settings") or {}, "state": 0, "last": ""}
                payload = {"settings": fake["settings"],
                           "coordinates": {"column": 0, "row": 0},
                           "state": 0, "isInMultiAction": True}
                try:
                    sess = self._session(fake)
                    sess.send(fake["id"], "willAppear", {"payload": payload})
                    sess.send(fake["id"], "keyDown",
                              {"action": fake["action"], "payload": payload})
                    sess.send(fake["id"], "keyUp",
                              {"action": fake["action"], "payload": payload})
                except plugins.PluginError as exc:
                    inst["last"] = f"plugin error: {exc}"
            else:
                bi = actions.get(sub.get("action"))
                if not bi:
                    continue
                holder = {"id": inst["id"], "settings": sub.get("settings") or {},
                          "title": inst.get("title"), "state": 0, "last": ""}
                result = self._run_builtin(holder, bi)
                if result.get("title"):
                    inst["title"] = result["title"]
        inst["flash"] = "ok"
        inst["flash_at"] = _now()
        inst["last"] = f"multi ran {len(steps)} step(s)"
        self.notify()

    # ------------------------------------------------------------------
    # property inspector
    # ------------------------------------------------------------------
    def pi_open(self, instance_id, conn):
        with self.lock:
            self.pis[instance_id] = conn
        inst = self.find(instance_id)
        if inst and inst.get("kind") == "plugin":
            self._send_plugin(inst, "propertyInspectorDidAppear",
                              {"action": inst["action"]})
        return inst

    def pi_close(self, instance_id):
        with self.lock:
            self.pis.pop(instance_id, None)
        inst = self.find(instance_id)
        if inst and inst.get("kind") == "plugin":
            self._send_plugin(inst, "propertyInspectorDidDisappear",
                              {"action": inst["action"]})

    def pi_message(self, instance_id, text):
        try:
            msg = json.loads(text)
        except json.JSONDecodeError:
            return
        inst = self.find(instance_id)
        if not inst:
            return
        event = msg.get("event")
        payload = msg.get("payload")
        if event == "sendToPlugin":
            if inst.get("kind") == "plugin":
                self._send_plugin(inst, "sendToPlugin",
                                  {"action": inst["action"], "payload": payload})
        elif event == "setSettings":
            if payload is not None:
                inst["settings"] = payload
                self.save()
                if inst.get("kind") == "plugin":
                    self._send_plugin(inst, "didReceiveSettings",
                                      {"payload": {"settings": payload}})
                self.notify()
        elif event == "getSettings":
            pi = self.pis.get(instance_id)
            if pi:
                try:
                    pi.send_json({"event": "didReceiveSettings",
                                  "action": inst.get("action"),
                                  "context": instance_id,
                                  "payload": {"settings": inst.get("settings", {})}})
                except OSError:
                    pass
            elif inst.get("kind") == "plugin":
                self._send_plugin(inst, "getSettings", {"action": inst["action"]})

    # ------------------------------------------------------------------
    # views
    # ------------------------------------------------------------------
    def notify(self):
        now = _now()
        for deck in self.decks():
            for _keys, _i, inst in self.walk(deck):
                if inst.get("flash") and now - inst.get("flash_at", 0) > 1.2:
                    inst["flash"] = None
        if self.on_change:
            try:
                self.on_change()
            except Exception:
                pass

    def page_label(self, inst):
        """What a page key should say: a custom label, else where it goes."""
        settings = inst.get("settings") or {}
        label = str(settings.get("label") or "").strip()
        if label:
            return label
        raw = settings.get("page")
        if isinstance(raw, str):
            raw = raw.strip().lower()
        if raw in ("next", "", None):
            return "Next ▸"
        if raw == "prev":
            return "◂ Prev"
        try:
            number = int(raw)
        except (TypeError, ValueError):
            return ""
        deck = self.deck_of(inst.get("id")) or self.deck()
        pages = [p.get("name") or f"Page {i}"
                 for i, p in enumerate((deck or {}).get("pages") or [])]
        if 0 <= number < len(pages):
            return f"→ {pages[number]}"
        return f"Page {number}"

    def key_view(self, inst, key_index=0):
        if not inst:
            return None
        bi = actions.get(inst.get("action")) if inst.get("kind") == "builtin" else None
        act = None
        if inst.get("kind") == "plugin":
            act = self.manager.action(inst.get("action"))
        name = inst.get("name") or (act.name if act else (bi.name if bi else ""))
        # the icon is a name from the bundled MDI font, an emoji, or nothing;
        # the renderer needs to know which, so it doesn't print "mdi-play" on a key
        raw_icon = str(inst.get("icon") or (bi.icon if bi else "") or "")
        within = icons.normalize(raw_icon)
        view = {
            "id": inst.get("id"),
            "key": key_index,
            "kind": inst.get("kind"),
            "action": inst.get("action"),
            "plugin": inst.get("plugin"),
            "name": name,
            "icon": raw_icon,
            "mdi": within,
            "title": inst.get("title") or "",
            "image": inst.get("image"),
            "state": inst.get("state", 0),
            "states": (act.state_count if act else 1),
            "has_pi": bool(act and act.pi_path),
            "settings": inst.get("settings", {}),
            "last": inst.get("last", ""),
            "flash": inst.get("flash"),
        }
        if (inst.get("kind") == "builtin" and inst.get("action") == "page"):
            # page keys name themselves, so a row of them makes sense at a glance
            view["title"] = self.page_label(inst) or view["title"]
        self._obs_bits(view, inst)
        if (inst.get("kind") == "builtin"
                and str(inst.get("action") or "").startswith("ptz.")):
            try:
                view["cam"] = int((inst.get("settings") or {}).get("camera") or 1)
            except (TypeError, ValueError):
                view["cam"] = 1
        if inst.get("kind") == "folder":
            view["keys"] = [self.key_view(k, i) if k else None
                            for i, k in enumerate(inst.get("keys") or [])]
            view["icon"] = inst.get("icon") or "mdi-folder-outline"
        if inst.get("kind") == "multi":
            view["steps"] = copy.deepcopy(inst.get("steps") or [])
            view["icon"] = inst.get("icon") or "mdi-vector-combine"
        return view

    def page_snapshot(self, deck_id=None, page_index=0):
        deck = self.deck(deck_id)
        if not deck:
            return {}
        page_index = max(0, min(int(page_index), len(deck["pages"]) - 1))
        return {
            "id": deck["id"],
            "name": deck["name"],
            "path": deck["path"],
            "grid": deck["grid"],
            "pages": [p.get("name") or f"Page {i}" for i, p in enumerate(deck["pages"])],
            "page": page_index,
            "keys": [self.key_view(k, i) if k else None
                     for i, k in enumerate(deck["pages"][page_index]["keys"])],
            "builtins": actions.catalogue(),
        }

    def deck_config(self, deck_id=None):
        deck = self.deck(deck_id)
        return copy.deepcopy(deck) if deck else {}

    def decks_summary(self):
        out = []
        for d in self.decks():
            used = sum(1 for _k, _i, _inst in self.walk(d))
            out.append({
                "id": d["id"],
                "name": d["name"],
                "path": d["path"],
                "url": "/" + d["path"],
                "grid": d["grid"],
                "pages": len(d["pages"]),
                "keys": used,
            })
        return out
