"""Built-in actions: the things you can drop on a key without any plugin.

Everything here is stdlib + the OS's own tools (sh, osascript, open/xdg-open),
so a fresh checkout is immediately useful even with zero plugins installed.
macOS is the primary target; Linux/Windows fallbacks are best-effort.
"""

from __future__ import annotations

import os
import platform
import shlex
import subprocess
import sys
import threading
import time
import webbrowser

from . import obs

IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")
IS_WIN = os.name == "nt"

_obs_lock = threading.Lock()
_obs_clients: dict[str, obs.OBSClient] = {}


def _sh(cmd: list[str] | str, timeout=10):
    """Run a command; returns (ok, output)."""
    try:
        if isinstance(cmd, str):
            res = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                                 timeout=timeout)
        else:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        out = (res.stdout or res.stderr or "").strip()
        return res.returncode == 0, out
    except FileNotFoundError:
        return False, "command not found"
    except subprocess.TimeoutExpired:
        return False, "timed out"


def _osa(script: str):
    return _sh(["osascript", "-e", script])


# ---------------------------------------------------------------------------
# action definitions
# ---------------------------------------------------------------------------

class Field:
    """One row in the configure form.

    `options_source` makes a select list dynamic: the UI fetches the choices
    from the server (e.g. "obs.scenes" asks the running OBS instance for its
    scene list) instead of shipping a static list.
    """

    def __init__(self, name, label, type="text", default="", options=None,
                 placeholder="", secret=False, hint="", options_source=None,
                 refreshable=False):
        self.name = name
        self.label = label
        self.type = type
        self.default = default
        self.options = options or []
        self.placeholder = placeholder
        self.secret = secret
        self.hint = hint
        self.options_source = options_source
        self.refreshable = refreshable

    def to_json(self):
        return {"name": self.name, "label": self.label, "type": self.type,
                "default": self.default, "options": self.options,
                "placeholder": self.placeholder, "secret": self.secret,
                "hint": self.hint, "options_source": self.options_source,
                "refreshable": self.refreshable}


class Builtin:
    def __init__(self, id, name, icon, fields, run, description="",
                 keypad_only=True, release=None):
        self.id = id
        self.name = name
        self.icon = icon
        self.fields = fields
        self._run = run
        self.description = description
        self.keypad_only = keypad_only
        # optional keyUp handler, for actions that hold something down
        self._release = release

    @property
    def holds(self):
        return self._release is not None

    def defaults(self):
        return {f.name: f.default for f in self.fields}

    def _config(self, settings):
        cfg = self.defaults()
        cfg.update({k: v for k, v in (settings or {}).items() if v is not None})
        return cfg

    def run(self, settings, runtime, key_index):
        return self._run(self._config(settings), runtime, key_index) or {}

    def release(self, settings, runtime, key_index):
        """Called on keyUp; returns {} when the action isn't a hold action."""
        if not self._release:
            return {}
        return self._release(self._config(settings), runtime, key_index) or {}

    def to_json(self):
        return {"kind": "builtin", "uuid": self.id, "id": self.id, "name": self.name,
                "icon": self.icon, "description": self.description,
                "fields": [f.to_json() for f in self.fields]}


REGISTRY: dict[str, Builtin] = {}


def register(builtin: Builtin):
    REGISTRY[builtin.id] = builtin
    return builtin


# -- label -------------------------------------------------------------------
def _run_label(cfg, runtime, key):
    return {"title": cfg.get("title", ""), "flash": None}


register(Builtin(
    "label", "Label", "mdi-tag-outline",
    [Field("title", "Text", placeholder="Shown on the key")],
    _run_label, description="Static text on the key."))


# -- base button -------------------------------------------------------------
def _run_button(cfg, runtime, key):
    """The plain Stream Deck button: droppable, pressable, does nothing."""
    return {"title": cfg.get("title", "")}


register(Builtin(
    "button", "Button (no action)", "mdi-checkbox-blank-outline",
    [Field("title", "Title", placeholder="Optional text")],
    _run_button,
    description="A bare key you can drop, title and press. Runs nothing."))


# -- back (leaves a folder) --------------------------------------------------
def _run_back(cfg, runtime, key):
    return {}          # navigation is handled by the runtime/UI


register(Builtin(
    "back", "Back", "mdi-arrow-u-left-top",
    [],
    _run_back,
    description="Leaves the current folder and returns to the deck."))


