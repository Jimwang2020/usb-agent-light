"""launchd 定时任务：plist 生成、安装、回滚、卸载与状态核对。"""

import os
import plistlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from usb_agent_light import timer
from usb_agent_light.config import normalize_config

CFG = normalize_config({})


class FakeRunner:
    """代替 launchctl：记录命令，并模拟「已加载 / 未加载」两种状态。

    bootstrap_codes 是依次消费的返回码队列，用完后退回 bootstrap_rc。
    """

    def __init__(
        self,
        bootstrap_rc=0,
        loaded=False,
        bootstrap_codes=None,
        bootout_stuck=False,
    ):
        self.calls = []
        self.bootstrap_rc = bootstrap_rc
        self.bootstrap_codes = list(bootstrap_codes or [])
        self.loaded = loaded
        self.bootout_stuck = bootout_stuck

    def __call__(self, command):
        self.calls.append(list(command))
        action = command[1]
        if action == "print":
            code = 0 if self.loaded else 113
            message = "" if self.loaded else "Could not find specified service"
        elif action == "bootout":
            code = 0 if self.loaded else 113
            message = "" if self.loaded else "Boot-out failed: 5: Input/output error"
            if not self.bootout_stuck:
                self.loaded = False
        elif action == "bootstrap":
            code = self.bootstrap_codes.pop(0) if self.bootstrap_codes else self.bootstrap_rc
            message = "" if code == 0 else "Bootstrap failed: 5: Input/output error"
            if code == 0:
                self.loaded = True
        else:
            code = 0
            message = ""
        return subprocess.CompletedProcess(list(command), code, "", message)

    def actions(self):
        return [c[1] for c in self.calls]


class CalendarTests(unittest.TestCase):
    def test_default_minutes(self):
        self.assertEqual(timer.calendar_minutes(CFG), [23 * 60, 23 * 60 + 2, 7 * 60])

    def test_entries_are_hour_and_minute_dicts(self):
        self.assertEqual(
            timer.calendar_entries(CFG),
            [
                {"Hour": 23, "Minute": 0},
                {"Hour": 23, "Minute": 2},
                {"Hour": 7, "Minute": 0},
            ],
        )

    def test_retry_wraps_midnight_and_dedupes(self):
        late = normalize_config({"dnd": {"start": "23:59", "end": "07:00"}})
        self.assertEqual(timer.calendar_minutes(late), [1439, 1, 420])
        tiny = normalize_config({"dnd": {"start": "00:00", "end": "00:02"}})
        self.assertEqual(timer.calendar_minutes(tiny), [0, 2])

    def test_bad_config_falls_back_to_default_times(self):
        self.assertEqual(timer.calendar_minutes({"dnd": {"start": "bad"}}), [1380, 1382, 420])

    def test_describe_minutes(self):
        self.assertEqual(timer.describe_minutes([1380, 1382, 420]), "23:00、23:02、07:00")


