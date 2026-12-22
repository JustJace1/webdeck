"""Live OBS state (scene/mute/filter), countdown timers, and the timed keys."""

import os
import shutil
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

from test_obs import FakeOBS                                  # noqa: E402
from webdeck import actions                                   # noqa: E402
from webdeck.observe import OBSMonitor                        # noqa: E402
from webdeck.plugins import PluginManager                     # noqa: E402
from webdeck.runtime import Runtime                           # noqa: E402


class FakeRuntime:
    """Just enough runtime for the monitor."""

    def __init__(self, host, port):
        self.host, self.port = host, port
        self.state = {"connected": False, "scene": None, "muted": {},
                      "filters": {}, "visible": {}}

    def obs_settings(self):
        return {"host": self.host, "port": self.port, "password": ""}

    def obs_apply(self, changes):
        if changes.get("connected") is not None:
            self.state["connected"] = bool(changes["connected"])
        if changes.get("scene") is not None:
            self.state["scene"] = changes["scene"]
        for name, value in (changes.get("muted") or {}).items():
            self.state["muted"][name] = bool(value)
        for source, filters in (changes.get("filters") or {}).items():
            self.state["filters"].setdefault(source, {}).update(filters)
        for scene, items in (changes.get("visible") or {}).items():
            self.state["visible"].setdefault(scene, {}).update(items)

    def obs_offline(self):
        self.state["connected"] = False


def close_fake(fake):
    try:
        for conn in list(getattr(fake, "clients", [])):
            try:
                conn.close()
            except Exception:                     # noqa: BLE001
                pass
        fake.server.shutdown()
        fake.server.server_close()
    except Exception:                             # noqa: BLE001
        pass