# -- shell -------------------------------------------------------------------
def _run_shell(cfg, runtime, key):
    cmd = (cfg.get("command") or "").strip()
    if not cmd:
        return {"flash": "alert", "log": "no command set"}
    if cfg.get("background"):
        try:
            subprocess.Popen(cmd, shell=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
            return {"flash": "ok", "log": f"started: {cmd}"}
        except OSError as exc:
            return {"flash": "alert", "log": str(exc)}
    ok, out = _sh(cmd)
    return {"flash": "ok" if ok else "alert", "log": out[:200] or cmd}


register(Builtin(
    "shell", "Run command", "mdi-console",
    [Field("command", "Shell command", placeholder="e.g. echo hi"),
     Field("background", "Run in background", type="bool", default=False)],
    _run_shell,
    description="Runs a shell command on this machine."))


# -- open app ----------------------------------------------------------------
def _run_app(cfg, runtime, key):
    app = (cfg.get("app") or "").strip()
    if not app:
        return {"flash": "alert", "log": "no app set"}
    if IS_MAC:
        ok, out = _sh(["open", "-a", app])
    elif IS_WIN:
        ok, out = _sh(["cmd", "/c", "start", "", app])
    else:
        ok, out = _sh(["gtk-launch", app])
    return {"flash": "ok" if ok else "alert", "log": out or f"open {app}"}


register(Builtin(
    "app", "Open app", "mdi-rocket-launch-outline",
    [Field("app", "Application", placeholder="Safari / Obsidian …",
           hint="macOS: the app name as in /Applications")],
    _run_app))


# -- open url ----------------------------------------------------------------
def _run_url(cfg, runtime, key):
    url = (cfg.get("url") or "").strip()
    if not url:
        return {"flash": "alert", "log": "no url set"}
    if IS_MAC:
        ok, out = _sh(["open", url])
    else:
        ok = webbrowser.open(url)
        out = url
    return {"flash": "ok" if ok else "alert", "log": out}


register(Builtin(
    "url", "Open URL", "mdi-link-variant",
    [Field("url", "URL", placeholder="https://…")],
    _run_url))


# -- media keys --------------------------------------------------------------
MEDIA_KEYS = {"playpause": 16, "next": 17, "previous": 18, "fastforward": 19,
              "rewind": 20}


def _run_media(cfg, runtime, key):
    what = cfg.get("action", "playpause")
    if IS_MAC:
        code = MEDIA_KEYS.get(what, 16)
        ok, out = _osa(f'tell application "System Events" to key code {code}')
        return {"flash": "ok" if ok else "alert", "log": out or what,
                "hint_missing": not ok}
    if IS_LINUX:
        mapped = {"playpause": "play-pause", "next": "next", "previous": "previous",
                  "fastforward": "next", "rewind": "previous"}
        ok, out = _sh(["playerctl", mapped.get(what, "play-pause")])
        return {"flash": "ok" if ok else "alert", "log": out or what}
    return {"flash": "alert", "log": "media keys unsupported here"}


register(Builtin(
    "media", "Media control", "mdi-play-pause",
    [Field("action", "Command", type="select", default="playpause",
           options=["playpause", "next", "previous", "fastforward", "rewind"])],
    _run_media))


# -- volume ------------------------------------------------------------------
def _run_volume(cfg, runtime, key):
    what = cfg.get("action", "up")
    step = int(cfg.get("step") or 10)
    if IS_MAC:
        if what == "mute":
            ok, out = _osa("set volume output muted true")
        elif what == "unmute":
            ok, out = _osa("set volume output muted false")
        elif what == "toggle-mute":
            ok, out = _osa('set cur to output muted of (get volume settings)\n'
                           'set volume output muted (not cur)')
        else:
            delta = step if what == "up" else -step
            ok, out = _osa(f"set volume output volume "
                           f"((output volume of (get volume settings)) + ({delta}))")
        return {"flash": "ok" if ok else "alert", "log": out or what}
    if IS_LINUX:
        delta = f"{step}%+" if what == "up" else f"{step}%-"
        if what in ("mute", "unmute", "toggle-mute"):
            ok, out = _sh(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "toggle"])
        else:
            ok, out = _sh(["pactl", "set-sink-volume", "@DEFAULT_SINK@", delta])
        return {"flash": "ok" if ok else "alert", "log": out or what}
    return {"flash": "alert", "log": "volume unsupported here"}


register(Builtin(
    "volume", "Volume", "mdi-volume-high",
    [Field("action", "Command", type="select", default="up",
           options=["up", "down", "mute", "unmute", "toggle-mute"]),
     Field("step", "Step (%)", type="number", default=10)],
    _run_volume))


# -- keystroke ---------------------------------------------------------------
MODIFIERS = {"cmd": "command down", "shift": "shift down", "alt": "option down",
             "ctrl": "control down"}


def _run_keystroke(cfg, runtime, key):
    keys = cfg.get("keys") or ""
    if not keys:
        return {"flash": "alert", "log": "no keys set"}
    mods = [MODIFIERS[m] for m in (cfg.get("modifiers") or [])
            if m in MODIFIERS]
    if IS_MAC:
        using = " using {" + ", ".join(mods) + "}" if mods else ""
        esc = keys.replace("\\", "\\\\").replace('"', '\\"')
        ok, out = _osa(f'tell application "System Events" to keystroke "{esc}"{using}')
        return {"flash": "ok" if ok else "alert", "log": out or keys,
                "hint_missing": not ok}
    return {"flash": "alert", "log": "keystroke needs macOS (osascript)"}


register(Builtin(
    "keystroke", "Keystroke", "mdi-keyboard-outline",
    [Field("keys", "Keys", placeholder="t"),
     Field("modifiers", "Modifiers", type="multi", default=[],
           options=["cmd", "shift", "alt", "ctrl"])],
    _run_keystroke,
    description="Sends a keystroke to the frontmost app (needs Accessibility "
                "permission for the terminal)."))


# -- OBS ---------------------------------------------------------------------
# One action per operation (so each key is a single purpose), all sharing the
# connection details from the Settings page instead of per-key credentials.

def obs_config(runtime):
    """Connection details from the global settings, with sane defaults."""
    settings = {}
    if runtime is not None and hasattr(runtime, "obs_settings"):
        settings = runtime.obs_settings() or {}
    return {
        "host": (settings.get("host") or "127.0.0.1").strip(),
        "port": int(settings.get("port") or 4455),
        "password": settings.get("password") or "",
    }


def _obs_call(runtime, request, data=None):
    cfg = obs_config(runtime)
    client = obs.client_for(cfg["host"], cfg["port"], cfg["password"])
    client.connect()
    return client.request(request, data)