class PlistTests(unittest.TestCase):
    def test_plist_is_valid_and_self_describing(self):
        data = timer.build_plist(
            CFG,
            program=["/usr/bin/python3", "/x/bin/usb-agent-light", "sync"],
            log_path="/tmp/x/timer.log",
        )
        self.assertEqual(data["Label"], timer.LABEL)
        self.assertEqual(len(data["StartCalendarInterval"]), 3)
        self.assertEqual(data["StandardOutPath"], data["StandardErrorPath"])
        self.assertEqual(data["EnvironmentVariables"]["PYTHONIOENCODING"], "utf-8")
        self.assertNotIn("KeepAlive", data)
        self.assertNotIn("RunAtLoad", data)
        reloaded = plistlib.loads(plistlib.dumps(data))
        self.assertEqual(reloaded, data)

    def test_default_program_targets_sync(self):
        program = timer.default_program()
        self.assertTrue(program[0].startswith("/"))
        self.assertTrue(program[1].endswith("/bin/usb-agent-light"))
        self.assertEqual(program[2], "sync")
        self.assertTrue(Path(program[1]).exists())

    def test_passthrough_env_is_absolutised(self):
        env = {
            "USB_AGENT_LIGHT_CONFIG": "~/x/config.json",
            "USB_AGENT_LIGHT_STATE_DIR": "relative/state",
            "USB_AGENT_LIGHT_PORT": "/dev/cu.usbserial-1",
            "UNRELATED": "/tmp/nope",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            data = timer.build_plist(CFG, program=["/p", "/b", "sync"], log_path="/tmp/l")
        variables = data["EnvironmentVariables"]
        self.assertEqual(variables["USB_AGENT_LIGHT_CONFIG"], os.path.expanduser("~/x/config.json"))
        self.assertEqual(variables["USB_AGENT_LIGHT_STATE_DIR"], os.path.abspath("relative/state"))
        self.assertEqual(variables["USB_AGENT_LIGHT_PORT"], "/dev/cu.usbserial-1")
        self.assertNotIn("UNRELATED", variables)

    def test_passthrough_env_skips_unset_variables(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            for name in timer.ENV_PASSTHROUGH:
                os.environ.pop(name, None)
            self.assertEqual(timer.passthrough_env(), {})


class InstallRemoveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.directory = self.base / "LaunchAgents"
        self.log = self.base / "state" / "timer.log"
        launcher = self.base / "bin" / "usb-agent-light"
        launcher.parent.mkdir(parents=True)
        launcher.write_text("#!/bin/sh\n")
        self.program = [sys.executable, str(launcher), "sync"]

    def install(self, runner, cfg=CFG, **kwargs):
        return timer.install(
            cfg,
            directory=self.directory,
            program=self.program,
            log_path=self.log,
            runner=runner,
            uid=501,
            **kwargs,
        )

    def test_install_writes_plist_and_loads_it(self):
        runner = FakeRunner()
        lines = self.install(runner)
        path = self.directory / f"{timer.LABEL}.plist"
        # 首次安装：先查未加载，不 bootout，直接 bootstrap。
        self.assertEqual(runner.actions(), ["print", "bootstrap"])
        self.assertEqual(runner.calls[1][2:], ["gui/501", str(path)])
        self.assertTrue(runner.loaded)
        self.assertTrue(any("已加载" in line for line in lines))
        self.assertTrue(self.log.parent.is_dir())
        with open(path, "rb") as handle:
            data = plistlib.load(handle)
        self.assertEqual(data["ProgramArguments"], self.program)
        self.assertEqual(data["StandardOutPath"], str(self.log))
        mode = os.stat(path).st_mode & 0o777
        self.assertEqual(mode, 0o644, "launchd 不接受组/其他人可写的 plist")
        self.assertEqual([p.name for p in self.directory.iterdir()], [path.name])

    def test_install_is_idempotent_and_boots_out_loaded_job(self):
        runner = FakeRunner()
        self.install(runner)
        runner.calls.clear()
        self.install(runner)
        self.assertEqual(runner.actions(), ["print", "bootout", "bootstrap"])

    def test_install_dry_run_changes_nothing(self):
        runner = FakeRunner()
        lines = self.install(runner, dry_run=True)
        self.assertEqual(runner.calls, [])
        self.assertFalse(self.directory.exists())
        self.assertTrue(any("dry-run" in line for line in lines))
        self.assertTrue(any("23:00、23:02、07:00" in line for line in lines))

    def test_install_failure_reports_launchctl_detail_and_cleans_up(self):
        runner = FakeRunner(bootstrap_rc=5)
        with self.assertRaises(timer.TimerError) as caught:
            self.install(runner)
        self.assertIn("Bootstrap failed", str(caught.exception))
        self.assertIn("launchctl bootstrap gui/501", str(caught.exception))
        # 首次安装就失败：不留半装的 plist。
        self.assertFalse(timer.plist_path(self.directory).exists())
        self.assertFalse(runner.loaded)

    def test_bootout_failure_of_unloaded_job_is_ignored(self):
        runner = FakeRunner(loaded=False)  # bootout 会返回 113
        self.install(runner)
        self.assertTrue(runner.loaded)

    def test_reinstall_after_time_change_rewrites_calendar(self):
        runner = FakeRunner()
        self.install(runner)
        timer.install(
            normalize_config({"dnd": {"start": "22:00", "end": "08:00"}}),
            directory=self.directory,
            program=self.program,
            log_path=self.log,
            runner=runner,
            uid=501,
        )
        with open(self.directory / f"{timer.LABEL}.plist", "rb") as handle:
            data = plistlib.load(handle)
        self.assertEqual(
            [(e["Hour"], e["Minute"]) for e in data["StartCalendarInterval"]],
            [(22, 0), (22, 2), (8, 0)],
        )

    def test_failed_update_restores_previous_plist_and_job(self):
        runner = FakeRunner()
        self.install(runner)
        path = timer.plist_path(self.directory)
        original = path.read_bytes()
        # 第二次 bootstrap 失败，回滚后的第三次成功。
        runner.bootstrap_codes = [5, 0]
        with self.assertRaises(timer.TimerError) as caught:
            self.install(runner, normalize_config({"dnd": {"start": "22:00", "end": "08:00"}}))
        self.assertIn("已恢复原来的定时任务", str(caught.exception))
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(runner.actions().count("bootstrap"), 3)
        self.assertTrue(runner.loaded)
        runner.bootstrap_codes = [5, 5]
        with self.assertRaises(timer.TimerError) as caught:
            self.install(runner, normalize_config({"dnd": {"start": "21:00", "end": "06:00"}}))
        self.assertIn("当前未加载", str(caught.exception))
        self.assertFalse(runner.loaded)
        # 回滚内容仍是第一次装好的 23:00 版本。
        self.assertEqual(path.read_bytes(), original)

    def test_remove_unloads_and_deletes(self):
        runner = FakeRunner()
        self.install(runner)
        lines = timer.remove(runner=runner, directory=self.directory, uid=501)
        self.assertIn("bootout", runner.actions())
        self.assertEqual(runner.calls[-1][:3], [timer.LAUNCHCTL, "print", f"gui/501/{timer.LABEL}"])
        self.assertFalse(timer.plist_path(self.directory).exists())
        self.assertEqual(list(self.directory.iterdir()), [])
        self.assertTrue(any("已卸载" in line for line in lines))

    def test_remove_refuses_when_job_stays_loaded(self):
        runner = FakeRunner(bootout_stuck=True)
        self.install(runner)
        path = timer.plist_path(self.directory)
        with self.assertRaises(timer.TimerError) as caught:
            timer.remove(runner=runner, directory=self.directory, uid=501)
        self.assertIn("仍在加载状态", str(caught.exception))
        self.assertTrue(path.exists(), "卸载失败时配置文件要保留")

    def test_remove_when_never_installed_is_fine(self):
        runner = FakeRunner()
        lines = timer.remove(runner=runner, directory=self.directory, uid=501)
        self.assertTrue(any("本来就没有" in line for line in lines))

    def test_remove_dry_run_keeps_file(self):
        runner = FakeRunner()
        self.install(runner)
        runner.calls.clear()
        timer.remove(runner=runner, directory=self.directory, uid=501, dry_run=True)
        self.assertTrue(timer.plist_path(self.directory).exists())
        self.assertEqual(runner.calls, [])


class StatusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        self.program = timer.default_program()

    def status(self, runner, cfg=CFG):
        return timer.status(cfg, runner=runner, directory=self.directory, uid=501)

    def install(self, runner, cfg=CFG, program=None):
        return timer.install(
            cfg,
            directory=self.directory,
            program=program or self.program,
            log_path=self.directory / "timer.log",
            runner=runner,
            uid=501,
        )

    def test_not_installed(self):
        info = self.status(FakeRunner())
        self.assertFalse(info["plist_exists"])
        self.assertFalse(info["loaded"])
        self.assertFalse(info["in_sync"])
        self.assertEqual(info["expected_calendar"], "23:00、23:02、07:00")

    def test_installed_and_in_sync(self):
        runner = FakeRunner()
        self.install(runner)
        info = self.status(runner)
        self.assertTrue(info["plist_exists"])
        self.assertTrue(info["loaded"])
        self.assertEqual(info["calendar"], "23:00、23:02、07:00")
        self.assertEqual(info["problems"], [])
        self.assertTrue(info["in_sync"])

    def test_detects_stale_calendar(self):
        runner = FakeRunner()
        self.install(runner)
        info = self.status(runner, normalize_config({"dnd": {"start": "22:00", "end": "08:00"}}))
        self.assertTrue(info["loaded"])
        self.assertFalse(info["in_sync"])
        self.assertEqual(info["calendar"], "23:00、23:02、07:00")
        self.assertEqual(info["expected_calendar"], "22:00、22:02、08:00")
        self.assertTrue(any("不一致" in p for p in info["problems"]))

    def test_detects_unloaded_plist(self):
        runner = FakeRunner()
        self.install(runner)
        runner.loaded = False  # 例如注销后没再加载
        info = self.status(runner)
        self.assertTrue(info["plist_exists"])
        self.assertFalse(info["loaded"])
        self.assertFalse(info["in_sync"])

    def test_detects_missing_launcher(self):
        runner = FakeRunner()
        self.install(runner, program=["/usr/bin/python3", "/no/such/usb-agent-light", "sync"])
        info = self.status(runner)
        self.assertFalse(info["in_sync"])
        self.assertTrue(any("启动器不存在" in p for p in info["problems"]))

    def test_detects_non_executable_python(self):
        runner = FakeRunner()
        self.install(runner, program=["/no/such/python", str(self.directory / "x"), "sync"])
        info = self.status(runner)
        self.assertFalse(info["in_sync"])
        self.assertTrue(any("Python" in p for p in info["problems"]))

    def test_detects_wildcard_minute_entry(self):
        runner = FakeRunner()
        self.install(runner)
        path = timer.plist_path(self.directory)
        with open(path, "rb") as handle:
            data = plistlib.load(handle)
        # 缺 Hour 的条目会被 launchd 当成「每小时第 0 分」触发。
        data["StartCalendarInterval"] = [{"Minute": 0}, {"Hour": 23, "Minute": 2}, {"Hour": 7, "Minute": 0}]
        path.write_bytes(plistlib.dumps(data))
        info = self.status(runner)
        self.assertFalse(info["in_sync"])
        self.assertTrue(any("不标准" in p for p in info["problems"]))

    def test_single_dict_calendar_is_parsed_not_called_malformed(self):
        runner = FakeRunner()
        self.install(runner)
        path = timer.plist_path(self.directory)
        with open(path, "rb") as handle:
            data = plistlib.load(handle)
        data["StartCalendarInterval"] = data["StartCalendarInterval"][0]
        path.write_bytes(plistlib.dumps(data))
        info = self.status(runner)
        self.assertEqual(info["calendar"], "23:00")
        self.assertFalse(any("不标准" in p for p in info["problems"]))
        self.assertTrue(any("不一致" in p for p in info["problems"]))
        self.assertFalse(info["in_sync"])

    def test_detects_wrong_label(self):
        runner = FakeRunner()
        self.install(runner)
        path = timer.plist_path(self.directory)
        with open(path, "rb") as handle:
            data = plistlib.load(handle)
        data["Label"] = "local.other.job"
        path.write_bytes(plistlib.dumps(data))
        info = self.status(runner)
        self.assertFalse(info["in_sync"])
        self.assertTrue(any("标签" in p for p in info["problems"]))

    def test_corrupt_plist_does_not_raise(self):
        (self.directory / f"{timer.LABEL}.plist").write_bytes(b"garbage")
        info = self.status(FakeRunner())
        self.assertEqual(info["calendar"], "无法解析")
        self.assertFalse(info["in_sync"])
        self.assertTrue(info["problems"])


if __name__ == "__main__":
    unittest.main()
