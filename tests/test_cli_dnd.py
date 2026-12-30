"""命令行：dnd / sync / timer 以及免打扰时段内对 set、test 的拦截。

所有路径都指向临时目录，灯和 launchctl 都是假的，不碰真实硬件与定时任务。
"""

import contextlib
import io
import json
import os
import subprocess
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

from usb_agent_light.cli import main
from usb_agent_light.config import normalize_config
from usb_agent_light.core import AlertService
from usb_agent_light.light import LightError
from usb_agent_light.state import StateStore, default_state_dir
from usb_agent_light.timer import LABEL, plist_path


class FakeLight:
    records = []
    fail = False

    def __init__(self, port=None, **kwargs):
        self.port = port or "/dev/fake"

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return None

    def set_state(self, state):
        if FakeLight.fail:
            raise LightError("模拟灯故障")
        FakeLight.records.append(state)

    def test_sequence(self, duration=3.0):
        for state in ("red", "yellow", "green"):
            self.set_state(state)
            yield state
        self.set_state("off")


class ExplodingLight:
    def __init__(self, *args, **kwargs):
        raise AssertionError("免打扰时段内不应该碰灯")


class FakeRunner:
    def __init__(self, bootstrap_rc=0):
        self.calls = []
        self.bootstrap_rc = bootstrap_rc
        self.loaded = False

    def __call__(self, command):
        self.calls.append(command)
        action = command[1]
        if action == "bootstrap":
            code = self.bootstrap_rc
            self.loaded = code == 0
        elif action == "print":
            code = 0 if self.loaded else 113
        else:
            code = 113
            self.loaded = False
        return subprocess.CompletedProcess(command, code, "", "" if code == 0 else "failed")


def window_around_now(hours: int = 2) -> tuple[str, str]:
    """返回一个一定包含「此刻」的免打扰时段，保证用例与运行时刻无关。"""
    local = time.localtime()
    current = local.tm_hour * 60 + local.tm_min
    start = (current - hours * 60) % 1440
    end = (current + hours * 60) % 1440
    fmt = lambda m: f"{m // 60:02d}:{m % 60:02d}"  # noqa: E731
    return fmt(start), fmt(end)


class CliTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.config = base / "config.json"
        self.timer_directory = base / "LaunchAgents"
        self.state_dir = base / "state"
        for name, value in (
            ("USB_AGENT_LIGHT_STATE_DIR", str(self.state_dir)),
            ("USB_AGENT_LIGHT_CONFIG", str(self.config)),
        ):
            old = os.environ.get(name)
            os.environ[name] = value
            self.addCleanup(self._restore_env, name, old)
        FakeLight.records = []
        FakeLight.fail = False
        start, end = window_around_now()
        self.write_config(enabled=True, start=start, end=end)
        self.service = AlertService(
            StateStore(self.state_dir), light_factory=FakeLight, config_path=self.config
        )

    @staticmethod
    def _restore_env(name, value):
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value

    def write_config(self, **dnd):
        data = normalize_config({"dnd": dnd})
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_text(json.dumps(data), encoding="utf-8")

    def read_config(self) -> dict:
        return json.loads(self.config.read_text(encoding="utf-8"))["dnd"]

    def run_cli(self, argv, light_factory=FakeLight, runner=None, service="default"):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = main(
                argv,
                service=self.service if service == "default" else service,
                light_factory=light_factory,
                runner=runner if runner is not None else FakeRunner(),
                timer_directory=self.timer_directory,
            )
        return rc, out.getvalue(), err.getvalue()

    def state_dir_is_isolated(self):
        return default_state_dir() == self.state_dir