def _obs_status(runtime):
    cfg = obs_config(runtime)
    client = obs.client_for(cfg["host"], cfg["port"], cfg["password"])
    client.connect()
    return client.status()


def _obs_error(exc):
    return {"flash": "alert", "log": f"OBS: {exc}"}


def _obs_live(runtime, **changes):
    """Tell the runtime what we just did, so keys light up without waiting."""
    apply = getattr(runtime, "obs_apply", None)
    if apply:
        try:
            apply(dict(changes, connected=True))
        except Exception:                        # noqa: BLE001
            pass


def _timer_seconds(cfg):
    try:
        minutes = int(cfg.get("minutes") or 0)
    except (TypeError, ValueError):
        minutes = 0
    try:
        seconds = int(cfg.get("seconds") or 0)
    except (TypeError, ValueError):
        seconds = 0
    return max(1, minutes * 60 + seconds)


def _start_timer(runtime, key, cfg):
    start = getattr(runtime, "start_timer", None)
    if start is None:
        return
    try:
        start(key, _timer_seconds(cfg))
    except Exception:                            # noqa: BLE001
        pass


def _mmss(total_seconds):
    total_seconds = max(0, int(total_seconds))
    return f"{total_seconds // 60}:{total_seconds % 60:02d}"


def _run_record_toggle(cfg, runtime, key):
    try:
        st = _obs_status(runtime)
        _obs_call(runtime, "StopRecord" if st.get("recording") else "StartRecord")
        st = _obs_status(runtime)
        return {"title": "REC" if st.get("recording") else "rec",
                "flash": "ok", "log": "OBS recording " + ("on" if st.get("recording") else "off")}
    except Exception as exc:                     # noqa: BLE001
        return _obs_error(exc)


def _run_record_start(cfg, runtime, key):
    try:
        _obs_call(runtime, "StartRecord")
        return {"title": "REC", "flash": "ok", "log": "OBS recording started"}
    except Exception as exc:                     # noqa: BLE001
        return _obs_error(exc)


def _run_record_stop(cfg, runtime, key):
    try:
        _obs_call(runtime, "StopRecord")
        return {"title": "rec", "flash": "ok", "log": "OBS recording stopped"}
    except Exception as exc:                     # noqa: BLE001
        return _obs_error(exc)


def _run_stream_toggle(cfg, runtime, key):
    try:
        st = _obs_status(runtime)
        _obs_call(runtime, "StopStream" if st.get("streaming") else "StartStream")
        st = _obs_status(runtime)
        return {"title": "LIVE" if st.get("streaming") else "live",
                "flash": "ok", "log": "OBS streaming " + ("on" if st.get("streaming") else "off")}
    except Exception as exc:                     # noqa: BLE001
        return _obs_error(exc)


def _run_stream_start(cfg, runtime, key):
    try:
        _obs_call(runtime, "StartStream")
        return {"title": "LIVE", "flash": "ok", "log": "OBS stream started"}
    except Exception as exc:                     # noqa: BLE001
        return _obs_error(exc)


def _run_stream_stop(cfg, runtime, key):
    try:
        _obs_call(runtime, "StopStream")
        return {"title": "live", "flash": "ok", "log": "OBS stream stopped"}
    except Exception as exc:                     # noqa: BLE001
        return _obs_error(exc)


def _run_replay(cfg, runtime, key):
    try:
        _obs_call(runtime, "SaveReplayBuffer")
        return {"flash": "ok", "log": "OBS replay buffer saved"}
    except Exception as exc:                     # noqa: BLE001
        return _obs_error(exc)


def _run_virtualcam(cfg, runtime, key):
    try:
        _obs_call(runtime, "ToggleVirtualCam")
        return {"flash": "ok", "log": "OBS virtual camera toggled"}
    except Exception as exc:                     # noqa: BLE001
        return _obs_error(exc)


def _run_scene(cfg, runtime, key):
    scene = (cfg.get("scene") or "").strip()
    if not scene:
        return {"flash": "alert", "log": "no scene selected — open Settings or "
                                         "configure this key"}
    try:
        _obs_call(runtime, "SetCurrentProgramScene", {"sceneName": scene})
        _obs_live(runtime, scene=scene)
        return {"title": scene[:12], "flash": "ok", "log": f"OBS scene → {scene}"}
    except Exception as exc:                     # noqa: BLE001
        return _obs_error(exc)


def _run_mute(cfg, runtime, key):
    source = (cfg.get("source") or "").strip()
    if not source:
        return {"flash": "alert", "log": "no source selected"}
    try:
        _obs_call(runtime, "ToggleInputMute", {"inputName": source})
        muted = None
        try:                                     # instant feedback, then events confirm
            info = _obs_call(runtime, "GetInputMute", {"inputName": source}) or {}
            muted = bool(info.get("inputMuted"))
            _obs_live(runtime, muted={source: muted})
        except Exception:                        # noqa: BLE001
            pass
        state = "" if muted is None else (" — muted" if muted else " — live")
        return {"flash": "ok", "log": f"OBS {source} toggled{state}"}
    except Exception as exc:                     # noqa: BLE001
        return _obs_error(exc)


def _scene_for(runtime, cfg):
    scene = (cfg.get("scene") or "").strip()
    if scene:
        return scene
    try:
        return (_obs_status(runtime) or {}).get("scene") or ""
    except Exception:                            # noqa: BLE001
        return ""


