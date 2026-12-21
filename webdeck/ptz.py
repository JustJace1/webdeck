"""PTZ camera control without a plugin: VISCA over IP, and PTZOptics' HTTP CGI.

Two transports, one vocabulary:

* ``visa-ip``  — UDP (default 52381) carrying VISCA-over-IP frames:
                 ``01 00 | len | sequence | <visca payload>``
* ``http``     — PTZOptics' ``/cgi-bin/ptzctrl.cgi?ptzcmd&<cmd>[&p1][&p2]``

Everything is stdlib: a UDP socket and urllib.
"""

from __future__ import annotations

import socket
import struct
import threading
import time
import urllib.error
import urllib.request

DEFAULT_PORT_VISCA = 52381
DEFAULT_PORT_HTTP = 80

# VISCA payloads (Sony VISCA, what PTZOptics/Hikvision-style cameras speak)
VISCA_PRESET_RECALL = bytes([0x81, 0x01, 0x04, 0x3F, 0x02, 0x00, 0xFF])
VISCA_PRESET_SET = bytes([0x81, 0x01, 0x04, 0x3F, 0x01, 0x00, 0xFF])
VISCA_HOME = bytes([0x81, 0x01, 0x06, 0x04, 0xFF])
VISCA_STOP = bytes([0x81, 0x01, 0x06, 0x01, 0x00, 0x00, 0x03, 0x03, 0xFF])
VISCA_ZOOM_STOP = bytes([0x81, 0x01, 0x04, 0x07, 0x00, 0xFF])
VISCA_FOCUS_AUTO = bytes([0x81, 0x01, 0x04, 0x38, 0x02, 0xFF])
VISCA_FOCUS_MANUAL = bytes([0x81, 0x01, 0x04, 0x38, 0x03, 0xFF])
VISCA_FOCUS_STOP = bytes([0x81, 0x01, 0x04, 0x08, 0x00, 0xFF])
VISCA_ZOOM_STOP_ALT = VISCA_ZOOM_STOP
VISCA_INQUIRY_PANTILT = bytes([0x81, 0x09, 0x06, 0x12, 0xFF])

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
                 timeout=1.0):
        self.host = (host or "").strip()
        self.protocol = (protocol or "visa-ip").strip().lower()
        if self.protocol not in ("visa-ip", "http"):
            self.protocol = "visa-ip"
        self.port = int(port) if port else (
            DEFAULT_PORT_VISCA if self.protocol == "visa-ip" else DEFAULT_PORT_HTTP)
        self.timeout = timeout
        self._seq = 0
        self.last_reply = None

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
            with urllib.request.urlopen(url, timeout=self.timeout) as resp:
                body = resp.read(2048)
                self.last_reply = body
                return body
        except (urllib.error.URLError, OSError) as exc:
            raise PTZError(f"HTTP CGI failed: {exc}") from exc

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

    # -- probing ---------------------------------------------------------
    def probe(self):
        """Cheap liveness check; returns a dict describing what answered."""
        info = {"protocol": self.protocol, "host": self.host, "port": self.port}
        if self.protocol == "http":
            url = f"http://{self.host}:{self.port}/cgi-bin/param.cgi?get_imageattr"
            try:
                with urllib.request.urlopen(url, timeout=self.timeout) as resp:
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


def camera_for(settings):
    """Build a Camera from the global PTZ settings block."""
    settings = settings or {}
    return Camera(host=settings.get("host") or "",
                  port=settings.get("port") or None,
                  protocol=settings.get("protocol") or "visa-ip",
                  timeout=float(settings.get("timeout") or 1.0))
