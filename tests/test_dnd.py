"""夜间免打扰在状态中心里的行为。"""

import json
import tempfile
import time
import unittest
from pathlib import Path

from usb_agent_light.core import AlertService
from usb_agent_light.light import LightError
from usb_agent_light.state import StateStore

NIGHT = {"dnd": {"enabled": True, "start": "23:00", "end": "07:00"}}


def at(text: str) -> float:
    """把本地时间 HH:MM 换成固定日期（2026-12-14）的时间戳。"""
    return time.mktime(time.strptime(f"2026-12-14 {text}", "%Y-%m-%d %H:%M"))


class FakeLight:
    records = []
    fail = False

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return None

    def set_state(self, state):
        if FakeLight.fail:
            raise LightError("模拟灯故障")
        FakeLight.records.append(state)


class DndServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.now = [at("22:00")]
        self.config = base / "config.json"
        self.store = StateStore(base / "state", clock=lambda: self.now[0])
        self.service = AlertService(
            self.store, light_factory=FakeLight, config_path=self.config
        )
        FakeLight.records = []
        FakeLight.fail = False

    def write_config(self, **dnd):
        self.config.write_text(
            json.dumps({"dnd": {**NIGHT["dnd"], **dnd}}), encoding="utf-8"
        )

    def jump(self, text: str) -> None:
        """把时钟拨到当天的 HH:MM；若早于当前时刻则进入第二天。"""
        target = at(text)
        if target <= self.now[0]:
            target += 24 * 3600
        self.now[0] = target

    # —— 没有配置文件时，默认就是 23:00–07:00 免打扰 ——

    def test_default_without_config_file_is_quiet_at_night(self):
        self.jump("23:30")
        result = self.service.apply_event("claude-code", "a", "red")
        # 窗口内第一条事件无条件灭一次灯，覆盖「灯状态未知/被手动点亮」。
        self.assertEqual(FakeLight.records, ["off"])
        self.assertEqual(result["aggregate"], "red")
        self.assertEqual(result["effective_level"], "off")
        self.assertTrue(result["dnd_active"])
        status = self.service.status()
        self.assertEqual(status["items"][0]["level"], "red")
        self.assertTrue(status["dnd"]["active"])
        self.assertEqual(status["effective_level"], "off")
        self.assertEqual(status["applied"]["level"], "off")

    def test_default_without_config_file_is_normal_in_daytime(self):
        self.service.apply_event("claude-code", "a", "red")
        self.assertEqual(FakeLight.records, ["red"])

    # —— 时段内：只关一次灯，之后不重复写串口 ——

    def test_first_event_in_window_turns_off_lit_lamp_once(self):
        self.jump("22:59")
        self.service.apply_event("claude-code", "a", "red", ttl=30)  # 22:59:30 过期
        self.assertEqual(FakeLight.records, ["red"])
        self.jump("23:30")
        self.service.apply_event("claude-code", "b", "yellow")
        self.service.apply_event("claude-code", "c", "green")
        self.service.apply_event("claude-code", "b", "off")
        self.assertEqual(FakeLight.records, ["red", "off"])
        status = self.service.status()
        self.assertEqual(status["aggregate"], "green")
        self.assertEqual(status["applied"], {"level": "off", "at": at("23:30")})

    def test_window_still_records_priority_and_expiry(self):
        self.jump("23:30")
        self.service.apply_event("claude-code", "a", "red", ttl=60)
        self.service.apply_event("claude-code", "b", "yellow", ttl=6000)
        self.assertEqual(self.service.status()["aggregate"], "red")
        self.jump("23:31")
        self.assertEqual(self.service.status()["aggregate"], "yellow")
        # 只有窗口内第一条事件灭了一次灯，第二条事件不再碰串口。
        self.assertEqual(FakeLight.records, ["off"])

    def test_hardware_failure_in_window_is_recorded_not_raised(self):
        self.service.apply_event("claude-code", "a", "red")
        FakeLight.fail = True
        self.jump("23:30")
        result = self.service.apply_event("claude-code", "b", "green")
        self.assertFalse(result["hardware_ok"])
        self.assertEqual(self.service.status()["applied"]["level"], "red")
        self.assertIsNotNone(self.service.status()["last_error"])

    # —— 时段结束后的下一条事件恢复点亮 ——

    def test_event_after_window_lights_lamp_again(self):
        self.jump("23:30")
        self.service.apply_event("claude-code", "a", "red")
        self.jump("07:30")
        self.service.apply_event("claude-code", "b", "green")
        self.assertEqual(FakeLight.records, ["off", "green"])
        self.assertEqual(self.service.status()["applied"]["level"], "green")

    def test_event_after_window_shows_still_live_reminder(self):
        self.jump("06:50")
        self.service.apply_event("claude-code", "a", "red", ttl=7200)
        self.jump("07:10")
        # 本身是灭灯事件，但红灯仍在有效期内，灯要切到红灯。
        self.service.apply_event("claude-code", "b", "off")
        self.assertEqual(FakeLight.records, ["off", "red"])

    def test_disabled_window_never_suppresses(self):
        self.write_config(enabled=False)
        self.jump("23:30")
        self.service.apply_event("claude-code", "a", "red")
        self.assertEqual(FakeLight.records, ["red"])

    def test_clear_all_in_window_keeps_lamp_off(self):
        self.service.apply_event("claude-code", "a", "red")
        self.jump("23:30")
        self.service.clear_all()
        self.assertEqual(FakeLight.records, ["red", "off"])
        self.assertEqual(self.service.status()["items"], [])

    # —— sync：定时任务与手动恢复用 ——

    def test_sync_at_window_start_turns_off_lit_lamp(self):
        self.service.apply_event("claude-code", "a", "red")
        self.jump("23:00")
        result = self.service.sync()
        self.assertEqual(FakeLight.records, ["red", "off"])
        self.assertTrue(result["dnd_active"])
        self.assertEqual(result["effective_level"], "off")
        self.assertEqual(result["dnd"]["start"], "23:00")
        self.assertIsNone(result["config_warning"])

    def test_sync_inside_window_writes_off_again(self):
        # 定时任务总是写一次，补跑时重复灭灯是幂等的。
        self.jump("23:02")
        self.service.sync()
        self.service.sync()
        self.assertEqual(FakeLight.records, ["off", "off"])

    def test_sync_after_window_restores_live_reminder(self):
        self.jump("05:30")
        self.service.apply_event("claude-code", "a", "red", ttl=7200)  # 07:30 过期
        self.assertEqual(FakeLight.records, ["off"])
        self.jump("07:00")
        result = self.service.sync()
        self.assertEqual(FakeLight.records, ["off", "red"])
        self.assertFalse(result["dnd_active"])
        self.assertEqual(result["effective_level"], "red")

    def test_sync_after_window_prunes_expired_and_stays_off(self):
        self.jump("23:30")
        self.service.apply_event("claude-code", "a", "red")  # 默认 2 小时，01:30 过期
        self.jump("07:00")
        result = self.service.sync()
        self.assertEqual(FakeLight.records, ["off", "off"])
        self.assertEqual(result["aggregate"], "off")
        self.assertEqual(self.service.status()["items"], [])

    def test_sync_outside_window_reasserts_current_state(self):
        self.service.apply_event("claude-code", "a", "green")  # 22:10 过期
        self.jump("22:05")
        self.service.sync()
        self.assertEqual(FakeLight.records[-1], "green")
        self.jump("22:11")
        self.service.sync()
        self.assertEqual(FakeLight.records[-1], "off")

    def test_sync_records_hardware_failure_without_raising(self):
        self.service.apply_event("claude-code", "a", "red")
        FakeLight.fail = True
        self.jump("23:00")
        result = self.service.sync()
        self.assertFalse(result["hardware_ok"])
        self.assertEqual(self.service.status()["applied"]["level"], "red")
        self.assertIsNotNone(self.service.status()["last_error"])

    def test_sync_follows_config_changes_at_runtime(self):
        self.jump("22:30")
        self.service.apply_event("claude-code", "a", "red")
        self.write_config(start="22:00")
        result = self.service.sync()
        self.assertTrue(result["dnd_active"])
        self.assertEqual(FakeLight.records, ["red", "off"])

    # —— 窗口无条件灭灯 + 硬件失败冷却（2026-12-14 审查修复） ——

    def test_first_event_after_manual_set_still_turns_lamp_off(self):
        # 免打扰开始前被手动 set 点亮的灯，状态里 applied=off，窗口首条事件仍要灭它。
        self.service.apply_event("claude-code", "a", "red")
        self.jump("23:30")
        FakeLight.records = []
        self.service.apply_event("claude-code", "b", "green")
        self.assertEqual(FakeLight.records, ["off"])

    def test_each_new_window_turns_off_once_again(self):
        self.jump("23:30")
        self.service.apply_event("claude-code", "a", "red")
        self.assertEqual(FakeLight.records, ["off"])
        self.jump("07:30")
        self.service.apply_event("claude-code", "a", "off")
        # 第二天晚上又被手动点亮（模拟状态里记录的是别的灯态）。
        self.service.apply_event("claude-code", "a", "green")
        self.assertEqual(FakeLight.records, ["off", "green"])
        self.jump("23:10")
        self.service.apply_event("claude-code", "b", "red")
        self.assertEqual(FakeLight.records, ["off", "green", "off"])

    def test_failed_off_in_window_cools_down_then_retries(self):
        self.jump("23:30")
        FakeLight.fail = True
        first = self.service.apply_event("claude-code", "a", "red")
        self.assertFalse(first["hardware_ok"])
        state = self.service.status()
        self.assertIsNotNone(state["last_error"])
        self.assertEqual(len(FakeLight.records), 0)
        # 30 秒冷却内：后续 hook 不再立刻重试占串口。
        self.now[0] += 10
        second = self.service.apply_event("claude-code", "b", "yellow")
        self.assertTrue(second["hardware_ok"])
        self.assertEqual(FakeLight.records, [])
        # 冷却结束后：再次尝试灭灯；成功后本窗口不再重复写。
        self.now[0] += 21
        FakeLight.fail = False
        third = self.service.apply_event("claude-code", "c", "green")
        self.assertTrue(third["hardware_ok"])
        self.assertEqual(FakeLight.records, ["off"])
        fourth = self.service.apply_event("claude-code", "d", "yellow")
        self.assertTrue(fourth["hardware_ok"])
        self.assertEqual(FakeLight.records, ["off"])

    def test_failed_off_cools_down_only_for_same_target(self):
        # 白天红灯写失败后，切到别的灯态（如聚合变化）不受同一冷却阻碍。
        FakeLight.fail = True
        self.service.apply_event("claude-code", "a", "red")
        FakeLight.fail = False
        self.now[0] += 5
        FakeLight.records = []
        result = self.service.apply_event("claude-code", "b", "yellow")
        # 聚合仍是红（红优先），目标相同仍冷却；清掉红后目标变黄才写。
        self.assertEqual(result["effective_level"], "red")
        self.assertEqual(FakeLight.records, [])
        result = self.service.apply_event("claude-code", "a", "off")
        self.assertEqual(result["effective_level"], "yellow")
        self.assertEqual(FakeLight.records, ["yellow"])

    def test_cooldown_expires_and_sync_ignores_cooldown(self):
        self.jump("23:30")
        FakeLight.fail = True
        self.service.apply_event("claude-code", "a", "red")
        FakeLight.fail = False
        result = self.service.sync()
        self.assertTrue(result["hardware_ok"])
        self.assertEqual(FakeLight.records, ["off"])

    def test_clear_all_reports_hardware_failure(self):
        self.service.apply_event("claude-code", "a", "red")
        FakeLight.fail = True
        result = self.service.clear_all()
        self.assertFalse(result["hardware_ok"])
        self.assertIn("模拟灯故障", result["hardware_error"])
        self.assertEqual(self.service.status()["items"], [])
        self.assertEqual(self.service.status()["applied"]["level"], "red")

    def test_clear_all_writes_off_even_when_applied_already_off(self):
        result = self.service.clear_all()
        self.assertTrue(result["hardware_ok"])
        self.assertEqual(FakeLight.records, ["off"])

    # —— 配置损坏时的提示 ——

    def test_status_and_sync_surface_config_warning(self):
        self.config.write_text("{broken", encoding="utf-8")
        status = self.service.status()
        self.assertIn("读不出来", status["config_warning"])
        self.assertEqual(status["dnd"]["start"], "23:00")
        self.jump("23:30")
        self.assertIn("读不出来", self.service.sync()["config_warning"])


if __name__ == "__main__":
    unittest.main()