def _scene_item_id(runtime, scene, source):
    """The scene item id for a source, or a clear error.

    obs-websocket v5 has no ToggleSceneItem — only SetSceneItemEnabled — so
    everything here reads the id and the current state, then sets a value.
    """
    if not scene:
        raise RuntimeError("no scene: set one on the key, or open a scene in OBS")
    try:
        found = _obs_call(runtime, "GetSceneItemId",
                          {"sceneName": scene, "sourceName": source}) or {}
    except Exception as exc:                     # noqa: BLE001
        raise RuntimeError(
            f"OBS has no source {source!r} in scene {scene!r} ({exc})") from exc
    item_id = found.get("sceneItemId")
    if item_id is None:
        raise RuntimeError(f"OBS has no source {source!r} in scene {scene!r}")
    return item_id


def _visibility(runtime, scene, item_id):
    info = _obs_call(runtime, "GetSceneItemEnabled",
                     {"sceneName": scene, "sceneItemId": item_id}) or {}
    return bool(info.get("sceneItemEnabled"))


def _set_visibility(runtime, scene, source, item_id, shown):
    _obs_call(runtime, "SetSceneItemEnabled",
              {"sceneName": scene, "sceneItemId": item_id,
               "sceneItemEnabled": bool(shown)})
    _obs_live(runtime, visible={scene: {source: bool(shown)}})
    return bool(shown)


def _toggle_visibility(runtime, scene, source):
    item_id = _scene_item_id(runtime, scene, source)
    return _set_visibility(runtime, scene, source, item_id,
                           not _visibility(runtime, scene, item_id))


def _run_visibility(cfg, runtime, key):
    source = (cfg.get("source") or "").strip()
    if not source:
        return {"flash": "alert", "log": "no source selected"}
    try:
        scene = _scene_for(runtime, cfg)
        shown = _toggle_visibility(runtime, scene, source)
        state = "" if shown is None else (" — shown" if shown else " — hidden")
        return {"flash": "ok", "log": f"OBS toggled {source} in {scene}{state}"}
    except Exception as exc:                     # noqa: BLE001
        return _obs_error(exc)


def _start_countdown(runtime, key, cfg, seconds, on_end=None, meta=None):
    start = getattr(runtime, "start_timer", None)
    if start is None:
        return
    try:
        start(key, seconds, on_end=on_end, meta=meta)
    except TypeError:                            # older runtime: no callbacks
        start(key, seconds)


def _run_visibility_timer(cfg, runtime, key):
    """Flip a source and start the countdown; hide/show it again when it ends."""
    source = (cfg.get("source") or "").strip()
    if not source:
        return {"flash": "alert", "log": "no source selected"}
    try:
        scene = _scene_for(runtime, cfg)
        item_id = _scene_item_id(runtime, scene, source)
        before = _visibility(runtime, scene, item_id)
        shown = _set_visibility(runtime, scene, source, item_id, not before)

        then = (cfg.get("then") or "revert").strip()
        on_end = None
        if then == "revert":
            def restore(before=before, item_id=item_id, scene=scene, source=source):
                _set_visibility(runtime, scene, source, item_id, before)
            on_end = restore

        seconds = _timer_seconds(cfg)
        _start_countdown(runtime, key, cfg, seconds, on_end=on_end,
                         meta={"previous_visible": before})
        tail = f" · back to {'shown' if before else 'hidden'}" if on_end else ""
        return {"title": source[:12], "flash": "ok",
                "log": f"OBS {source} {'shown' if shown else 'hidden'} in {scene}"
                       f" · {_mmss(seconds)}{tail}"}
    except Exception as exc:                     # noqa: BLE001
        return _obs_error(exc)


def _filter_enabled(runtime, source, name):
    """What the camera... er, OBS thinks the filter's state is right now."""
    getter = getattr(runtime, "obs_state", None)
    if getter:
        try:
            known = (getter()["filters"].get(source) or {}).get(name)
            if known is not None:
                return bool(known)
        except Exception:                        # noqa: BLE001
            pass
    listing = _obs_call(runtime, "GetSourceFilterList",
                        {"sourceName": source}) or {}
    for entry in listing.get("filters") or []:
        if entry.get("filterName") == name:
            return bool(entry.get("filterEnabled"))
    return False


def _set_filter(runtime, source, name, enabled):
    _obs_call(runtime, "SetSourceFilterEnabled",
              {"sourceName": source, "filterName": name,
               "filterEnabled": bool(enabled)})
    _obs_live(runtime, filters={source: {name: bool(enabled)}})
    return bool(enabled)


def _toggle_filter(runtime, source, name):
    return _set_filter(runtime, source, name,
                       not _filter_enabled(runtime, source, name))


def _run_filter_toggle(cfg, runtime, key):
    source = (cfg.get("source") or "").strip()
    name = (cfg.get("filter") or "").strip()
    if not source or not name:
        return {"flash": "alert", "log": "pick a source and a filter"}
    try:
        enabled = _toggle_filter(runtime, source, name)
        return {"title": name[:12], "flash": "ok",
                "log": f"OBS filter {name} {'on' if enabled else 'off'}"}
    except Exception as exc:                     # noqa: BLE001
        return _obs_error(exc)


def _scene_switcher(runtime, scene):
    """A callback that puts a scene live when a countdown ends."""
    def fire():
        _obs_call(runtime, "SetCurrentProgramScene", {"sceneName": scene})
        _obs_live(runtime, scene=scene)
    return fire