class SetAndTestGatingTests(CliTestCase):
    def test_set_is_refused_inside_window_without_touching_light(self):
        rc, out, err = self.run_cli(["set", "red"], light_factory=ExplodingLight)
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        self.assertIn("免打扰时段", err)
        self.assertIn("--force", err)
        self.assertIn("usb-agent-light dnd off", err)

    def test_set_force_bypasses_window(self):
        rc, out, err = self.run_cli(["set", "red", "--force"])
        self.assertEqual(rc, 0)
        self.assertEqual(FakeLight.records, ["red"])
        self.assertIn("已设置：红灯快闪", out)
        self.assertIn("不会自动关", out)

    def test_set_force_outside_window_has_no_reminder(self):
        self.write_config(enabled=False)
        rc, out, err = self.run_cli(["set", "red", "--force"])
        self.assertEqual(rc, 0)
        self.assertNotIn("不会自动关", out)

    def test_set_off_is_always_allowed(self):
        rc, out, err = self.run_cli(["set", "off"])
        self.assertEqual(rc, 0)
        self.assertEqual(FakeLight.records, ["off"])

    def test_test_is_refused_inside_window(self):
        rc, out, err = self.run_cli(["test"], light_factory=ExplodingLight)
        self.assertEqual(rc, 2)
        self.assertIn("不执行灯语测试", err)

    def test_test_force_runs(self):
        rc, out, err = self.run_cli(["test", "--duration", "0.1", "--force"])
        self.assertEqual(rc, 0)
        self.assertEqual(FakeLight.records, ["red", "yellow", "green", "off"])

    def test_set_allowed_when_window_disabled_or_far_away(self):
        self.write_config(enabled=False, start="23:00", end="07:00")
        rc, _, _ = self.run_cli(["set", "yellow"])
        self.assertEqual((rc, FakeLight.records), (0, ["yellow"]))
        FakeLight.records = []
        self.write_config(enabled=True, start="23:00", end="07:00")
        rc, _, _ = self.run_cli(["set", "green"])
        # 只有在真实的 23:00–07:00 之间运行时才会被拦；两种结果都算通过。
        self.assertIn(rc, (0, 2))
        self.assertIn(FakeLight.records, ([], ["green"]))


