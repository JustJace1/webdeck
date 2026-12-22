"""PTZ camera control without a plugin: VISCA over IP, and PTZOptics' HTTP CGI.

Two transports, one vocabulary:

* ``visa-ip``  — UDP (default 52381) carrying VISCA-over-IP frames:
                 ``01 00 | len | sequence | <visca payload>``
* ``http``     — PTZOptics' ``/cgi-bin/ptzctrl.cgi?ptzcmd&<cmd>[&p1][&p2]``

Everything is stdlib: a UDP socket and urllib.
"""

from __future__ import annotations

import base64
import re
import socket
import struct
import threading
import time
import urllib.error
import urllib.request

DEFAULT_PORT_VISCA = 52381
DEFAULT_PORT_HTTP = 80
MAX_CAMERAS = 5                    # cameras the settings panel exposes

# VISCA payloads (Sony VISCA, what PTZOptics/Hikvision-style cameras speak)
VISCA_PRESET_RECALL = bytes([0x81, 0x01, 0x04, 0x3F, 0x02, 0x00, 0xFF])
VISCA_PRESET_SET = bytes([0x81, 0x01, 0x04, 0x3F, 0x01, 0x00, 0xFF])
VISCA_HOME = bytes([0x81, 0x01, 0x06, 0x04, 0xFF])
VISCA_STOP = bytes([0x81, 0x01, 0x06, 0x01, 0x00, 0x00, 0x03, 0x03, 0xFF])
VISCA_ZOOM_STOP = bytes([0x81, 0x01, 0x04, 0x07, 0x00, 0xFF])
VISCA_FOCUS_AUTO = bytes([0x81, 0x01, 0x04, 0x38, 0x02, 0xFF])
VISCA_FOCUS_MANUAL = bytes([0x81, 0x01, 0x04, 0x38, 0x03, 0xFF])
VISCA_FOCUS_STOP = bytes([0x81, 0x01, 0x04, 0x08, 0x00, 0xFF])
# OnePushAF: autofocus once, right now (the "snap focus" key)
VISCA_FOCUS_ONEPUSH = bytes([0x81, 0x01, 0x04, 0x18, 0x01, 0xFF])
VISCA_ZOOM_STOP_ALT = VISCA_ZOOM_STOP
VISCA_INQUIRY_PANTILT = bytes([0x81, 0x09, 0x06, 0x12, 0xFF])
# exposure compensation: press-and-hold style step commands
VISCA_EXP_UP = bytes([0x81, 0x01, 0x04, 0x0E, 0x02, 0xFF])
VISCA_EXP_DOWN = bytes([0x81, 0x01, 0x04, 0x0E, 0x03, 0xFF])
VISCA_EXP_RESET = bytes([0x81, 0x01, 0x04, 0x0E, 0x00, 0xFF])

# PTZOptics image values (documented range for `bright`)
BRIGHT_MIN, BRIGHT_MAX = 0, 14
BRIGHT_DEFAULT = 7

# last known brightness per endpoint, so "up" twice really means +2 over HTTP
_bright_cache = {}
_snapshot_path = {}      # (host, port) -> snapshot path that worked
_snapshot_fail = {}      # (host, port) -> (when, message) of the last total failure
_bright_at = {}
BRIGHT_CACHE_SECONDS = 30.0
# last auto-tracking state per endpoint, for the toggle key
_track_cache = {}

PAN_DIR = {"left": 0x01, "right": 0x02, "stop": 0x03}
TILT_DIR = {"up": 0x01, "down": 0x02, "stop": 0x03}
DIRECTIONS = ["left", "right", "up", "down", "upleft", "upright",
              "downleft", "downright", "stop"]

# PTZOptics HTTP CGI command names
HTTP_MOVE = {"left": "left", "right": "right", "up": "up", "down": "down",
             "upleft": "upleft", "upright": "upright",
             "downleft": "downleft", "downright": "downright",
             "stop": "ptz_stop"}