def _run_scene_timer(cfg, runtime, key):
    """Switch scene and (re)start the countdown on this key."""
    scene = (cfg.get("scene") or "").strip()
    if not scene:
        return {"flash": "alert", "log": "no scene selected"}
    try:
        # what's live now, so "go back" has somewhere to go on restart too
        previous = None
        timers = getattr(runtime, "timers", {})
        if isinstance(timers, dict):
            previous = (timers.get(key) or {}).get("previous")
        if previous is None:
            state = getattr(runtime, "obs_state", None)
            if state is not None:
                try:
                    previous = (state() or {}).get("scene")
                except Exception:                # noqa: BLE001
                    previous = None

        _obs_call(runtime, "SetCurrentProgramScene", {"sceneName": scene})
        _obs_live(runtime, scene=scene)

        then = (cfg.get("then") or "nothing").strip()
        target = None
        if then == "previous":
            target = previous
        elif then == "another":
            target = (cfg.get("then_scene") or "").strip()
        on_end = (_scene_switcher(runtime, target)
                  if target and target != scene else None)

        seconds = _timer_seconds(cfg)
        start = getattr(runtime, "start_timer", None)
        if start is not None:
            try:
                start(key, seconds, on_end=on_end, meta={"previous": previous})
            except TypeError:                    # older runtime: no callbacks
                start(key, seconds)
        tail = {"nothing": "", "previous": f" · back to {previous or '—'}",
                "another": f" · then {target or '—'}"}.get(then, "")
        return {"title": scene[:12], "flash": "ok",
                "log": f"OBS scene → {scene} · {_mmss(seconds)}{tail}"}
    except Exception as exc:                     # noqa: BLE001
        return _obs_error(exc)


def _run_filter_timer(cfg, runtime, key):
    """Toggle a filter, start the countdown, optionally put it back at zero."""
    source = (cfg.get("source") or "").strip()
    name = (cfg.get("filter") or "").strip()
    if not source or not name:
        return {"flash": "alert", "log": "pick a source and a filter"}
    try:
        before = _filter_enabled(runtime, source, name)
        enabled = _set_filter(runtime, source, name, not before)

        then = (cfg.get("then") or "nothing").strip()
        on_end = None
        if then == "revert":
            def restore(before=before):
                _set_filter(runtime, source, name, before)
            on_end = restore

        seconds = _timer_seconds(cfg)
        _start_countdown(runtime, key, cfg, seconds, on_end=on_end,
                         meta={"previous_enabled": before})
        tail = f" · back {'on' if before else 'off'}" if on_end else ""
        return {"title": name[:12], "flash": "ok",
                "log": f"OBS filter {name} {'on' if enabled else 'off'}"
                       f" · {_mmss(seconds)}{tail}"}
    except Exception as exc:                     # noqa: BLE001
        return _obs_error(exc)


OBS_SCENE_FIELD = Field("scene", "Scene", type="select", options_source="obs.scenes",
                        refreshable=True,
                        hint="List comes from OBS — if it's empty, check Settings")
OBS_SOURCE_FIELD = Field("source", "Source", type="select", options_source="obs.sources",
                         refreshable=True,
                         hint="Inputs and sources from OBS")
OBS_FILTER_FIELD = Field("filter", "Filter", type="select", options_source="obs.filters",
                         refreshable=True,
                         hint="Filters on the source above")
TIMER_MINUTES = Field("minutes", "Countdown minutes", type="number", default=5)
TIMER_SECONDS = Field("seconds", "Countdown seconds", type="number", default=0,
                      hint="press the key again to restart")
SOURCE_THEN = Field("then", "When it ends", type="select", default="revert",
                    options=["revert", "nothing"],
                    hint="revert: put the source back how it was · nothing: leave it")
FILTER_THEN = Field("then", "When it ends", type="select", default="nothing",
                    options=["revert", "nothing"],
                    hint="revert: switch the filter back · nothing: leave it")
SCENE_THEN = Field("then", "When it ends", type="select", default="nothing",
                   options=["nothing", "previous", "another"],
                   hint="nothing · back to the previous scene · another scene")
SCENE_THEN_TARGET = Field("then_scene", "…switch to", type="select",
                          options_source="obs.scenes", refreshable=True,
                          hint="used by 'another'")

OBS_ACTIONS = [
    ("obs.record.toggle", "OBS: Record toggle", "mdi-record-circle-outline", _run_record_toggle, []),
    ("obs.record.start", "OBS: Start recording", "mdi-record", _run_record_start, []),
    ("obs.record.stop", "OBS: Stop recording", "mdi-stop", _run_record_stop, []),
    ("obs.stream.toggle", "OBS: Stream toggle", "mdi-broadcast", _run_stream_toggle, []),
    ("obs.stream.start", "OBS: Start stream", "mdi-play", _run_stream_start, []),
    ("obs.stream.stop", "OBS: Stop stream", "mdi-pause", _run_stream_stop, []),
    ("obs.replay.save", "OBS: Save replay", "mdi-content-save-outline", _run_replay, []),
    ("obs.virtualcam.toggle", "OBS: Virtual camera", "mdi-video-outline", _run_virtualcam, []),
    ("obs.scene.set", "OBS: Scene", "mdi-movie-open-outline", _run_scene, [OBS_SCENE_FIELD]),
    ("obs.scene.timer", "OBS: Scene + timer", "mdi-timer-outline", _run_scene_timer,
     [OBS_SCENE_FIELD, TIMER_MINUTES, TIMER_SECONDS, SCENE_THEN,
      SCENE_THEN_TARGET]),
    ("obs.source.filter.toggle", "OBS: Filter toggle", "mdi-palette-outline", _run_filter_toggle,
     [OBS_SOURCE_FIELD, OBS_FILTER_FIELD]),
    ("obs.source.filter.timer", "OBS: Filter + timer", "mdi-timer-sand", _run_filter_timer,
     [OBS_SOURCE_FIELD, OBS_FILTER_FIELD, TIMER_MINUTES, TIMER_SECONDS,
      FILTER_THEN]),
    ("obs.source.mute.toggle", "OBS: Mute source", "mdi-volume-off", _run_mute, [OBS_SOURCE_FIELD]),
    ("obs.source.visibility.toggle", "OBS: Toggle source", "mdi-eye-outline", _run_visibility,
     [OBS_SCENE_FIELD, OBS_SOURCE_FIELD]),
    ("obs.source.visibility.timer", "OBS: Source + timer", "mdi-clock-outline", _run_visibility_timer,
     [OBS_SCENE_FIELD, OBS_SOURCE_FIELD, TIMER_MINUTES, TIMER_SECONDS,
      SOURCE_THEN]),
]