class EventAndStatusTests(CliTestCase):
    def test_event_inside_window_reports_suppression(self):
        rc, out, err = self.run_cli(
            ["event", "--source", "deepseek", "--session", "s1", "--level", "red"]
        )
        self.assertEqual(rc, 0)
        self.assertIn("当前聚合 红灯快闪", out)
        self.assertIn("免打扰生效中", out)
        # 窗口内第一条事件无条件灭一次灯。
        self.assertEqual(FakeLight.records, ["off"])

    def test_sync_inside_window_prints_timestamped_line(self):
        rc, out, err = self.run_cli(["sync"])
        self.assertEqual(rc, 0)
        self.assertEqual(out.count("\n"), 1)
        self.assertIn("同步：免打扰生效中", out)
        self.assertIn(time.strftime("%Y-%m-%d"), out)
        self.assertEqual(FakeLight.records, ["off"])

    def test_sync_reports_hardware_failure_with_nonzero_exit(self):
        FakeLight.fail = True
        rc, out, err = self.run_cli(["sync"])
        self.assertEqual(rc, 1)
        self.assertIn("同步：", out)
        self.assertIn("警告：灯未输出", err)

    def test_sync_outside_window_restores_live_reminder(self):
        self.write_config(enabled=False)
        self.service.apply_event("claude-code", "a", "red")
        FakeLight.records = []
        rc, out, err = self.run_cli(["sync"])
        self.assertEqual(rc, 0)
        self.assertIn("恢复显示：红灯快闪", out)
        self.assertEqual(FakeLight.records, ["red"])

    def test_status_text_includes_dnd_and_timer_lines(self):
        rc, out, err = self.run_cli(["status"])
        self.assertEqual(rc, 0)
        self.assertIn("免打扰中，灯不亮", out)
        self.assertIn("免打扰：已开启", out)
        self.assertIn("现在生效中，灯保持熄灭", out)
        self.assertIn("定时任务：未安装", out)

    def test_status_json_includes_dnd_and_timer(self):
        rc, out, err = self.run_cli(["status", "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertTrue(data["dnd"]["enabled"])
        self.assertTrue(data["dnd"]["active"])
        self.assertEqual(data["effective_level"], "off")
        self.assertEqual(data["config_path"], str(self.config))
        self.assertEqual(data["timer"]["label"], LABEL)
        self.assertFalse(data["timer"]["plist_exists"])

    def test_status_surfaces_corrupt_config(self):
        self.config.write_text("{broken", encoding="utf-8")
        rc, out, err = self.run_cli(["status"])
        self.assertEqual(rc, 0)
        self.assertIn("配置提醒：配置文件读不出来", out)
        self.assertIn("暂按默认值", out)


class DndCommandTests(CliTestCase):
    def test_show(self):
        rc, out, err = self.run_cli(["dnd"])
        self.assertEqual(rc, 0)
        self.assertIn("夜间免打扰：已开启", out)
        self.assertIn("现在生效中", out)
        self.assertIn(f"配置文件：{self.config}", out)
        self.assertIn("定时任务：未安装", out)

    def test_set_range_with_chinese_separators(self):
        rc, out, err = self.run_cli(["dnd", "22:30 至 6:30"])
        self.assertEqual(rc, 0)
        self.assertEqual(
            self.read_config(), {"enabled": True, "start": "22:30", "end": "06:30"}
        )
        self.assertIn("已开启夜间免打扰：22:30-06:30", out)
        # 改完立刻让灯与新设置一致。
        self.assertEqual(len(FakeLight.records), 1)

    def test_off_and_on_toggle(self):
        rc, out, err = self.run_cli(["dnd", "off"])
        self.assertEqual(rc, 0)
        self.assertFalse(self.read_config()["enabled"])
        self.assertIn("已关闭夜间免打扰", out)
        rc, out, err = self.run_cli(["dnd", "on"])
        self.assertEqual(rc, 0)
        self.assertTrue(self.read_config()["enabled"])
        self.assertIn("已开启夜间免打扰", out)

    def test_invalid_range_is_rejected_and_config_untouched(self):
        before = self.config.read_text(encoding="utf-8")
        rc, out, err = self.run_cli(["dnd", "25:00-07:00"])
        self.assertEqual(rc, 2)
        self.assertIn("错误：", err)
        self.assertEqual(self.config.read_text(encoding="utf-8"), before)

    def test_hint_when_timer_missing(self):
        rc, out, err = self.run_cli(["dnd", "on"])
        self.assertEqual(rc, 0)
        self.assertIn("还没安装定时任务", out)
        self.assertIn("bin/usb-agent-light timer install", out)

    def test_change_reinstalls_existing_timer(self):
        runner = FakeRunner()
        rc, out, err = self.run_cli(["timer", "install"], runner=runner)
        self.assertEqual(rc, 0)
        self.assertTrue(plist_path(self.timer_directory).exists())
        runner.calls = []
        rc, out, err = self.run_cli(["dnd", "22:00-08:00"], runner=runner)
        self.assertEqual(rc, 0)
        self.assertEqual(
            [c[1] for c in runner.calls], ["print", "bootout", "bootstrap"]
        )
        self.assertIn("定时任务已同步更新：每天 22:00、22:02、08:00", out)

    def test_timer_update_failure_keeps_saved_setting_and_warns(self):
        runner = FakeRunner()
        self.run_cli(["timer", "install"], runner=runner)
        runner.bootstrap_rc = 5
        rc, out, err = self.run_cli(["dnd", "22:00-08:00"], runner=runner)
        self.assertEqual(rc, 1)
        self.assertEqual(self.read_config()["start"], "22:00")
        self.assertIn("已开启夜间免打扰：22:00-08:00", out)
        self.assertIn("定时任务更新失败", err)

    def test_change_takes_effect_immediately(self):
        # 此刻在免打扰时段里，灯本应熄灭；关掉免打扰后 sync 要把仍在的提醒点亮。
        self.service.apply_event("claude-code", "a", "red")
        self.assertEqual(FakeLight.records, ["off"])
        rc, out, err = self.run_cli(["dnd", "off"])
        self.assertEqual(rc, 0)
        self.assertEqual(FakeLight.records, ["off", "red"])


class ConfigIsolationTests(CliTestCase):
    def test_dnd_command_only_writes_the_service_config(self):
        # 2026-12-14 踩坑：save_config 漏传路径，测试把配置写进了真实的 ~/.config。
        other = Path(self.tmp.name) / "elsewhere" / "config.json"
        os.environ["USB_AGENT_LIGHT_CONFIG"] = str(other)  # 默认路径指向别处
        rc, out, err = self.run_cli(["dnd", "23:30-07:30"])
        self.assertEqual(rc, 0)
        self.assertEqual(self.read_config()["start"], "23:30")
        self.assertFalse(other.exists(), "不该写默认路径")
        self.assertIn(f"配置文件：{self.config}", out)


class TimerCommandTests(CliTestCase):
    def setUp(self):
        super().setUp()
        self.write_config(enabled=True, start="23:00", end="07:00")

    def test_status_when_missing(self):
        rc, out, err = self.run_cli(["timer", "status"])
        self.assertEqual(rc, 0)
        self.assertIn("当前状态：未加载", out)
        self.assertIn("触发时间：无", out)
        self.assertIn("应触发时间：23:00、23:02、07:00", out)

    def test_install_dry_run_writes_nothing(self):
        runner = FakeRunner()
        rc, out, err = self.run_cli(["timer", "install", "--dry-run"], runner=runner)
        self.assertEqual(rc, 0)
        self.assertEqual(runner.calls, [])
        self.assertFalse(self.timer_directory.exists())
        self.assertIn("dry-run：未写文件", out)

    def test_install_then_status_then_remove(self):
        runner = FakeRunner()
        rc, out, err = self.run_cli(["timer", "install"], runner=runner)
        self.assertEqual(rc, 0)
        self.assertIn("触发时间：每天 23:00、23:02、07:00", out)
        self.assertIn("已加载到 launchd（gui/", out)
        self.assertTrue(plist_path(self.timer_directory).exists())

        rc, out, err = self.run_cli(["timer", "status"], runner=runner)
        self.assertEqual(rc, 0)
        self.assertIn("当前状态：已加载", out)
        self.assertIn("触发时间：23:00、23:02、07:00", out)
        self.assertIn(f"运行日志：{self.state_dir / 'timer.log'}", out)
        self.assertTrue(self.state_dir_is_isolated())

        rc, out, err = self.run_cli(["timer", "remove"], runner=runner)
        self.assertEqual(rc, 0)
        self.assertIn("已卸载任务并删除配置文件", out)
        self.assertFalse(plist_path(self.timer_directory).exists())

    def test_install_failure_explains_next_step(self):
        rc, out, err = self.run_cli(["timer", "install"], runner=FakeRunner(bootstrap_rc=5))
        self.assertEqual(rc, 2)
        self.assertIn("错误：launchd 加载失败", err)
        self.assertIn("launchctl bootstrap gui/", err)

    def test_status_detects_stale_timer_after_config_edit(self):
        runner = FakeRunner()
        self.run_cli(["timer", "install"], runner=runner)
        self.write_config(enabled=True, start="22:00", end="08:00")
        rc, out, err = self.run_cli(["status"], runner=runner)
        self.assertEqual(rc, 0)
        self.assertIn("与当前免打扰时段不一致", out)
        self.assertIn("timer install 修复", out)
        rc, out, err = self.run_cli(["timer", "status"], runner=runner)
        self.assertEqual(rc, 0)
        self.assertIn("应触发时间：22:00、22:02、08:00", out)
        self.assertIn("与当前免打扰时段不一致", out)


class TimerSyncTests(CliTestCase):
    """覆盖 2026-12-14 审查修复：装完定时任务立刻同步、配置提示、clear 如实回报。"""

    def test_install_syncs_lamp_immediately_in_window(self):
        # 基类配置的免打扰时段一定包含此刻：夜里安装时应当马上把灯关掉。
        runner = FakeRunner()
        rc, out, err = self.run_cli(["timer", "install"], runner=runner)
        self.assertEqual(rc, 0)
        self.assertEqual(FakeLight.records, ["off"])
        self.assertIn("同步：免打扰生效中", out)

    def test_install_dry_run_does_not_touch_lamp(self):
        rc, out, err = self.run_cli(["timer", "install", "--dry-run"])
        self.assertEqual(rc, 0)
        self.assertEqual(FakeLight.records, [])

    def test_sync_prints_config_warning(self):
        self.config.write_text("{broken", encoding="utf-8")
        rc, out, err = self.run_cli(["sync"])
        self.assertEqual(rc, 0)
        self.assertIn("配置提醒：配置文件读不出来", out)

    def test_timer_install_prints_config_warning(self):
        self.config.write_text("{broken", encoding="utf-8")
        rc, out, err = self.run_cli(["timer", "install"])
        self.assertEqual(rc, 0)
        self.assertIn("配置提醒：", out)

    def test_clear_reports_success_and_failure_truthfully(self):
        self.service.apply_event("claude-code", "a", "red")
        FakeLight.records = []
        rc, out, err = self.run_cli(["clear"])
        self.assertEqual(rc, 0)
        self.assertIn("已清空全部会话并关灯", out)
        self.assertEqual(FakeLight.records, ["off"])
        FakeLight.fail = True
        rc, out, err = self.run_cli(["clear"])
        self.assertEqual(rc, 1)
        self.assertIn("灯没关掉", out)
        self.assertIn("模拟灯故障", out)

    def test_timer_status_lists_problems(self):
        runner = FakeRunner()
        self.run_cli(["timer", "install"], runner=runner)
        self.write_config(enabled=True, start="03:00", end="04:00")
        rc, out, err = self.run_cli(["timer", "status"], runner=runner)
        self.assertEqual(rc, 0)
        self.assertIn("定时任务：已加载，但有问题", out)
        self.assertIn("不一致", out)


class OutputEncodingTests(unittest.TestCase):
    def test_ascii_stream_is_switched_to_utf8_with_escape_fallback(self):
        from usb_agent_light import cli

        class Stream:
            def __init__(self):
                self.encoding = "ascii"
                self.calls = []

            def reconfigure(self, **kwargs):
                self.calls.append(kwargs)

        out, err = Stream(), Stream()
        with unittest.mock.patch.object(cli.sys, "stdout", out), unittest.mock.patch.object(
            cli.sys, "stderr", err
        ):
            cli._make_output_safe()
        self.assertEqual(out.calls, [{"encoding": "utf-8", "errors": "backslashreplace"}])
        self.assertEqual(err.calls, [{"encoding": "utf-8", "errors": "backslashreplace"}])


if __name__ == "__main__":
    unittest.main()
