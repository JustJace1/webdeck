"""Loading and running real Stream Deck plugins (.sdPlugin bundles).

A Stream Deck plugin is a directory `Foo.sdPlugin` containing a manifest.json
and a Node script. The Stream Deck app starts that script with four arguments:

    node plugin.js -port <port> -pluginUUID <uuid> \
         -registerEvent registerPlugin -info <json>

and the script then opens a WebSocket to that port and announces itself with
{"event": "registerPlugin", "uuid": "<uuid>"}. Everything after that is JSON
events in both directions. That is the whole contract — this module implements
it, including the property inspector bridge.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid

from . import ws

PLUGIN_DIRS = [
    # where the real Stream Deck app installs plugins
    "~/Library/Application Support/com.elgato.StreamDeck/Plugins",
    "~/AppData/Roaming/Elgato/StreamDeck/Plugins",
    "~/.local/share/com.elgato.StreamDeck/Plugins",
    # project-relative folders, so a repo of plugins can be dropped in
    "./plugins",
    "~/.webdeck/plugins",
]


class PluginError(RuntimeError):
    pass


# Plugin authors ship manifests in whatever their editor used. UTF-8 with or
# without a BOM is the norm, but Windows-authored plugins are often cp1251 or
# cp1252 — decoding strictly as UTF-8 makes one such plugin abort discovery.
MANIFEST_ENCODINGS = ("utf-8-sig", "utf-8",
                      "utf-16", "utf-32",
                      "utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be",
                      "cp1251", "cp1252", "latin-1")

# Marketplace-installed plugins ship a *binary* manifest.json that starts with
# this magic (seen on com.elgato.obsstudio and com.ptzoptics.control). Layout so
# far: "ELGATO" | uint16 version | uint64 payload length | uint64 second length
# | payload. The payload may be JSON, or compressed JSON.
CONTAINER_MAGIC = b"ELGATO"
CONTAINER_HEADER = 24
CONTAINER_CODECS = ("zlib", "gzip", "bz2", "lzma")


def decode_container(raw):
    """Pull a manifest out of an "ELGATO" binary container, if possible.

    Returns (data, label) or None when the payload is not readable (encrypted
    containers exist and are not solvable from here).
    """
    if not raw.startswith(CONTAINER_MAGIC) or len(raw) < CONTAINER_HEADER:
        return None

    import struct
    import zlib
    import gzip
    import bz2
    import lzma

    sizes = []
    try:
        sizes.append(struct.unpack("<Q", raw[8:16])[0])
        sizes.append(struct.unpack("<Q", raw[16:24])[0])
    except struct.error:
        pass

    offsets = {CONTAINER_HEADER, 8, 12, 16, 20, 28, 32, 40, 48, 64}
    for size in sizes:                       # where a length lands exactly
        if 0 < size < len(raw):
            offsets.add(len(raw) - size)
    for pos in range(0, min(len(raw), 4096)):  # first plausible '{'
        if raw[pos:pos + 1] == b"{":
            offsets.add(pos)
            break

    decompressors = {
        "zlib": zlib.decompress,
        "gzip": lambda b: gzip.decompress(b),
        "bz2": bz2.decompress,
        "lzma": lzma.decompress,
    }

    for off in sorted(o for o in offsets if 0 <= o < len(raw)):
        blob = raw[off:]
        candidates = [("elgato-json", blob)]
        for name, fn in decompressors.items():
            try:
                candidates.append((f"elgato-{name}", fn(blob)))
            except Exception:                # noqa: BLE001 - wrong codec, fine
                pass
        for label, candidate in candidates:
            for enc in MANIFEST_ENCODINGS:
                try:
                    data = json.loads(candidate.decode(enc))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if isinstance(data, dict) and ("Actions" in data or "Name" in data):
                    return data, label
    return None


SIDECAR_NAMES = ("manifest.webdeck.json", "webdeck-manifest.json")


def read_manifest(path):
    """Parse a manifest.json whatever encoding it was saved in.

    Returns (data, encoding). Raises PluginError if it cannot be parsed at all.
    """
    if os.path.isdir(path):
        raise PluginError(f"{path}: is a directory, not a manifest file")
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError as exc:
        raise PluginError(f"{path}: {exc}")
    if not raw.strip():
        raise PluginError(f"{path}: manifest is empty (0 bytes)")

    if raw.startswith(CONTAINER_MAGIC):
        decoded = decode_container(raw)
        if decoded:
            return decoded
        raise PluginError(
            f"{path}: Elgato binary manifest container (magic 'ELGATO', "
            f"{len(raw)} bytes). Its payload is not readable — Marketplace "
            f"plugins ship these, possibly encrypted. Put a JSON manifest next "
            f"to it as manifest.webdeck.json (or run: webdeck manifest <dir> "
            f"--write) and it will be used instead.")

    last_error = None
    for enc in MANIFEST_ENCODINGS:
        try:
            return json.loads(raw.decode(enc)), enc
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            last_error = exc
    raise PluginError(f"{path}: not valid JSON in any known encoding "
                      f"({last_error}); first bytes: {raw[:24].hex(' ')}")


class Action:
    """One action declared by a plugin manifest."""

    def __init__(self, manifest, data):
        self.manifest = manifest
        self.uuid = data.get("UUID", "")
        self.name = data.get("Name") or self.uuid
        self.icon = data.get("Icon")
        self.tooltip = data.get("Tooltip", "")
        self.states = data.get("States") or [{}]
        self.pi_path = data.get("PropertyInspectorPath") or manifest.pi_path
        self.controllers = data.get("Controllers", ["Keypad"])
        self.visible = data.get("VisibleInActionsList", True)
        self.user_title = data.get("UserTitleEnabled", True)

    @property
    def state_count(self) -> int:
        return max(1, len(self.states))

    def to_json(self):
        return {
            "kind": "plugin",
            "plugin": self.manifest.id,
            "uuid": self.uuid,
            "name": self.name,
            "icon": self.manifest.asset_url(self.icon),
            "tooltip": self.tooltip,
            "states": self.state_count,
            "pi": bool(self.pi_path),
            "plugin_name": self.manifest.name,
        }


class Plugin:
    """A parsed .sdPlugin bundle."""

    def __init__(self, path):
        self.path = os.path.abspath(path)
        self.id = os.path.basename(self.path)
        mpath = os.path.join(self.path, "manifest.json")
        self.sidecar = None
        for name in SIDECAR_NAMES:
            candidate = os.path.join(self.path, name)
            if os.path.exists(candidate):
                mpath, self.sidecar = candidate, name
                break
        if not os.path.exists(mpath):
            raise PluginError(f"no manifest.json in {self.path}")
        if self.sidecar:
            self.raw, self.encoding = read_manifest(mpath)
            self.encoding = f"sidecar ({self.sidecar})"
        else:
            self.raw, self.encoding = read_manifest(mpath)
        if not isinstance(self.raw, dict):
            raise PluginError(f"{mpath}: manifest is not a JSON object")
        self.manifest_path = mpath
        self.name = self.raw.get("Name") or self.id
        self.version = self.raw.get("Version", "0")
        self.author = self.raw.get("Author", "")
        self.sdk = self.raw.get("SDKVersion", 1)
        self.description = self.raw.get("Description", "")
        self.icon = self.raw.get("Icon")
        self.pi_path = self.raw.get("PropertyInspectorPath")
        self.code_paths = {
            "mac": self.raw.get("CodePathMac") or self.raw.get("CodePath"),
            "win": self.raw.get("CodePathWin") or self.raw.get("CodePath"),
            "linux": self.raw.get("CodePathLinux") or self.raw.get("CodePath"),
        }
        self.actions = {}
        for entry in self.raw.get("Actions") or []:
            act = Action(self, entry)
            if act.uuid:
                self.actions[act.uuid] = act

    # -- helpers ---------------------------------------------------------
    def code_path(self):
        plat = "mac" if sys.platform == "darwin" else \
               "win" if os.name == "nt" else "linux"
        rel = self.code_paths.get(plat) or self.code_paths.get("mac")
        if not rel:
            raise PluginError(f"{self.id}: manifest has no CodePath")
        return os.path.join(self.path, rel)

    def command(self):
        script = self.code_path()
        if not os.path.exists(script):
            raise PluginError(f"{self.id}: code path not found: {script}")
        if os.access(script, os.X_OK) and not script.endswith((".js", ".mjs", ".cjs")):
            return [script]
        if script.endswith((".js", ".mjs", ".cjs")):
            node = shutil.which("node")
            if not node:
                raise PluginError(
                    f"{self.id} needs Node.js, which is not on PATH")
            return [node, script]
        return [sys.executable, script]

    def asset_url(self, rel):
        if not rel:
            return None
        return f"/plugin-asset/{self.id}/{rel.lstrip('/')}"

    def action(self, action_uuid):
        return self.actions.get(action_uuid)

    def to_json(self):
        return {
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "author": self.author,
            "sdk": self.sdk,
            "description": self.description,
            "path": self.path,
            "actions": [a.to_json() for a in self.actions.values() if a.visible],
            "all_action_count": len(self.actions),
        }


# Bundles that could not be loaded, with the reason. Filled by discover() so
# the CLI can report them instead of dying on one bad plugin.
PROBLEMS: list = []


def manifest_from_archive(path):
    """A .streamDeckPlugin installer is a zip with the plain JSON manifest."""
    import zipfile
    found = []
    try:
        with zipfile.ZipFile(path) as zf:
            for info in zf.infolist():
                if info.is_dir() or not info.filename.lower().endswith("manifest.json"):
                    continue
                if info.file_size > 4 * 1024 * 1024:
                    continue
                try:
                    data = json.loads(zf.read(info.filename).decode("utf-8", "replace"))
                except (json.JSONDecodeError, OSError, zipfile.BadZipFile):
                    continue
                if isinstance(data, dict) and (data.get("Actions") or data.get("Name")):
                    found.append((info.filename, data))
    except (zipfile.BadZipFile, OSError):
        return None, f"{path}: not a zip archive"
    if not found:
        return None, f"{path}: no JSON manifest inside the archive"
    found.sort(key=lambda item: -len(item[1].get("Actions") or []))
    return found[0], f"from archive member {found[0][0]}"


def extract_manifest(plugin_dir, write=False, into=None):
    """Try to recover a usable manifest for one bundle; optionally save a sidecar.

    ``plugin_dir`` may also be a .streamDeckPlugin/.zip installer, in which case
    the plain JSON manifest is read out of the archive (``into`` decides where a
    sidecar is written).
    """
    if os.path.isfile(plugin_dir):
        entry, message = manifest_from_archive(plugin_dir)
        if entry is None:
            return None, message
        name, data = entry
        if write:
            target = into or os.path.dirname(os.path.abspath(plugin_dir))
            os.makedirs(target, exist_ok=True)
            out = os.path.join(target, SIDECAR_NAMES[0])
            with open(out, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2)
            message += f" → wrote {out}"
        return data, message

    mpath = os.path.join(plugin_dir, "manifest.json")
    if not os.path.exists(mpath):
        return None, f"no manifest.json in {plugin_dir}"
    with open(mpath, "rb") as fh:
        raw = fh.read()
    if not raw.startswith(CONTAINER_MAGIC):
        try:
            return read_manifest(mpath)[0], "plain JSON — nothing to extract"
        except PluginError as exc:
            return None, str(exc)
    decoded = decode_container(raw)
    if not decoded:
        return None, ("Elgato container, payload unreadable (likely encrypted). "
                      "Supply manifest.webdeck.json by hand.")
    data, label = decoded
    if write:
        out = os.path.join(plugin_dir, SIDECAR_NAMES[0])
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        return data, f"extracted via {label} → wrote {out}"
    return data, f"extracted via {label}"


def discover(extra_dirs=()):
    """Find every *.sdPlugin bundle in the known locations.

    A bundle that cannot be parsed never stops the others: it is recorded in
    PROBLEMS and skipped.
    """
    del PROBLEMS[:]
    found, seen = [], set()
    for pattern in list(extra_dirs) + PLUGIN_DIRS:
        root = os.path.expanduser(pattern)
        if not os.path.isdir(root):
            continue
        for name in sorted(os.listdir(root)):
            if not name.endswith(".sdPlugin"):
                continue
            full = os.path.join(root, name)
            if not os.path.isdir(full):
                continue
            real = os.path.realpath(full)
            if real in seen:
                continue
            seen.add(real)
            try:
                found.append(Plugin(full))
            except Exception as exc:              # noqa: BLE001 - never fatal
                PROBLEMS.append({"name": name, "path": full, "error": str(exc)})
                print(f"[plugins] skipping {name}: {exc}", file=sys.stderr)
    return found


class PluginProcess:
    """One running plugin: child process + its WebSocket connection."""

    def __init__(self, plugin: Plugin, host_port: int, info_devices=None):
        self.plugin = plugin
        self.host_port = host_port
        self.plugin_uuid = uuid.uuid4().hex
        self.proc: subprocess.Popen | None = None
        self.conn: ws.Connection | None = None
        self.connected = threading.Event()
        self.global_settings = {}
        self.settings: dict[str, dict] = {}      # action context -> settings
        self.log: list[str] = []
        self.on_event = None                     # callable(dict) from plugin
        self._info_devices = info_devices or []

    # -- startup ---------------------------------------------------------
    def start(self, timeout=15.0):
        info = {
            "application": {"font": "system", "language": "en",
                            "platform": "mac" if sys.platform == "darwin" else "windows",
                            "platformVersion": "",
                            "version": "6.0.0"},
            "plugin": {"uuid": self.plugin.id, "version": self.plugin.version},
            "devicePixelRatio": 2,
            "colors": {},
            "devices": self._info_devices,
        }
        cmd = self.plugin.command() + [
            "-port", str(self.host_port),
            "-pluginUUID", self.plugin_uuid,
            "-registerEvent", "registerPlugin",
            "-info", json.dumps(info),
        ]
        self.proc = subprocess.Popen(
            cmd, cwd=self.plugin.path,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, bufsize=1,
        )
        threading.Thread(target=self._drain, daemon=True).start()
        if not self.connected.wait(timeout):
            self.stop()
            raise PluginError(
                f"{self.plugin.id} did not register within {timeout:.0f}s "
                + ("(it exited: see log)" if self.proc.poll() is not None else ""))
        return self

    def _drain(self):
        assert self.proc and self.proc.stdout
        for line in self.proc.stdout:
            line = line.rstrip()
            if not line:
                continue
            self.log.append(line)
            del self.log[:-200]
            if os.environ.get("WEBDECK_VERBOSE"):
                print(f"[{self.plugin.id}] {line}", file=sys.stderr)

    def attach(self, conn):
        """Called by the WS server when the plugin's socket shows up."""
        self.conn = conn
        conn.meta["plugin_uuid"] = None
        conn.meta["kind"] = "plugin?"

    # -- protocol --------------------------------------------------------
    def on_message(self, conn, text):
        try:
            msg = json.loads(text)
        except json.JSONDecodeError:
            return
        event = msg.get("event")
        if event == "registerPlugin":
            if msg.get("uuid") == self.plugin_uuid:
                self.conn = conn
                conn.meta["kind"] = "plugin"
                conn.meta["plugin_uuid"] = self.plugin_uuid
                self.connected.set()
            return
        if self.on_event:
            try:
                self.on_event(msg)
            except Exception as exc:
                print(f"[{self.plugin.id}] handler error: {exc}", file=sys.stderr)

    def send(self, action_context, event, payload=None):
        if not self.conn:
            return
        msg = {"event": event, "action": action_context,
               "context": action_context, "device": "webdeck"}
        if payload:
            msg.update(payload)
        try:
            self.conn.send_json(msg)
        except OSError:
            pass

    def send_raw(self, obj):
        if self.conn:
            try:
                self.conn.send_json(obj)
            except OSError:
                pass

    # -- teardown --------------------------------------------------------
    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def stop(self):
        if self.conn:
            self.conn.close()
            self.conn = None
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        if self.proc and self.proc.stdout:
            try:
                self.proc.stdout.close()
            except Exception:
                pass
        self.proc = None


