"""Minimal obs-websocket v5 client (OBS 28+), stdlib only.

Speaks the JSON protocol:
    op 0 Hello      <- server, carries auth challenge/salt
    op 1 Identify   -> client, with the SHA256 challenge response
    op 2 Identified <- server
    op 6 Request    -> client
    op 7 RequestResponse <- server
    op 5 Event      <- server (once subscribed)

Requests are synchronous with per-request ids so callers can just call
`client.request("StartRecord")` from a key press.
"""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import uuid

from .ws import WSClient, WSError


class OBSError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# shared client cache + discovery helpers
# ---------------------------------------------------------------------------

_clients: dict = {}
_clients_lock = threading.Lock()


def client_for(host="127.0.0.1", port=4455, password="") -> "OBSClient":
    """One connection per OBS endpoint, reused across keys and UI requests."""
    key = f"{host}:{port}"
    with _clients_lock:
        client = _clients.get(key)
        if client is not None:
            client.password = password or ""
            if client.connected:
                return client
            client.close()
        client = OBSClient(host, port, password)
        _clients[key] = client
        return client


def reset_clients():
    with _clients_lock:
        for c in _clients.values():
            try:
                c.close()
            except Exception:
                pass
        _clients.clear()


def probe(host="127.0.0.1", port=4455, password=""):
    """Connect and report what OBS says about itself. Raises OBSError."""
    c = client_for(host, port, password)
    c.connect()
    info = {}
    try:
        ver = c.request("GetVersion") or {}
        info["obs_version"] = ver.get("obsVersion")
        info["ws_version"] = ver.get("obsWebSocketVersion")
    except OBSError:
        pass
    try:
        info["scenes"] = [s.get("sceneName") for s in
                          (c.request("GetSceneList") or {}).get("scenes", [])]
        info["scenes"].reverse()          # OBS returns front-to-back
    except OBSError:
        info["scenes"] = []
    try:
        info["sources"] = [i.get("inputName") for i in
                           (c.request("GetInputList") or {}).get("inputs", [])]
    except OBSError:
        info["sources"] = []
    return info


def list_scenes(host="127.0.0.1", port=4455, password=""):
    info = probe(host, port, password)
    return info.get("scenes") or []


def list_sources(host="127.0.0.1", port=4455, password=""):
    info = probe(host, port, password)
    return info.get("sources") or []


def source_screenshot(host, port, password, source, width=640):
    """A JPEG still of any OBS source (base64 decoded), for preview tiles."""
    if not source:
        raise OBSError("no source given")
    client = client_for(host, port, password)
    data = client.request("GetSourceScreenshot", {
        "sourceName": source, "imageFormat": "jpg", "imageWidth": int(width)})
    raw = (data or {}).get("imageData") or ""
    if not raw:
        raise OBSError("OBS returned no image")
    payload = raw.split(",", 1)[-1]
    try:
        return base64.b64decode(payload)
    except Exception as exc:                     # noqa: BLE001
        raise OBSError(f"bad image data: {exc}") from exc


def current_scene(host, port, password):
    """Name of the scene that's live right now (the program output)."""
    client = client_for(host, port, password)
    data = client.request("GetCurrentProgramScene", {}) or {}
    return (data.get("sceneName") or data.get("currentProgramSceneName") or "").strip()


def program_screenshot(host, port, password, width=640):
    """A JPEG of whatever is live — the current program scene, composed."""
    scene = current_scene(host, port, password)
    if not scene:
        raise OBSError("OBS didn't say which scene is live")
    return source_screenshot(host, port, password, scene, width=width)


def list_filters(host, port, password, source=""):
    """Filter names on one source, for the key editor's dropdown."""
    if not source:
        return []
    client = client_for(host, port, password)
    try:
        listing = client.request("GetSourceFilterList",
                                 {"sourceName": source}) or {}
    except OBSError:
        return []
    return [f.get("filterName") for f in (listing.get("filters") or [])
            if f.get("filterName")]