for _id, _name, _icon, _run, _fields in OBS_ACTIONS:
    register(Builtin(_id, _name, _icon, _fields, _run,
                     description="OBS via obs-websocket v5 · connection from Settings"))


# legacy single action kept so keys created before the split keep working
OBS_COMMANDS = ["record.toggle", "record.start", "record.stop", "stream.toggle",
                "stream.start", "stream.stop", "replay.save", "virtualcam.toggle",
                "scene.set", "source.mute.toggle", "source.visibility.toggle",
                "status"]


def _run_obs_legacy(cfg, runtime, key):
    command = cfg.get("command") or "record.toggle"
    mapping = {
        "record.toggle": _run_record_toggle, "record.start": _run_record_start,
        "record.stop": _run_record_stop, "stream.toggle": _run_stream_toggle,
        "stream.start": _run_stream_start, "stream.stop": _run_stream_stop,
        "replay.save": _run_replay, "virtualcam.toggle": _run_virtualcam,
        "scene.set": _run_scene, "source.mute.toggle": _run_mute,
        "source.visibility.toggle": _run_visibility,
    }
    if command == "status":
        try:
            return {"flash": "ok", "log": f"OBS {_obs_status(runtime)}"}
        except Exception as exc:                 # noqa: BLE001
            return _obs_error(exc)
    fn = mapping.get(command, _run_record_toggle)
    merged = dict(cfg)
    merged.setdefault("scene", cfg.get("scene"))
    merged.setdefault("source", cfg.get("source"))
    return fn(merged, runtime, key)


register(Builtin(
    "obs", "OBS: Any command (old)", "mdi-movie-open-outline",
    [Field("command", "Command", type="select", default="record.toggle",
           options=OBS_COMMANDS),
     Field("scene", "Scene"), Field("source", "Source")],
    _run_obs_legacy,
    description="Kept for keys created before OBS was split into separate actions."))


# -- PTZ cameras (VISCA over IP / PTZOptics HTTP CGI) ------------------------
# Connection lives in Settings (host/port/protocol), so each key is just a verb.

def ptz_camera(runtime, number=1):
    """Camera N from the global settings (1-based; up to MAX_CAMERAS)."""
    from . import ptz
    try:
        want = int(number or 1)
    except (TypeError, ValueError):
        want = 1
    want = max(1, min(ptz.MAX_CAMERAS, want))
    settings = {}
    if runtime is not None:
        if hasattr(runtime, "ptz_camera"):
            settings = runtime.ptz_camera(want) or {}
        elif hasattr(runtime, "ptz_settings"):
            settings = runtime.ptz_settings() or {}
    if not (settings.get("host") or "").strip():
        raise RuntimeError(f"camera {want} isn't set up — add it in Settings ▸ PTZ")
    return ptz.camera_for(settings)


def _cam(cfg):
    return cfg.get("camera") or 1


def _ptz_error(exc):
    return {"flash": "alert", "log": f"PTZ: {exc}"}


def _run_ptz_preset(cfg, runtime, key):
    try:
        number = int(cfg.get("preset") or 0)
        ptz_camera(runtime, _cam(cfg)).preset_recall(number)
        return {"title": f"P{number}", "flash": "ok", "log": f"PTZ preset {number}"}
    except Exception as exc:                     # noqa: BLE001
        return _ptz_error(exc)


def _run_ptz_preset_save(cfg, runtime, key):
    try:
        number = int(cfg.get("preset") or 0)
        ptz_camera(runtime, _cam(cfg)).preset_set(number)
        return {"flash": "ok", "log": f"PTZ preset {number} saved"}
    except Exception as exc:                     # noqa: BLE001
        return _ptz_error(exc)


def _run_ptz_home(cfg, runtime, key):
    try:
        ptz_camera(runtime, _cam(cfg)).home()
        return {"flash": "ok", "log": "PTZ home"}
    except Exception as exc:                     # noqa: BLE001
        return _ptz_error(exc)


# Press-and-hold: the key starts the camera moving on keyDown and stops it on
# keyUp. A key that never gets its keyUp (tab closed, deck reloaded, network
# hiccup) must not leave a camera panning forever, so every hold arms a watchdog.
HOLD_WATCHDOG_SECONDS = 20.0
_held = {}                     # key id -> {"camera": Camera, "timer": Timer}


