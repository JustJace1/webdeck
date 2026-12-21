"""Keeps a live picture of OBS next to the runtime.

The deck needs to answer questions the browser shouldn't have to poll: which
scene is live, is that mic muted, is that filter on. So one background client
subscribes to OBS events (scenes, inputs, filters), takes a snapshot whenever it
(re)connects, and pushes the result into the runtime, which notifies the decks.

Everything is best-effort: OBS not running is a normal state, not an error.
"""

from __future__ import annotations

import threading
import time

from .obs import OBSClient, OBSError

# obs-websocket v5 EventSubscription flags
SUB_GENERAL = 1 << 0
SUB_SCENES = 1 << 2
SUB_INPUTS = 1 << 3
SUB_FILTERS = 1 << 5
SUB_SCENE_ITEMS = 1 << 7
SUBSCRIPTIONS = SUB_SCENES | SUB_INPUTS | SUB_FILTERS | SUB_SCENE_ITEMS


class OBSMonitor:
    def __init__(self, runtime, interval=2.5, timeout=4.0):
        self.runtime = runtime
        self.interval = interval
        self.timeout = timeout
        self.client = None
        self._thread = None
        self._running = False
        self._key = None            # (host, port, password) of the live connection
        self._item_names = {}       # (scene, sceneItemId) -> source name
        self._lock = threading.Lock()

    # -- lifecycle -------------------------------------------------------
    def start(self):
        if self._thread and self._thread.is_alive():
            return self
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="obs-monitor",
                                        daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._running = False
        with self._lock:
            client, self.client = self.client, None
        if client is not None:
            try:
                client.close()
            except Exception:                     # noqa: BLE001
                pass
        self.runtime.obs_offline()

    # -- main loop -------------------------------------------------------
    def _settings_key(self):
        cfg = self.runtime.obs_settings() or {}
        return (str(cfg.get("host") or ""), int(cfg.get("port") or 4455),
                str(cfg.get("password") or ""))

    def _loop(self):
        while self._running:
            try:
                self.tick()
            except Exception:                     # noqa: BLE001
                pass
            # sleep in small steps so stop() is responsive and settings changes
            # are picked up quickly
            for _ in range(int(max(1, self.interval * 4))):
                if not self._running:
                    return
                time.sleep(0.25)

    def tick(self):
        """One connection check; call it directly in tests."""
        want = self._settings_key()
        if not want[0]:
            if self.client is not None:
                self._disconnect()
            self.runtime.obs_offline()
            return
        client = self.client
        if client is not None and self._key == want and client.connected:
            return
        self._disconnect()
        self._connect(want)

    def _disconnect(self):
        with self._lock:
            client, self.client = self.client, None
        if client is not None:
            try:
                client.close()
            except Exception:                     # noqa: BLE001
                pass

    def _connect(self, key):
        host, port, password = key
        client = OBSClient(host, port, password, timeout=self.timeout,
                           event_subscriptions=SUBSCRIPTIONS)
        client.on_event = self._on_event
        try:
            client.connect()
        except (OBSError, OSError):
            self.runtime.obs_offline()
            return
        with self._lock:
            self.client = client
        self._key = key
        self.snapshot()

    # -- state ------------------------------------------------------------
    def snapshot(self):
        """Pull the current scene, mute and filter states in one go."""
        client = self.client
        if client is None or not client.connected:
            return
        try:
            scenes = client.request("GetSceneList") or {}
            scene = scenes.get("currentProgramSceneName")
        except Exception:                         # noqa: BLE001
            scene = None

        muted = {}
        filters = {}
        try:
            inputs = (client.request("GetInputList") or {}).get("inputs") or []
        except Exception:                         # noqa: BLE001
            inputs = []
        for entry in inputs:
            name = entry.get("inputName")
            if not name:
                continue
            try:
                info = client.request("GetInputMute", {"inputName": name}) or {}
                muted[name] = bool(info.get("inputMuted"))
            except Exception:                     # noqa: BLE001
                pass
            try:
                listing = client.request("GetSourceFilterList",
                                         {"sourceName": name}) or {}
                filters[name] = {
                    f.get("filterName"): bool(f.get("filterEnabled"))
                    for f in (listing.get("filters") or [])
                    if f.get("filterName")
                }
            except Exception:                     # noqa: BLE001
                pass

        # what's visible in the live scene, plus the id -> name map the
        # SceneItemEnableStateChanged event needs
        visible = {}
        if scene:
            try:
                items = (client.request("GetSceneItemList",
                                        {"sceneName": scene}) or {}).get("sceneItems") or []
            except Exception:                     # noqa: BLE001
                items = []
            for item in items:
                source = item.get("sourceName")
                item_id = item.get("sceneItemId")
                if source is None:
                    continue
                visible[source] = bool(item.get("sceneItemEnabled"))
                if item_id is not None:
                    with self._lock:
                        self._item_names[(scene, item_id)] = source

        self.runtime.obs_apply({"connected": True, "scene": scene,
                                "muted": muted, "filters": filters,
                                "visible": {scene: visible} if scene else {}})

    def _on_event(self, event):
        kind = event.get("eventType")
        data = event.get("eventData") or {}
        if kind == "CurrentProgramSceneChanged":
            self.runtime.obs_apply({"connected": True,
                                    "scene": data.get("sceneName")})
        elif kind == "SourceMuteStateChanged":
            name = data.get("sourceName")
            if name:
                self.runtime.obs_apply({"connected": True,
                                        "muted": {name: bool(data.get("sourceMuted"))}})
        elif kind == "SceneItemEnableStateChanged":
            scene = data.get("sceneName")
            item_id = data.get("sceneItemId")
            with self._lock:
                source = self._item_names.get((scene, item_id))
            if scene and source:
                self.runtime.obs_apply({"connected": True,
                                        "visible": {scene: {
                                            source: bool(data.get("sceneItemEnabled"))}}})
        elif kind == "SourceFilterEnableStateChanged":
            source = data.get("sourceName")
            name = data.get("filterName")
            if source and name:
                self.runtime.obs_apply({"connected": True,
                                        "filters": {source: {name: bool(
                                            data.get("filterEnabled"))}}})