class OBSClient:
    def __init__(self, host="127.0.0.1", port=4455, password="***", timeout=5.0,
                 event_subscriptions=0):
        self.url = f"ws://{host}:{port}"
        self.password = password or ""
        self.timeout = timeout
        # obs-websocket v5 EventSubscription flags: Scenes 4 | Inputs 8 | Filters 32
        self.event_subscriptions = event_subscriptions
        self.client: WSClient | None = None
        self._cond = threading.Condition()
        self._responses: dict[str, dict] = {}
        self._ident_error: str | None = None
        self._identified = False
        self.on_event = None
        self.events: list[dict] = []

    # -- lifecycle -------------------------------------------------------
    def connect(self):
        if self.client:
            return self
        client = WSClient(self.url, timeout=self.timeout)
        client.on_message = self._on_message
        client.on_close = self._on_close
        # publish the client BEFORE connecting: OBS sends Hello immediately,
        # and the reader thread needs self.client to answer it with Identify
        self.client = client
        try:
            client.connect()
        except Exception:
            self.client = None
            raise
        with self._cond:
            ok = self._cond.wait_for(lambda: self._identified or self._ident_error,
                                     timeout=self.timeout)
            err = self._ident_error
        if not ok:
            self.close()
            raise OBSError("no response from OBS (is WebSocket server enabled?)")
        if err:
            self.close()
            raise OBSError(err)
        return self

    def close(self):
        c, self.client = self.client, None
        self._identified = False
        if c:
            c.close()

    @property
    def connected(self):
        return bool(self.client and self._identified)

    # -- protocol --------------------------------------------------------
    @staticmethod
    def _auth_string(password, salt, challenge):
        secret = base64.b64encode(
            hashlib.sha256((password + salt).encode()).digest()).decode()
        return base64.b64encode(
            hashlib.sha256((secret + challenge).encode()).digest()).decode()

    def _on_message(self, text):
        try:
            msg = json.loads(text)
        except json.JSONDecodeError:
            return
        op = msg.get("op")
        d = msg.get("d") or {}
        if op == 0:                                     # Hello
            auth = d.get("authentication")
            identify = {"rpcVersion": 1,
                        "eventSubscriptions": self.event_subscriptions}
            if auth:
                if not self.password:
                    with self._cond:
                        self._ident_error = "OBS requires a password"
                        self._cond.notify_all()
                    return
                identify["authentication"] = self._auth_string(
                    self.password, auth.get("salt", ""), auth.get("challenge", ""))
            try:
                assert self.client
                self.client.send_json({"op": 1, "d": identify})
            except (OSError, WSError):
                pass
        elif op == 2:                                   # Identified
            with self._cond:
                self._identified = True
                self._cond.notify_all()
        elif op == 7:                                   # RequestResponse
            rid = (d.get("requestId") or "")
            with self._cond:
                self._responses[rid] = d
                self._cond.notify_all()
        elif op == 5:                                   # Event
            self.events.append(d)
            del self.events[:-100]
            if self.on_event:
                try:
                    self.on_event(d)
                except Exception:
                    pass

    def _on_close(self):
        with self._cond:
            self._identified = False
            if not self._ident_error:
                self._ident_error = "connection closed by OBS"
            self._cond.notify_all()

    # -- requests --------------------------------------------------------
    def request(self, request_type, data=None, timeout=None):
        if not self.connected:
            self.connect()
        rid = uuid.uuid4().hex
        payload = {"op": 6, "d": {"requestType": request_type, "requestId": rid}}
        if data:
            payload["d"]["requestData"] = data
        assert self.client
        self.client.send_json(payload)
        deadline = timeout or self.timeout
        with self._cond:
            got = self._cond.wait_for(lambda: rid in self._responses, timeout=deadline)
            resp = self._responses.pop(rid, None)
        if not got or resp is None:
            raise OBSError(f"{request_type}: timed out")
        status = resp.get("requestStatus") or {}
        if not status.get("result", True):
            raise OBSError(f"{request_type}: {status.get('comment') or 'failed'}")

        # key lookups are case-insensitive-ish in OBS: normalise common ones
        return resp.get("responseData") or {}

    # -- conveniences ----------------------------------------------------
    def toggle_record(self):
        d = self.request("GetRecordStatus")
        active = (d.get("outputActive") if d else None)
        if active is None:                       # some versions nest it
            active = d.get("outputActive", False)
        return self.request("StopRecord" if active else "StartRecord")

    def status(self):
        out = {}
        try:
            out["recording"] = bool((self.request("GetRecordStatus") or {}).get("outputActive"))
        except OBSError:
            out["recording"] = None
        try:
            out["streaming"] = bool((self.request("GetStreamStatus") or {}).get("outputActive"))
        except OBSError:
            out["streaming"] = None
        try:
            out["scene"] = (self.request("GetCurrentProgramScene") or {}).get("currentProgramSceneName")
        except OBSError:
            out["scene"] = None
        return out