class PTZError(RuntimeError):
    pass


def _clamp(value, low, high):
    try:
        value = int(value)
    except (TypeError, ValueError):
        return low
    return max(low, min(high, value))


class Camera:
    """One camera endpoint. Cheap to build; sockets are per send."""

    def __init__(self, host="192.168.1.100", port=None, protocol="visa-ip",
                 timeout=1.0, web_port=None, user="", password="",
                 snapshot_path=""):
        self.host = (host or "").strip()
        self.web_port = int(web_port) if web_port else None
        # some cameras protect their web API with HTTP basic auth
        self.user = str(user or "").strip()
        self.password = str(password or "")
        # some cameras use a different path for stills; set it to skip probing
        self.snapshot_path = str(snapshot_path or "").strip()
        self.protocol = (protocol or "visa-ip").strip().lower()
        if self.protocol not in ("visa-ip", "http"):
            self.protocol = "visa-ip"
        self.port = int(port) if port else (
            DEFAULT_PORT_VISCA if self.protocol == "visa-ip" else DEFAULT_PORT_HTTP)
        self.timeout = timeout
        self._seq = 0
        self.last_reply = None

    def _open(self, url, timeout=None):
        """urlopen with basic auth when the camera asks for it."""
        request = urllib.request.Request(url)
        if self.user or self.password:
            token = base64.b64encode(
                f"{self.user}:{self.password}".encode()).decode()
            request.add_header("Authorization", "Basic " + token)
        return urllib.request.urlopen(request, timeout=timeout or self.timeout)

    # -- VISCA over IP ---------------------------------------------------
    def _visca_frame(self, payload: bytes, kind: int = 0x00) -> bytes:
        self._seq = (self._seq + 1) & 0xFFFFFFFF
        return (bytes([0x01, kind]) + struct.pack(">H", len(payload))
                + struct.pack(">I", self._seq) + payload)

    def _send_visca(self, payload: bytes, kind: int = 0x00, wait_reply=False):
        if not self.host:
            raise PTZError("no camera host configured")
        frame = self._visca_frame(payload, kind)
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.settimeout(self.timeout)
            sock.sendto(frame, (self.host, self.port))
            if wait_reply:
                try:
                    data, _addr = sock.recvfrom(64)
                    self.last_reply = data
                    return data
                except socket.timeout:
                    self.last_reply = None
                    return None
            return b""
        except OSError as exc:
            raise PTZError(f"VISCA send failed: {exc}") from exc
        finally:
            sock.close()

    # -- HTTP CGI --------------------------------------------------------
    def _send_http(self, command: str, *params):
        if not self.host:
            raise PTZError("no camera host configured")
        parts = ["ptzcmd", command] + [str(p) for p in params if p is not None]
        url = (f"http://{self.host}:{self.port}/cgi-bin/ptzctrl.cgi?"
               + "&".join(parts))
        try:
            with self._open(url) as resp:
                body = resp.read(2048)
                self.last_reply = body
                return body
        except (urllib.error.URLError, OSError) as exc:
            raise PTZError(f"HTTP CGI failed: {exc}") from exc

    def _query(self, base, query):
        """GET base?query, returning the body as text (raises PTZError)."""
        if not self.host:
            raise PTZError("no camera host configured")
        url = f"http://{self.host}:{self.security_port()}{base}?{query}"
        try:
            with self._open(url) as resp:
                body = resp.read(4096)
                self.last_reply = body
                return body.decode("utf-8", "replace")
        except (urllib.error.URLError, OSError) as exc:
            raise PTZError(f"HTTP CGI failed: {exc}") from exc

    def security_port(self):
        """Port for the camera's web API (HTTP CGI).

        Movement may be configured for VISCA-over-IP on 52381, but auto-tracking
        and image values only exist on the camera's web UI.
        """
        if self.protocol == "http":
            return self.port
        return int(self.web_port or 80)

    # -- vocabulary ------------------------------------------------------
    def preset_recall(self, number):
        n = _clamp(number, 0, 254)
        if self.protocol == "http":
            return self._send_http("poscall", n)
        return self._send_visca(VISCA_PRESET_RECALL[:5] + bytes([n, 0xFF]))

    def preset_set(self, number):
        n = _clamp(number, 0, 254)
        if self.protocol == "http":
            return self._send_http("posset", n)
        return self._send_visca(VISCA_PRESET_SET[:5] + bytes([n, 0xFF]))

    def home(self):
        if self.protocol == "http":
            return self._send_http("home")
        return self._send_visca(VISCA_HOME)

    def pan_tilt(self, direction, pan_speed=8, tilt_speed=8):
        if direction not in DIRECTIONS:
            raise PTZError(f"unknown direction {direction}")
        if self.protocol == "http":
            # PTZOptics CGI takes pan/tilt speed as two params on movement cmds
            if direction == "stop":
                return self._send_http(HTTP_MOVE["stop"])
            return self._send_http(HTTP_MOVE[direction],
                                   _clamp(pan_speed, 1, 24), _clamp(tilt_speed, 1, 20))
        pan = pan_speed if "right" in direction else (
            pan_speed if "left" in direction else 0)
        tilt = tilt_speed if "up" in direction else (
            tilt_speed if "down" in direction else 0)
        # 0 is a valid speed here: it means "this axis does not move"
        vv = _clamp(pan, 0, 24)
        ww = _clamp(tilt, 0, 20)
        yy = 0x03 if "left" not in direction and "right" not in direction else (
            PAN_DIR["right"] if "right" in direction else PAN_DIR["left"])
        zz = 0x03 if "up" not in direction and "down" not in direction else (
            TILT_DIR["up"] if "up" in direction else TILT_DIR["down"])
        if direction == "stop":
            vv, ww, yy, zz = 0, 0, 3, 3
        payload = bytes([0x81, 0x01, 0x06, 0x01, vv, ww, yy, zz, 0xFF])
        return self._send_visca(payload)

    def stop(self):
        if self.protocol == "http":
            return self._send_http("ptz_stop")
        return self._send_visca(VISCA_STOP)

    def zoom(self, direction, speed=4):
        if self.protocol == "http":
            return self._send_http("zoom_in" if direction == "in" else "zoom_out")
        sp = _clamp(speed, 0, 7)
        if direction == "in":
            return self._send_visca(bytes([0x81, 0x01, 0x04, 0x07, 0x20 | sp, 0xFF]))
        if direction == "out":
            return self._send_visca(bytes([0x81, 0x01, 0x04, 0x07, 0x30 | sp, 0xFF]))
        return self._send_visca(VISCA_ZOOM_STOP)

    # one-push ("snap") autofocus: focus once on what's in frame, then hold.
    # Firmware names it differently, so try the documented spellings in turn.
    SNAP_FOCUS_CGI = (
        ("/cgi-bin/ptzctrl.cgi", "ptzcmd&focusone"),
        ("/cgi-bin/ptzctrl.cgi", "ptzcmd&focusauto"),
        ("/cgi-bin/param.cgi", "post_image_value&focusmode&auto"),
        ("/cgi-bin/param.cgi", "post_image_value&focusmode&one-push"),
    )

    def snap_focus(self):
        """Focus once, now — VISCA OnePushAF, or the camera's CGI equivalent."""
        if self.protocol != "http":
            self._send_visca(VISCA_FOCUS_ONEPUSH)
            return {"mode": "one-push", "transport": "visca"}
        last_error = None
        for base, query in self.SNAP_FOCUS_CGI:
            try:
                reply = self._query(base, query)
            except PTZError as exc:
                last_error = exc
                continue
            return {"mode": "one-push", "transport": "http",
                    "command": f"{base}?{query}", "reply": (reply or "").strip()[:80]}
        raise PTZError(f"snap focus failed: {last_error}")

    def focus(self, mode):
        if self.protocol == "http":
            return self._send_http({"auto": "focus_auto",
                                    "manual": "focus_lock"}.get(mode, "focus_auto")
                                   if mode != "stop" else "focus_lock")
        if mode == "auto":
            return self._send_visca(VISCA_FOCUS_AUTO)
        if mode == "manual":
            return self._send_visca(VISCA_FOCUS_MANUAL)
        return self._send_visca(VISCA_FOCUS_STOP)

    # -- auto tracking (PTZOptics web API) -------------------------------
    def autotrack(self, mode="toggle"):
        """Turn the camera's auto-tracking on or off.

        Documented on the camera's web API only (PTZOptics Move series):
        ``post_image_value&autotrack&2`` on, ``&3`` off. Tried on ptzctrl.cgi
        first, then param.cgi, because firmware differs between models.
        """
        mode = (mode or "toggle").strip().lower()
        key = (self.host, self.security_port())
        if mode == "toggle":
            mode = "off" if _track_cache.get(key) else "on"
        if mode not in ("on", "off"):
            raise PTZError(f"unknown tracking mode {mode}")
        value = 2 if mode == "on" else 3
        last_error = None
        reply = None
        for base in ("/cgi-bin/ptzctrl.cgi", "/cgi-bin/param.cgi"):
            try:
                reply = self._query(base, f"post_image_value&autotrack&{value}")
                last_error = None
                break
            except PTZError as exc:
                last_error = exc
        if last_error is not None:
            raise PTZError(f"auto tracking failed: {last_error}")
        _track_cache[key] = (mode == "on")
        return {"mode": mode, "reply": (reply or "").strip()[:120]}

    # -- exposure compensation -------------------------------------------
    def exposure_comp(self, direction="up", step=1):
        """Nudge exposure compensation up or down (or reset it).

        VISCA has first-class step commands (0E 02 / 0E 03 / 0E 00). PTZOptics'
        web API only exposes the absolute brightness level 0–14, so over HTTP we
        read the current value, move it, and write it back.
        """
        direction = (direction or "up").strip().lower()
        if self.protocol == "visa-ip":
            payload = {"up": VISCA_EXP_UP, "down": VISCA_EXP_DOWN,
                       "reset": VISCA_EXP_RESET}.get(direction)
            if payload is None:
                raise PTZError(f"unknown exposure direction {direction}")
            self._send_visca(payload)
            return {"direction": direction}

        key = (self.host, self.security_port())
        if direction == "reset":
            level = BRIGHT_DEFAULT
        elif direction in ("up", "down"):
            current = self._brightness(key)
            if current is None:
                current = BRIGHT_DEFAULT
            delta = abs(int(step or 1))
            if direction == "down":
                delta = -delta
            level = _clamp(current + delta, BRIGHT_MIN, BRIGHT_MAX)
        else:
            raise PTZError(f"unknown exposure direction {direction}")
        self._query("/cgi-bin/param.cgi", f"post_image_value&bright&{level}")
        self._remember_bright(key, level)
        return {"direction": direction, "level": level, "min": BRIGHT_MIN,
                "max": BRIGHT_MAX}

    def _brightness(self, key):
        """Current `bright` level.

        A value we set ourselves is authoritative for a short while: cameras
        can be slow to reflect a new level in ``get_imageattr``, and a stale read
        would make two "down" presses both land on the same step.
        """
        cached = _bright_cache.get(key)
        if cached is not None and time.time() - _bright_at.get(key, 0) < BRIGHT_CACHE_SECONDS:
            return cached
        try:
            body = self._query("/cgi-bin/param.cgi", "get_imageattr")
        except PTZError:
            return cached
        match = re.search(r"bright\s*[=:]\s*(\d+)", body, re.I)
        if match:
            value = _clamp(match.group(1), BRIGHT_MIN, BRIGHT_MAX)
            self._remember_bright(key, value)
            return value
        return cached

    @staticmethod
    def _remember_bright(key, value):
        _bright_cache[key] = value
        _bright_at[key] = time.time()

    def nudge(self, direction, pan_speed=8, tilt_speed=8, duration_ms=400,
              stopper=None):
        """Start moving, then stop after duration_ms (in the background)."""
        self.pan_tilt(direction, pan_speed, tilt_speed)
        stop = stopper or self.stop
        timer = threading.Timer(max(0.05, duration_ms / 1000.0), _safe(stop))
        timer.daemon = True
        timer.start()
        return timer

    def zoom_nudge(self, direction, speed=4, duration_ms=400, stopper=None):
        self.zoom(direction, speed)
        stop = stopper or (lambda: self.zoom("stop"))
        timer = threading.Timer(max(0.05, duration_ms / 1000.0), _safe(stop))
        timer.daemon = True
        timer.start()
        return timer

    # -- stills ----------------------------------------------------------
    # tried in order; the one that answers is remembered per camera
    SNAPSHOT_PATHS = ("/snapshot.jpg",
                      "/snapshot.cgi",
                      "/cgi-bin/snapshot.cgi",
                      "/cgi-bin/snapshot.cgi?1",
                      "/cgi-bin/snapshot.cgi?snapshot",
                      "/cgi-bin/snapshot.jpg",
                      "/tmpfs/auto.jpg",
                      "/cgi-bin/auto.jpg",
                      "/cgi-bin/jpg/image.cgi",
                      "/cgi-bin/mjpg/video.cgi",
                      "/ISAPI/Streaming/channels/101/picture",
                      "/image.jpg")

    def snapshot(self, timeout=None, path=None):
        """One JPEG frame from the camera's web server.

        PTZOptics serves /snapshot.jpg; other cameras in the same family use a
        cgi endpoint, so try the usual suspects and report what came back. The
        path that works is remembered, and a total failure is remembered briefly,
        so a dead camera doesn't cost five timeouts on every refresh.
        """
        if not self.host:
            raise PTZError("no camera host configured")
        base = f"http://{self.host}:{self.security_port()}"
        key = (self.host, self.security_port(), self.user)
        cached_path = _snapshot_path.get(key)
        path = path or self.snapshot_path
        if path:
            tried = [path]
        elif cached_path:
            tried = [cached_path] + [p for p in self.SNAPSHOT_PATHS if p != cached_path]
        else:
            tried = list(self.SNAPSHOT_PATHS)
        recent = _snapshot_fail.get(key)
        if recent and time.time() - recent[0] < 10:
            raise PTZError(recent[1])
        problems = []
        for candidate in tried:
            url = base + candidate
            try:
                # once the path is known, be patient with a slow camera
                patient = bool(path or cached_path)
                limit = timeout or (6.0 if patient else 4.0)
                with self._open(url, timeout=limit) as resp:
                    data = resp.read()
                    ctype = resp.headers.get("Content-Type", "")
                    if data[:2] == b"\xff\xd8" or "image" in ctype:
                        _snapshot_path[key] = candidate
                        _snapshot_fail.pop(key, None)
                        return data
                    problems.append(f"{candidate} → {resp.status} {ctype or 'no type'}")
            except urllib.error.HTTPError as exc:
                hint = " (wants a login?)" if exc.code in (401, 403) else ""
                problems.append(f"{candidate} → HTTP {exc.code}{hint}")
            except (urllib.error.URLError, OSError) as exc:
                problems.append(f"{candidate} → {exc}")
        # one identical reason for every path is a connection/auth problem, not
        # twelve different ones — say it once
        reasons = {p.split(" → ", 1)[1] for p in problems if " → " in p}
        if len(reasons) == 1 and len(problems) > 1:
            only = reasons.pop()
            detail = (f"{only} on every path" if "refused" in only
                      or "timed out" in only else only)
            message = (f"no JPEG from {self.host}:{self.security_port()} — {detail}"
                       f" (tried {len(problems)} paths, first {tried[0]})")
        else:
            message = (f"no JPEG from {self.host}:{self.security_port()} — "
                       + "; ".join(problems))
        _snapshot_fail[key] = (time.time(), message)
        raise PTZError(message)

    # -- probing ---------------------------------------------------------
    def probe(self):
        """Cheap liveness check; returns a dict describing what answered."""
        info = {"protocol": self.protocol, "host": self.host, "port": self.port}
        if self.protocol == "http":
            url = f"http://{self.host}:{self.port}/cgi-bin/param.cgi?get_imageattr"
            try:
                with self._open(url) as resp:
                    info["ok"] = True
                    info["status"] = resp.status
                    info["body"] = resp.read(200).decode("utf-8", "replace").strip()
            except Exception as exc:                 # noqa: BLE001
                info["ok"] = False
                info["error"] = str(exc)
            return info
        try:
            reply = self._send_visca(VISCA_INQUIRY_PANTILT, kind=0x10,
                                     wait_reply=True)
            info["ok"] = reply is not None
            info["reply"] = reply.hex(" ") if reply else None
            if reply is None:
                info["error"] = ("no reply (camera may ignore inquiries, or the "
                                 "port/address is wrong)")
        except PTZError as exc:
            info["ok"] = False
            info["error"] = str(exc)
        return info