class PluginManager:
    """Keeps one running process per plugin and routes incoming sockets."""

    def __init__(self, host_port_getter, extra_dirs=()):
        self.host_port_getter = host_port_getter
        self.plugins = discover(extra_dirs)
        self.by_id = {p.id: p for p in self.plugins}
        self.sessions: dict[str, PluginProcess] = {}
        self.pending: dict[str, PluginProcess] = {}     # plugin_uuid -> process
        self.lock = threading.Lock()

    def session(self, plugin_id) -> PluginProcess:
        plugin = self.by_id.get(plugin_id)
        if not plugin:
            raise PluginError(f"unknown plugin {plugin_id}")
        with self.lock:
            cur = self.sessions.get(plugin_id)
            if cur and cur.alive() and cur.connected.is_set():
                return cur
            proc = PluginProcess(plugin, self.host_port_getter())
            self.pending[proc.plugin_uuid] = proc
            proc.start()
            self.sessions[plugin_id] = proc
            return proc

    def route_new_connection(self, conn):
        """A new WS client arrived; wait for it to identify itself."""
        conn.meta["kind"] = "unknown"
        conn.serve(self._on_message, self._on_close)

    def _on_message(self, conn, text):
        try:
            msg = json.loads(text)
        except json.JSONDecodeError:
            return
        if msg.get("event") == "registerPlugin":
            puuid = msg.get("uuid")
            proc = self.pending.pop(puuid, None)
            if proc:
                proc.on_message(conn, text)
                return
        # messages from an already-registered plugin
        puuid = conn.meta.get("plugin_uuid")
        if puuid:
            for proc in self.sessions.values():
                if proc.plugin_uuid == puuid:
                    proc.on_message(conn, text)
                    return

    def _on_close(self, conn):
        puuid = conn.meta.get("plugin_uuid")
        if not puuid:
            return
        for proc in self.sessions.values():
            if proc.plugin_uuid == puuid:
                proc.conn = None

    def action(self, action_uuid) -> Action | None:
        for plugin in self.plugins:
            act = plugin.action(action_uuid)
            if act:
                return act
        return None

    def plugin_of_action(self, action_uuid) -> Plugin | None:
        act = self.action(action_uuid)
        return act.manifest if act else None

    def stop_all(self):
        for proc in list(self.sessions.values()):
            proc.stop()
        self.sessions.clear()