def wait_for(predicate, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


class TestMonitor(unittest.TestCase):
    def setUp(self):
        self.fake = FakeOBS(password="", require_auth=False)
        self.addCleanup(close_fake, self.fake)
        self.rt = FakeRuntime("127.0.0.1", self.fake.port)
        self.monitor = OBSMonitor(self.rt, interval=0.2, timeout=3)
        self.addCleanup(self.monitor.stop)

    def test_snapshot_reads_scene_mutes_and_filters(self):
        self.monitor.tick()
        self.assertTrue(self.rt.state["connected"])
        self.assertEqual(self.rt.state["scene"], "Main")
        self.assertEqual(self.rt.state["muted"], {"Mic/Aux": False,
                                                  "Desktop Audio": True})
        self.assertEqual(self.rt.state["filters"]["Mic/Aux"],
                         {"Noise Gate": True, "Compressor": False})

    def test_scene_change_event_updates_state(self):
        self.monitor.tick()
        self.fake.broadcast("CurrentProgramSceneChanged", {"sceneName": "Gameplay"})
        self.assertTrue(wait_for(lambda: self.rt.state["scene"] == "Gameplay"),
                        self.rt.state)

    def test_mute_event_updates_state(self):
        self.monitor.tick()
        self.fake.broadcast("SourceMuteStateChanged",
                            {"sourceName": "Mic/Aux", "sourceMuted": True})
        self.assertTrue(wait_for(
            lambda: self.rt.state["muted"].get("Mic/Aux") is True), self.rt.state)

    def test_filter_event_updates_state(self):
        self.monitor.tick()
        self.fake.broadcast("SourceFilterEnableStateChanged",
                            {"sourceName": "Mic/Aux", "filterName": "Compressor",
                             "filterEnabled": True})
        self.assertTrue(wait_for(
            lambda: self.rt.state["filters"]["Mic/Aux"]["Compressor"] is True),
            self.rt.state)

    def test_snapshot_reads_source_visibility(self):
        self.monitor.tick()
        self.assertEqual(self.rt.state["visible"]["Main"],
                         {"Slides": True, "Camera": False})

    def test_scene_item_event_updates_visibility(self):
        self.monitor.tick()
        self.fake.broadcast("SceneItemEnableStateChanged",
                            {"sceneName": "Main", "sceneItemId": 2,
                             "sceneItemEnabled": True})
        self.assertTrue(wait_for(
            lambda: self.rt.state["visible"]["Main"].get("Camera") is True),
            self.rt.state)

    def test_no_settings_means_offline(self):
        self.monitor.tick()
        self.rt.host = ""
        self.monitor.tick()
        self.assertFalse(self.rt.state["connected"])


class LiveCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.rt = Runtime(os.path.join(self.tmp, "p.json"),
                          PluginManager(lambda: 1, extra_dirs=[]))
        self.deck_id = self.rt.deck()["id"]

    def key(self, index, **spec):
        spec.setdefault("kind", "builtin")
        self.rt.set_key(self.deck_id, 0, [], index, spec)
        return self.rt.key_view(self.rt.deck(self.deck_id)["pages"][0]["keys"][index])

    def view(self, index):
        inst = self.rt.deck(self.deck_id)["pages"][0]["keys"][index]
        return self.rt.key_view(inst)


class TestLiveKeys(LiveCase):
    def test_scene_key_is_active_when_it_is_live(self):
        self.key(0, action="obs.scene.set", settings={"scene": "Slides"})
        self.assertFalse(self.view(0)["active"])
        self.rt.obs_apply({"connected": True, "scene": "Slides"})
        self.assertTrue(self.view(0)["active"])
        self.rt.obs_apply({"scene": "Camera"})
        self.assertFalse(self.view(0)["active"])

    def test_mute_key_shows_source_name_and_state(self):
        view = self.key(1, action="obs.source.mute.toggle",
                        settings={"source": "Mic/Aux"})
        self.assertEqual(view["title"], "Mic/Aux")
        self.rt.obs_apply({"connected": True, "muted": {"Mic/Aux": True}})
        view = self.view(1)
        self.assertTrue(view["muted"])
        self.assertEqual(view["subtitle"], "muted")
        self.rt.obs_apply({"muted": {"Mic/Aux": False}})
        view = self.view(1)
        self.assertFalse(view["muted"])
        self.assertEqual(view["subtitle"], "live")

    def test_filter_key_shows_active(self):
        self.key(2, action="obs.source.filter.toggle",
                 settings={"source": "Mic/Aux", "filter": "Noise Gate"})
        self.rt.obs_apply({"connected": True,
                           "filters": {"Mic/Aux": {"Noise Gate": True}}})
        view = self.view(2)
        self.assertTrue(view["active"])
        self.assertEqual(view["subtitle"], "on")
        self.assertEqual(view["title"], "Noise Gate")
        self.rt.obs_apply({"filters": {"Mic/Aux": {"Noise Gate": False}}})
        self.assertFalse(self.view(2)["active"])

    def test_source_key_shows_shown_or_hidden(self):
        self.key(4, action="obs.source.visibility.toggle",
                 settings={"scene": "Main", "source": "Camera"})
        self.rt.obs_apply({"connected": True, "visible": {"Main": {"Camera": False}}})
        view = self.view(4)
        self.assertEqual(view["title"], "Camera")
        self.assertEqual(view["subtitle"], "hidden")
        self.assertFalse(view["active"])
        self.rt.obs_apply({"visible": {"Main": {"Camera": True}}})
        view = self.view(4)
        self.assertEqual(view["subtitle"], "shown")
        self.assertTrue(view["active"])

    def test_keys_report_whether_obs_is_connected(self):
        self.key(3, action="obs.scene.set", settings={"scene": "Slides"})
        self.assertFalse(self.view(3)["obs_connected"])
        self.rt.obs_apply({"connected": True})
        self.assertTrue(self.view(3)["obs_connected"])


class TestTimers(LiveCase):
    def test_timer_counts_down(self):
        self.key(0, action="obs.scene.timer",
                 settings={"scene": "Slides", "minutes": 2})
        inst = self.rt.deck(self.deck_id)["pages"][0]["keys"][0]
        self.rt.start_timer(inst["id"], 120)
        view = self.view(0)
        self.assertIn("timer", view)
        self.assertGreater(view["timer"]["remaining"], 115)
        self.assertEqual(view["timer"]["total"], 120)
        self.assertGreater(view["timer"]["pct"], 95)

    def test_pressing_again_restarts_the_countdown(self):
        self.key(0, action="obs.scene.timer", settings={"scene": "Slides"})
        inst = self.rt.deck(self.deck_id)["pages"][0]["keys"][0]
        self.rt.start_timer(inst["id"], 60)
        time.sleep(1.2)
        self.assertLess(self.view(0)["timer"]["remaining"], 60)
        self.rt.start_timer(inst["id"], 60)
        self.assertGreater(self.view(0)["timer"]["remaining"], 58)

    def test_timer_pushes_exactly_zero(self):
        """The last state pushed must be 0:00 — not 0.9s left, or the key sticks."""
        self.key(0, action="obs.scene.timer", settings={"scene": "Slides"})
        inst = self.rt.deck(self.deck_id)["pages"][0]["keys"][0]
        self.rt.start_timer(inst["id"], 2)
        seen = []
        deadline = time.time() + 20      # generous: a loaded suite ticks slowly
        while time.time() < deadline:
            view = self.view(0)
            seen.append(view["timer"]["remaining"])
            if view["timer"]["remaining"] == 0.0:
                break
            time.sleep(0.1)
        self.assertEqual(self.view(0)["timer"]["remaining"], 0.0)
        self.assertEqual(self.view(0)["timer"]["pct"], 0.0)
        self.assertTrue(self.rt.timers[inst["id"]].get("done"))

    def test_timer_reaches_zero_and_stays(self):
        self.key(0, action="obs.scene.timer", settings={"scene": "Slides"})
        inst = self.rt.deck(self.deck_id)["pages"][0]["keys"][0]
        self.rt.start_timer(inst["id"], 1)
        self.assertTrue(wait_for(
            lambda: self.view(0)["timer"]["pct"] == 0.0, timeout=5))
        self.assertEqual(self.view(0)["timer"]["remaining"], 0.0)

    def test_plain_keys_have_no_timer(self):
        self.key(1, action="obs.scene.set", settings={"scene": "Slides"})
        self.assertNotIn("timer", self.view(1))

    def test_deleting_a_key_drops_its_timer(self):
        self.key(2, action="obs.scene.timer", settings={"scene": "Slides"})
        inst = self.rt.deck(self.deck_id)["pages"][0]["keys"][2]
        self.rt.start_timer(inst["id"], 30)
        self.assertIn(inst["id"], self.rt.timers)
        self.rt.remove_key(self.deck_id, 0, [], 2)
        self.assertNotIn(inst["id"], self.rt.timers)


class TestTimedActions(LiveCase):
    def setUp(self):
        super().setUp()
        self.fake = FakeOBS(password="", require_auth=False)
        self.addCleanup(close_fake, self.fake)
        self.rt.update_global_settings({"obs": {"host": "127.0.0.1",
                                                "port": self.fake.port}})

    def test_scene_timer_switches_and_starts_countdown(self):
        self.key(0, action="obs.scene.timer",
                 settings={"scene": "Slides", "minutes": 3, "seconds": 30})
        inst = self.rt.deck(self.deck_id)["pages"][0]["keys"][0]
        out = actions.get("obs.scene.timer").run(
            {"scene": "Slides", "minutes": 3, "seconds": 30}, self.rt, inst["id"])
        self.assertEqual(out["flash"], "ok", out)
        self.assertEqual(self.fake.scene, "Slides")
        self.assertIn("3:30", out["log"])
        self.assertEqual(self.rt.timers[inst["id"]]["total"], 210)
        self.assertEqual(self.view(0)["timer"]["total"], 210)

    def test_filter_timer_toggles_and_starts_countdown(self):
        self.key(1, action="obs.source.filter.timer",
                 settings={"source": "Mic/Aux", "filter": "Compressor",
                           "minutes": 1, "seconds": 15})
        inst = self.rt.deck(self.deck_id)["pages"][0]["keys"][1]
        settings = {"source": "Mic/Aux", "filter": "Compressor",
                    "minutes": 1, "seconds": 15}
        out = actions.get("obs.source.filter.timer").run(settings, self.rt, inst["id"])
        self.assertEqual(out["flash"], "ok", out)
        self.assertEqual(self.fake.filters["Mic/Aux"]["Compressor"], True)
        self.assertEqual(self.rt.timers[inst["id"]]["total"], 75)
        # second press toggles back off and restarts the clock
        time.sleep(1.1)
        actions.get("obs.source.filter.timer").run(settings, self.rt, inst["id"])
        self.assertEqual(self.fake.filters["Mic/Aux"]["Compressor"], False)
        self.assertGreater(self.view(1)["timer"]["remaining"], 73)

    def test_filter_toggle_falls_back_to_asking_obs(self):
        self.key(2, action="obs.source.filter.toggle",
                 settings={"source": "Desktop Audio", "filter": "Limiter"})
        out = actions.get("obs.source.filter.toggle").run(
            {"source": "Desktop Audio", "filter": "Limiter"}, self.rt, "k")
        self.assertEqual(out["flash"], "ok", out)
        self.assertEqual(self.fake.filters["Desktop Audio"]["Limiter"], True)
        self.assertEqual(out["log"], "OBS filter Limiter on")

    def test_mute_action_reports_the_new_state(self):
        out = actions.get("obs.source.mute.toggle").run(
            {"source": "Mic/Aux"}, self.rt, "k")
        self.assertEqual(out["flash"], "ok", out)
        self.assertIn("muted", out["log"])
        self.assertTrue(self.rt.obs_state()["muted"]["Mic/Aux"])

    def test_source_timer_toggles_visibility_and_counts_down(self):
        self.key(3, action="obs.source.visibility.timer",
                 settings={"scene": "Main", "source": "Camera",
                           "minutes": 0, "seconds": 45})
        inst = self.rt.deck(self.deck_id)["pages"][0]["keys"][3]
        out = actions.get("obs.source.visibility.timer").run(
            {"scene": "Main", "source": "Camera", "minutes": 0, "seconds": 45},
            self.rt, inst["id"])
        self.assertEqual(out["flash"], "ok", out)
        self.assertIn("0:45", out["log"])
        self.assertEqual(self.fake.items["Main"]["Camera"][1], True)   # hidden -> shown
        self.assertEqual(self.rt.timers[inst["id"]]["total"], 45)
        # the key immediately reflects it
        view = self.view(3)
        self.assertEqual(view["subtitle"], "shown")

        # pressing again hides it and restarts the clock
        time.sleep(1.1)
        actions.get("obs.source.visibility.timer").run(
            {"scene": "Main", "source": "Camera", "minutes": 0, "seconds": 45},
            self.rt, inst["id"])
        self.assertEqual(self.fake.items["Main"]["Camera"][1], False)
        self.assertGreater(self.view(3)["timer"]["remaining"], 43)

    def test_source_toggle_uses_set_scene_item_enabled(self):
        out = actions.get("obs.source.visibility.toggle").run(
            {"scene": "Main", "source": "Slides"}, self.rt, "k")
        self.assertEqual(out["flash"], "ok", out)
        self.assertEqual(self.fake.scene_item_sets[-1], ("Main", 1, False))
        self.assertEqual(self.fake.items["Main"]["Slides"][1], False)
        self.assertIn("hidden", out["log"])

    def test_unknown_source_says_so_instead_of_failing_silently(self):
        out = actions.get("obs.source.visibility.toggle").run(
            {"scene": "Main", "source": "NoSuchSource"}, self.rt, "k")
        self.assertEqual(out["flash"], "alert")
        self.assertIn("no source", out["log"])
        self.assertIn("NoSuchSource", out["log"])

    def test_scene_timer_can_go_back_to_the_previous_scene(self):
        self.fake.scene = "Camera"          # what's live before the press
        self.rt.obs_apply({"connected": True, "scene": "Camera"})
        self.key(0, action="obs.scene.timer",
                 settings={"scene": "Slides", "minutes": 0, "seconds": 1,
                           "then": "previous"})
        inst = self.rt.deck(self.deck_id)["pages"][0]["keys"][0]
        out = actions.get("obs.scene.timer").run(
            {"scene": "Slides", "minutes": 0, "seconds": 1, "then": "previous"},
            self.rt, inst["id"])
        self.assertEqual(out["flash"], "ok", out)
        self.assertIn("back to Camera", out["log"])
        self.assertEqual(self.fake.scene, "Slides")
        self.assertTrue(wait_for(lambda: self.fake.scene == "Camera", timeout=5),
                        self.fake.scene)
        self.assertEqual(self.rt.obs_state()["scene"], "Camera")

    def test_scene_timer_can_switch_to_another_scene(self):
        self.key(0, action="obs.scene.timer",
                 settings={"scene": "Slides", "minutes": 0, "seconds": 1,
                           "then": "another", "then_scene": "Gameplay"})
        inst = self.rt.deck(self.deck_id)["pages"][0]["keys"][0]
        actions.get("obs.scene.timer").run(
            {"scene": "Slides", "minutes": 0, "seconds": 1, "then": "another",
             "then_scene": "Gameplay"}, self.rt, inst["id"])
        self.assertEqual(self.fake.scene, "Slides")
        self.assertTrue(wait_for(lambda: self.fake.scene == "Gameplay", timeout=5),
                        self.fake.scene)

    def test_scene_timer_leaves_the_scene_alone_by_default(self):
        self.key(0, action="obs.scene.timer",
                 settings={"scene": "Slides", "minutes": 0, "seconds": 1})
        inst = self.rt.deck(self.deck_id)["pages"][0]["keys"][0]
        actions.get("obs.scene.timer").run(
            {"scene": "Slides", "minutes": 0, "seconds": 1}, self.rt, inst["id"])
        time.sleep(2.2)
        self.assertEqual(self.fake.scene, "Slides")
        self.assertIsNone(self.rt.timers[inst["id"]].get("on_end"))

    def test_restarting_keeps_the_original_previous_scene(self):
        self.fake.scene = "Camera"
        self.rt.obs_apply({"connected": True, "scene": "Camera"})
        self.key(0, action="obs.scene.timer",
                 settings={"scene": "Slides", "minutes": 0, "seconds": 30,
                           "then": "previous"})
        inst = self.rt.deck(self.deck_id)["pages"][0]["keys"][0]
        settings = {"scene": "Slides", "minutes": 0, "seconds": 30,
                    "then": "previous"}
        actions.get("obs.scene.timer").run(settings, self.rt, inst["id"])
        # second press happens while Slides is live; "previous" must stay Camera
        actions.get("obs.scene.timer").run(settings, self.rt, inst["id"])
        self.assertEqual(self.rt.timers[inst["id"]]["previous"], "Camera")

    def test_source_timer_hides_the_source_again_when_it_ends(self):
        self.key(0, action="obs.source.visibility.timer",
                 settings={"scene": "Main", "source": "Camera",
                           "minutes": 0, "seconds": 1, "then": "revert"})
        inst = self.rt.deck(self.deck_id)["pages"][0]["keys"][0]
        settings = {"scene": "Main", "source": "Camera", "minutes": 0,
                    "seconds": 1, "then": "revert"}
        self.assertEqual(self.fake.items["Main"]["Camera"][1], False)
        out = actions.get("obs.source.visibility.timer").run(settings, self.rt,
                                                             inst["id"])
        self.assertEqual(out["flash"], "ok", out)
        self.assertIn("back to hidden", out["log"])
        self.assertEqual(self.fake.items["Main"]["Camera"][1], True)   # shown now
        self.assertTrue(wait_for(
            lambda: self.fake.items["Main"]["Camera"][1] is False, timeout=6),
            self.fake.items["Main"])
        self.assertEqual(self.view(0)["subtitle"], "hidden")

    def test_source_timer_can_be_left_alone(self):
        self.key(0, action="obs.source.visibility.timer",
                 settings={"scene": "Main", "source": "Camera",
                           "minutes": 0, "seconds": 1, "then": "nothing"})
        inst = self.rt.deck(self.deck_id)["pages"][0]["keys"][0]
        actions.get("obs.source.visibility.timer").run(
            {"scene": "Main", "source": "Camera", "minutes": 0, "seconds": 1,
             "then": "nothing"}, self.rt, inst["id"])
        self.assertEqual(self.fake.items["Main"]["Camera"][1], True)
        time.sleep(2.2)
        self.assertEqual(self.fake.items["Main"]["Camera"][1], True)
        self.assertIsNone(self.rt.timers[inst["id"]].get("on_end"))

    def test_filter_timer_can_revert(self):
        self.key(1, action="obs.source.filter.timer",
                 settings={"source": "Mic/Aux", "filter": "Noise Gate",
                           "minutes": 0, "seconds": 1, "then": "revert"})
        inst = self.rt.deck(self.deck_id)["pages"][0]["keys"][1]
        self.assertEqual(self.fake.filters["Mic/Aux"]["Noise Gate"], True)
        actions.get("obs.source.filter.timer").run(
            {"source": "Mic/Aux", "filter": "Noise Gate", "minutes": 0,
             "seconds": 1, "then": "revert"}, self.rt, inst["id"])
        self.assertEqual(self.fake.filters["Mic/Aux"]["Noise Gate"], False)
        self.assertTrue(wait_for(
            lambda: self.fake.filters["Mic/Aux"]["Noise Gate"] is True,
            timeout=6), self.fake.filters["Mic/Aux"])

    def test_missing_inputs_are_refused(self):
        out = actions.get("obs.source.filter.toggle").run(
            {"source": "", "filter": ""}, self.rt, "k")
        self.assertEqual(out["flash"], "alert")
        self.assertIn("pick a source", out["log"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