def _release_held(key):
    entry = _held.pop(key, None)
    if not entry:
        return None
    timer = entry.get("timer")
    if timer is not None:
        timer.cancel()
    return entry.get("camera")


def _watchdog_stop(key, camera):
    """Fire only if this hold is still the current one."""
    entry = _held.get(key)
    if not entry or entry.get("camera") is not camera:
        return
    _held.pop(key, None)
    try:
        camera.stop()
    except Exception:                            # noqa: BLE001
        pass


def _start_hold(key, camera, start, stop, what):
    old = _release_held(key)
    if old is not None:
        try:
            stop(old)
        except Exception:                        # noqa: BLE001
            pass
    start(camera)
    timer = threading.Timer(HOLD_WATCHDOG_SECONDS, _watchdog_stop,
                            args=(key, camera))
    timer.daemon = True
    _held[key] = {"camera": camera, "timer": timer}
    timer.start()
    return {"flash": "ok", "log": f"PTZ holding {what}"}


def _run_ptz_move(cfg, runtime, key):
    try:
        direction = cfg.get("direction") or "left"
        pan = int(cfg.get("pan_speed") or 8)
        tilt = int(cfg.get("tilt_speed") or 8)
        cam = ptz_camera(runtime, _cam(cfg))
        if (cfg.get("mode") or "hold") == "nudge":
            cam.nudge(direction, pan_speed=pan, tilt_speed=tilt,
                      duration_ms=int(cfg.get("duration") or 400))
            return {"flash": "ok",
                    "log": f"PTZ move {direction} ({cfg.get('duration') or 400} ms)"}
        return _start_hold(
            key, cam,
            start=lambda c: c.pan_tilt(direction, pan, tilt),
            stop=lambda c: c.stop(),
            what=direction)
    except Exception as exc:                     # noqa: BLE001
        return _ptz_error(exc)


def _release_ptz_move(cfg, runtime, key):
    try:
        if (cfg.get("mode") or "hold") == "nudge":
            # the nudge's own timer decides when this one stops
            return {"flash": None}
        cam = _release_held(key)
        if cam is None:
            cam = ptz_camera(runtime, _cam(cfg))     # released in a new session
        cam.stop()
        return {"flash": None, "log": "PTZ stopped"}
    except Exception as exc:                     # noqa: BLE001
        return _ptz_error(exc)


def _run_ptz_zoom(cfg, runtime, key):
    try:
        direction = cfg.get("direction") or "in"
        speed = int(cfg.get("speed") or 4)
        cam = ptz_camera(runtime, _cam(cfg))
        if (cfg.get("mode") or "hold") == "nudge":
            cam.zoom_nudge(direction, speed=speed,
                           duration_ms=int(cfg.get("duration") or 400))
            return {"flash": "ok", "log": f"PTZ zoom {direction}"}
        return _start_hold(
            key, cam,
            start=lambda c: c.zoom(direction, speed),
            stop=lambda c: c.zoom("stop"),
            what=f"zoom {direction}")
    except Exception as exc:                     # noqa: BLE001
        return _ptz_error(exc)


def _release_ptz_zoom(cfg, runtime, key):
    try:
        if (cfg.get("mode") or "hold") == "nudge":
            return {"flash": None}
        cam = _release_held(key)
        if cam is None:
            cam = ptz_camera(runtime, _cam(cfg))
        cam.zoom("stop")
        return {"flash": None, "log": "PTZ zoom stopped"}
    except Exception as exc:                     # noqa: BLE001
        return _ptz_error(exc)


def _run_ptz_focus(cfg, runtime, key):
    try:
        mode = cfg.get("mode") or "auto"
        camera = ptz_camera(runtime, _cam(cfg))
        if mode in ("snap", "one-push"):
            result = camera.snap_focus()
            return {"flash": "ok", "log": f"PTZ snap focus · "
                    + (result.get("command") or "VISCA OnePushAF")}
        camera.focus(mode)
        return {"flash": "ok", "log": f"PTZ focus {mode}"}
    except Exception as exc:                     # noqa: BLE001
        return _ptz_error(exc)


def _run_ptz_snap_focus(cfg, runtime, key):
    try:
        result = ptz_camera(runtime, _cam(cfg)).snap_focus()
        how = result.get("command") or "VISCA OnePushAF"
        return {"flash": "ok", "title": "Snap", "log": f"PTZ snap focus · {how}"}
    except Exception as exc:                     # noqa: BLE001
        return _ptz_error(exc)


PTZ_NOTE = "Camera addresses come from Settings ▸ PTZ (up to 5)"
CAMERA_FIELD = Field("camera", "Camera (1–5)", type="number", default=1,
                     hint="which camera in Settings ▸ PTZ")

register(Builtin(
    "ptz.preset", "PTZ: Preset", "mdi-target",
    [CAMERA_FIELD,
     Field("preset", "Preset number", type="number", default=1,
           hint="0–254; recall the stored position")],
    _run_ptz_preset, description=PTZ_NOTE))

register(Builtin(
    "ptz.preset.save", "PTZ: Save preset", "mdi-pin-outline",
    [CAMERA_FIELD, Field("preset", "Preset number", type="number", default=1)],
    _run_ptz_preset_save, description=PTZ_NOTE))

register(Builtin(
    "ptz.home", "PTZ: Home", "mdi-home-outline", [CAMERA_FIELD],
    _run_ptz_home, description=PTZ_NOTE))

