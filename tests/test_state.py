import json
import os
import tempfile
import unittest
from pathlib import Path

from usb_agent_light.core import AlertService
from usb_agent_light.light import LightError
from usb_agent_light.state import StateStore, aggregate_level


class FakeLight:
    records = []
    fail = False

    def __init__(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return None

    def set_state(self, state):
        if FakeLight.fail:
            raise LightError("模拟灯故障")
        FakeLight.records.append(state)


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.now = [1000.0]
        # 显式关闭免打扰：这组用例验证的是多会话规则，不应随运行时刻变化。
        self.config = Path(self.tmp.name) / "config.json"
        self.config.write_text(
            json.dumps({"dnd": {"enabled": False, "start": "23:00", "end": "07:00"}}),
            encoding="utf-8",
        )
        self.store = StateStore(Path(self.tmp.name), clock=lambda: self.now[0])
        self.service = AlertService(
            self.store, light_factory=FakeLight, config_path=self.config
        )
        FakeLight.records = []
        FakeLight.fail = False

    def tearDown(self):
        self.tmp.cleanup()

    def test_priority_and_clear_only_own_session(self):
        self.service.apply_event("claude-code", "a", "red")
        self.service.apply_event("claude-code", "b", "yellow")
        self.service.apply_event("claude-code", "c", "green")
        self.assertEqual(FakeLight.records[-1], "red")

        self.service.apply_event("claude-code", "a", "off")
        self.assertEqual(FakeLight.records[-1], "yellow")

        self.service.apply_event("claude-code", "b", "off")
        self.assertEqual(FakeLight.records[-1], "green")

        self.service.apply_event("claude-code", "c", "off")
        self.assertEqual(FakeLight.records[-1], "off")

    def test_expiry_falls_back_to_lower_priority(self):
        self.service.apply_event("claude-code", "red", "red", ttl=10)
        self.service.apply_event("claude-code", "green", "green", ttl=100)
        self.now[0] += 11
        self.assertEqual(self.service.status()["aggregate"], "green")
        self.now[0] += 100
        self.assertEqual(self.service.status()["aggregate"], "off")

    def test_hardware_failure_does_not_raise(self):
        FakeLight.fail = True
        result = self.service.apply_event("claude-code", "a", "red")
        self.assertFalse(result["hardware_ok"])
        self.assertEqual(result["aggregate"], "red")
        status = self.service.status()
        self.assertEqual(status["aggregate"], "red")
        self.assertIsNotNone(status["last_error"])

    def test_tool_completion_clears_only_matching_label(self):
        self.service.apply_event("claude-code", "a", "red", label="Bash")
        self.service.apply_event(
            "claude-code", "a", "off", expected_label="Edit"
        )
        self.assertEqual(self.service.status()["aggregate"], "red")
        self.service.apply_event(
            "claude-code", "a", "off", expected_label="Bash"
        )
        self.assertEqual(self.service.status()["aggregate"], "off")

    def test_notification_preserves_existing_tool_label(self):
        self.service.apply_event("claude-code", "a", "red", label="Bash")
        self.service.apply_event("claude-code", "a", "red", label=None)
        item = next(iter(self.store.read()["items"].values()))
        self.assertEqual(item["label"], "Bash")

    def test_redundant_off_does_not_touch_hardware(self):
        self.service.apply_event("claude-code", "a", "off")
        self.assertEqual(FakeLight.records, [])

    def test_clear_all(self):
        self.service.apply_event("claude-code", "a", "red")
        self.service.apply_event("deepseek", "b", "yellow")
        self.service.clear_all()
        self.assertEqual(self.service.status()["aggregate"], "off")
        self.assertEqual(FakeLight.records[-1], "off")

    def test_aggregate_level(self):
        items = {
            "x": {"level": "green"},
            "y": {"level": "yellow"},
            "z": {"level": "red"},
        }
        self.assertEqual(aggregate_level(items, now=0), "red")


class StoreTests(unittest.TestCase):
    def test_state_file_permissions_and_corrupt_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp))
            with store.locked():
                state = store.load_locked()
                state["revision"] = 1
                store.save_locked(state)
            mode = os.stat(store.state_path).st_mode & 0o777
            self.assertEqual(mode, 0o600)
            store.state_path.write_text("not-json", encoding="utf-8")
            recovered = store.read()
            self.assertEqual(recovered["items"], {})

    def test_settings_lock_is_separate_file_with_0600(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp))
            with store.settings_locked():
                self.assertTrue(store.settings_lock_path.exists())
            mode = os.stat(store.settings_lock_path).st_mode & 0o777
            self.assertEqual(mode, 0o600)
            self.assertNotEqual(store.settings_lock_path, store.lock_path)

    def test_old_state_file_without_new_fields_gets_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp))
            store.directory.mkdir(parents=True, exist_ok=True)
            store.state_path.write_text(
                json.dumps({"version": 1, "revision": 3, "items": {}}), encoding="utf-8"
            )
            state = store.read()
            self.assertIsNone(state["dnd_off_at"])
            self.assertIsNone(state["hw_fail"])


if __name__ == "__main__":
    unittest.main()