def _safe(fn):
    def wrapper():
        try:
            fn()
        except Exception:                            # noqa: BLE001
            pass
    return wrapper


def probe_snapshots(host, port=80, user="", password="", timeout=2.5, paths=None):
    """Try every known snapshot path and report what each one said.

    Used by `python3 -m webdeck snapshot <ip>` — the quickest way to find out
    which still URL a camera actually serves.
    """
    results = []
    for path in (paths or Camera.SNAPSHOT_PATHS):
        camera = Camera(host=host, port=port, protocol="http", timeout=timeout,
                        user=user, password=password)
        camera.snapshot_path = ""
        url = f"http://{host}:{port}{path}"
        try:
            with camera._open(url) as resp:
                data = resp.read(262144)        # streams never end; sniff the top
                ctype = resp.headers.get("Content-Type", "") or "?"
                multipart = "multipart" in ctype
                ok = data[:2] == b"\xff\xd8" or ("image" in ctype and not multipart)
                declared = resp.headers.get("Content-Length")
                results.append({"path": path, "ok": ok, "status": resp.status,
                                "type": ctype, "bytes": int(declared or len(data)),
                                "stream": multipart})
        except urllib.error.HTTPError as exc:
            results.append({"path": path, "ok": False, "status": exc.code,
                            "type": "", "bytes": 0,
                            "error": "wants a login" if exc.code in (401, 403)
                                     else f"HTTP {exc.code}"})
        except (urllib.error.URLError, OSError) as exc:
            results.append({"path": path, "ok": False, "status": 0, "type": "",
                            "bytes": 0, "error": str(exc)})
    return results


def reset_snapshot_cache(host=None, port=None):
    """Forget cached snapshot results — used when someone presses Test."""
    if host is None:
        _snapshot_path.clear()
        _snapshot_fail.clear()
        return
    for cache in (_snapshot_path, _snapshot_fail):
        for key in [k for k in list(cache) if k[0] == host and k[1] == port]:
            cache.pop(key, None)


def camera_for(settings):
    """Build a Camera from the global PTZ settings block."""
    settings = settings or {}
    return Camera(host=settings.get("host") or "",
                  port=settings.get("port") or None,
                  protocol=settings.get("protocol") or "visa-ip",
                  timeout=float(settings.get("timeout") or 1.0),
                  web_port=settings.get("web_port") or None,
                  user=settings.get("user") or "",
                  password=settings.get("password") or "",
                  snapshot_path=settings.get("snapshot_path") or "")