register(Builtin(
    "ptz.move", "PTZ: Move", "mdi-arrow-all",
    [CAMERA_FIELD,
     Field("mode", "Mode", type="select", default="hold",
           options=["hold", "nudge"],
           hint="hold: moves while you hold the key · nudge: fixed distance"),
     Field("direction", "Direction", type="select", default="left",
           options=["left", "right", "up", "down", "upleft", "upright",
                    "downleft", "downright"]),
     Field("pan_speed", "Pan speed (1–24)", type="number", default=8),
     Field("tilt_speed", "Tilt speed (1–20)", type="number", default=8),
     Field("duration", "Nudge duration (ms)", type="number", default=400,
           hint="only used by the nudge mode")],
    _run_ptz_move, release=_release_ptz_move,
    description=PTZ_NOTE + "; hold to move, release to stop"))

register(Builtin(
    "ptz.zoom", "PTZ: Zoom", "mdi-magnify-plus-outline",
    [CAMERA_FIELD,
     Field("mode", "Mode", type="select", default="hold",
           options=["hold", "nudge"],
           hint="hold: zooms while you hold the key · nudge: fixed distance"),
     Field("direction", "Direction", type="select", default="in",
           options=["in", "out"]),
     Field("speed", "Zoom speed (0–7)", type="number", default=4),
     Field("duration", "Nudge duration (ms)", type="number", default=400,
           hint="only used by the nudge mode")],
    _run_ptz_zoom, release=_release_ptz_zoom,
    description=PTZ_NOTE + "; hold to zoom, release to stop"))

def _run_ptz_tracking(cfg, runtime, key):
    try:
        mode = cfg.get("mode") or "toggle"
        res = ptz_camera(runtime, _cam(cfg)).autotrack(mode)
        return {"flash": "ok", "title": "TRACK " + ("on" if res["mode"] == "on" else "off"),
                "log": f"PTZ auto tracking {res['mode']}"}
    except Exception as exc:                     # noqa: BLE001
        return _ptz_error(exc)


def _run_ptz_exposure(cfg, runtime, key):
    try:
        direction = cfg.get("direction") or "up"
        res = ptz_camera(runtime, _cam(cfg)).exposure_comp(
            direction, step=cfg.get("step") or 1)
        label = {"up": "exp +", "down": "exp −", "reset": "exp 0"}.get(direction, "exp")
        log = f"PTZ {label}"
        if res.get("level") is not None:
            log += f" → {res['level']} ({res['min']}–{res['max']})"
        return {"flash": "ok", "title": label, "log": log}
    except Exception as exc:                     # noqa: BLE001
        return _ptz_error(exc)


register(Builtin(
    "ptz.tracking", "PTZ: Auto tracking", "mdi-eye-outline",
    [CAMERA_FIELD,
     Field("mode", "Mode", type="select", default="toggle",
           options=["toggle", "on", "off"])],
    _run_ptz_tracking,
    description=PTZ_NOTE + "; PTZOptics web API (autotrack&2/&3)"))

register(Builtin(
    "ptz.exposure", "PTZ: Exposure", "mdi-weather-sunny",
    [CAMERA_FIELD,
     Field("direction", "Direction", type="select", default="up",
           options=["up", "down", "reset"]),
     Field("step", "Step", type="number", default=1,
           hint="VISCA ignores this; PTZOptics bright range is 0–14")],
    _run_ptz_exposure,
    description=PTZ_NOTE + "; VISCA 0E 02/03/00, or the bright level over HTTP"))

register(Builtin(
    "ptz.focus.snap", "PTZ: Snap focus", "mdi-focus-auto",
    [CAMERA_FIELD],
    _run_ptz_snap_focus,
    description=PTZ_NOTE + "; one-push autofocus — focuses once on what's framed "
                "right now, instead of hunting continuously"))

register(Builtin(
    "ptz.focus", "PTZ: Focus", "mdi-focus-field",
    [CAMERA_FIELD,
     Field("mode", "Mode", type="select", default="auto",
           options=["auto", "manual", "stop", "snap"])],
    _run_ptz_focus, description=PTZ_NOTE))


# -- page switch -------------------------------------------------------------
def _run_page(cfg, runtime, key):
    """Switch the deck's page. The page lives in the browser, so the number (or
    'next'/'prev') travels back to the client that pressed the key."""
    raw = cfg.get("page")
    target = raw.strip().lower() if isinstance(raw, str) else raw
    if target in ("next", "prev", "", None):
        step = "prev" if target == "prev" else "next"
        return {"flash": "ok", "log": f"page → {step}", "page": step}
    if isinstance(target, str) and target.isdigit():
        target = int(target)
    if isinstance(target, int):
        deck = runtime.deck_of(key) or runtime.deck()
        pages = [p.get("name") or f"Page {i}"
                 for i, p in enumerate((deck or {}).get("pages") or [])]
        if 0 <= target < len(pages):
            return {"flash": "ok", "log": f"page → {pages[target]}", "page": target}
        return {"flash": "alert", "log": f"no page {target} (1-{len(pages)})"}
    return {"flash": "alert", "log": f"bad page {raw!r}"}


register(Builtin(
    "page", "Switch page", "mdi-file-document-outline",
    [Field("page", "Page: a number, or next / prev", type="text", default="next"),
     Field("label", "Label on the key (blank = the page's name)", type="text",
           default="", hint="e.g. 'Lyrics' or 'Cameras'")],
    _run_page))


def catalogue():
    return [b.to_json() for b in REGISTRY.values()]


def get(action_id):
    return REGISTRY.get(action_id)
