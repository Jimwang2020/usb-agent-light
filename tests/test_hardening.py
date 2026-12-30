import contextlib
import io
import json
import os
import pty
import plistlib
import select
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from usb_agent_light import timer
from usb_agent_light.cli import main
from usb_agent_light.core import AlertService
from usb_agent_light.light import LightError, LightProtocolError, UsbLight, build_frame
from usb_agent_light.state import MAX_STATE_TIMESTAMP, StateStore


class RecordingLight:
    ports = []
    states = []

    def __init__(self, port=None):
        self.port = port or "/dev/fake"
        type(self).ports.append(self.port)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return None

    def set_state(self, state):
        type(self).states.append(state)


class LaunchRunner:
    def __init__(self):
        self.loaded = False
        self.timeout_bootstraps = 0
        self.calls = []

    def __call__(self, command):
        self.calls.append(command)
        action = command[1]
        if action == "bootstrap" and self.timeout_bootstraps:
            self.timeout_bootstraps -= 1
            raise subprocess.TimeoutExpired(command, timeout=15)
        if action == "bootstrap":
            self.loaded = True
            code = 0
        elif action == "print":
            code = 0 if self.loaded else 113
        else:
            self.loaded = False
            code = 0
        return subprocess.CompletedProcess(command, code, "", "")


class SerialHardeningTests(unittest.TestCase):
    def test_send_value_rejects_non_public_commands(self):
        for value in (0x0040, float(0x0031), True):
            with self.subTest(value=value), self.assertRaises(ValueError):
                UsbLight().send_value(value)

    def test_response_with_extra_bytes_is_rejected(self):
        light = UsbLight(timeout=0.01, retries=0)
        light.fd = 1
        frame = build_frame(0x0013)
        with (
            mock.patch("usb_agent_light.light.termios.tcflush"),
            mock.patch.object(light, "_write_all"),
            mock.patch.object(light, "_read_response", return_value=frame + b"\x00"),
        ):
            with self.assertRaises(LightProtocolError):
                light.send_value(0x0013)

    def test_non_tty_is_reported_as_light_error(self):
        with tempfile.NamedTemporaryFile() as handle:
            with self.assertRaises(LightError):
                UsbLight(port=handle.name).open()

    def test_open_os_error_is_reported_as_light_error(self):
        with (
            mock.patch("usb_agent_light.light.discover_port", return_value="/dev/fake"),
            mock.patch("usb_agent_light.light.os.open", side_effect=PermissionError("denied")),
        ):
            with self.assertRaises(LightError):
                UsbLight().open()

    def test_continuous_serial_data_has_total_deadline_and_size_cap(self):
        master, slave = pty.openpty()
        stop = threading.Event()

        def noisy_device():
            while not stop.is_set():
                try:
                    os.write(master, b"x")
                    time.sleep(0.002)
                except OSError:
                    break

        thread = threading.Thread(target=noisy_device, daemon=True)
        light = UsbLight(port=os.ttyname(slave), timeout=0.15, retries=0)
        light.open()
        thread.start()
        try:
            started = time.monotonic()
            response = light._read_response()
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 1.0)
            self.assertLessEqual(len(response), 64)
        finally:
            stop.set()
            thread.join(timeout=1)
            light.close()
            os.close(slave)
            os.close(master)


class CliHardeningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.config = self.base / "config.json"
        self.config.write_text(
            json.dumps({"dnd": {"enabled": False, "start": "23:00", "end": "07:00"}}),
            encoding="utf-8",
        )
        self.env = {
            "USB_AGENT_LIGHT_CONFIG": str(self.config),
            "USB_AGENT_LIGHT_STATE_DIR": str(self.base / "state"),
        }
        RecordingLight.ports = []
        RecordingLight.states = []

    def run_cli(self, argv, runner=None):
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.dict(os.environ, self.env, clear=False),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            rc = main(
                argv,
                light_factory=RecordingLight,
                runner=runner or LaunchRunner(),
                timer_directory=self.base / "LaunchAgents",
            )
        return rc, out.getvalue(), err.getvalue()

    def test_explicit_port_reaches_event_sync_and_clear(self):
        commands = [
            ["event", "--source", "test", "--session", "s1", "--level", "green"],
            ["sync"],
            ["clear"],
        ]
        for command in commands:
            with self.subTest(command=command[0]):
                RecordingLight.ports = []
                rc, _, err = self.run_cli(["--port", "/dev/explicit", *command])
                self.assertEqual(rc, 0, err)
                self.assertEqual(RecordingLight.ports, ["/dev/explicit"])

    def test_explicit_port_is_persisted_in_timer_program(self):
        runner = LaunchRunner()
        rc, _, err = self.run_cli(
            ["--port", "/dev/explicit", "timer", "install"], runner=runner
        )
        self.assertEqual(rc, 0, err)
        path = timer.plist_path(self.base / "LaunchAgents")
        with open(path, "rb") as handle:
            program = plistlib.load(handle)["ProgramArguments"]
        self.assertEqual(program[-3:], ["--port", "/dev/explicit", "sync"])

    def test_dnd_update_preserves_saved_timer_port(self):
        runner = LaunchRunner()
        rc, _, err = self.run_cli(
            ["--port", "/dev/explicit", "timer", "install"], runner=runner
        )
        self.assertEqual(rc, 0, err)
        path = timer.plist_path(self.base / "LaunchAgents")
        with open(path, "rb") as handle:
            original = plistlib.load(handle)["ProgramArguments"]

        rc, _, err = self.run_cli(["dnd", "on"], runner=runner)
        self.assertEqual(rc, 0, err)
        with open(path, "rb") as handle:
            self.assertEqual(plistlib.load(handle)["ProgramArguments"], original)

    def test_event_rejects_oversized_ttl_without_writing_state(self):
        rc, _, err = self.run_cli(
            [
                "event",
                "--source",
                "test",
                "--session",
                "s1",
                "--level",
                "red",
                "--ttl",
                str(10**1000),
            ]
        )
        self.assertEqual(rc, 2)
        self.assertIn("ttl 过大", err)
        self.assertEqual(RecordingLight.ports, [])
        self.assertFalse((self.base / "state" / "state.json").exists())

    def test_non_finite_test_duration_is_rejected_without_hardware(self):
        for value in ("nan", "inf", "-inf"):
            with self.subTest(value=value):
                RecordingLight.ports = []
                rc, _, err = self.run_cli(["test", f"--duration={value}", "--force"])
                self.assertEqual(rc, 2)
                self.assertIn("有限数字", err)
                self.assertEqual(RecordingLight.ports, [])


class StateHardeningTests(unittest.TestCase):
    def test_structurally_corrupt_state_is_quarantined_and_recovered(self):
        invalid_states = (
            {"version": 1, "items": None},
            {"version": 1, "items": [], "revision": 0},
            {"version": 1, "items": {"x": {"level": "red", "expires_at": "soon"}}},
            {"version": 1, "items": {}, "revision": "bad"},
            {"version": 1, "items": {}, "applied": None},
            {"version": 1, "items": {"x": {"level": []}}},
            {"version": 1, "items": {}, "applied": {"level": []}},
            {"version": 1, "items": {}, "hw_fail": {"level": [], "at": 0}},
            {"version": 1, "items": {}, "last_error": []},
            {"version": 1, "items": {"test:s1": {"level": "yellow", "label": {}}}},
            {"version": 1, "items": {"x": {"level": "red", "expires_at": 10**1000}}},
            {"version": 1, "items": {}, "dnd_off_at": 10**1000},
            {"version": 1, "items": {}, "hw_fail": {"level": "red", "at": 10**1000}},
        )
        for invalid in invalid_states:
            with self.subTest(invalid=invalid), tempfile.TemporaryDirectory() as tmp:
                store = StateStore(Path(tmp))
                store.state_path.write_text(json.dumps(invalid), encoding="utf-8")
                service = AlertService(
                    store=store,
                    light_factory=RecordingLight,
                    config_path=Path(tmp) / "config.json",
                )
                status = service.status()
                self.assertEqual(status["items"], [])
                self.assertTrue(list(Path(tmp).glob("state.corrupt-*")))

    def test_invalid_old_label_recovers_through_apply_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp))
            store.state_path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "items": {
                            "test:s1": {"level": "yellow", "label": {"bad": True}}
                        },
                    }
                ),
                encoding="utf-8",
            )
            service = AlertService(
                store=store,
                light_factory=RecordingLight,
                config_path=Path(tmp) / "config.json",
            )
            result = service.apply_event("test", "s1", "yellow", label=None)
            self.assertTrue(result["hardware_ok"])
            self.assertEqual(store.read()["items"]["test:s1"]["label"], "")
            self.assertTrue(list(Path(tmp).glob("state.corrupt-*")))

    def test_ttl_boundary_remains_readable_and_overshoot_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp), clock=lambda: 1000)
            service = AlertService(
                store=store,
                light_factory=RecordingLight,
                config_path=Path(tmp) / "config.json",
            )
            service.apply_event(
                "test", "s1", "red", ttl=MAX_STATE_TIMESTAMP - 1000
            )
            self.assertEqual(len(service.status()["items"]), 1)
            service.apply_event("test", "s1", "off")
            self.assertFalse(list(Path(tmp).glob("state.corrupt-*")))

            with self.assertRaisesRegex(ValueError, "ttl 过大"):
                service.apply_event("test", "s2", "red", ttl=10**1000)
            self.assertNotIn("test:s2", store.read()["items"])
            self.assertFalse(list(Path(tmp).glob("state.corrupt-*")))


class TimerHardeningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.launcher = self.base / "usb-agent-light"
        self.launcher.write_text("#!/bin/sh\n", encoding="utf-8")
        self.program = [sys.executable, str(self.launcher), "sync"]

    def install(self, runner, program=None, start="23:00"):
        return timer.install(
            {"dnd": {"enabled": True, "start": start, "end": "07:00"}},
            directory=self.base / "LaunchAgents",
            program=program or self.program,
            log_path=self.base / "timer.log",
            runner=runner,
            uid=501,
        )

    def test_bootstrap_timeout_restores_previous_job(self):
        runner = LaunchRunner()
        self.install(runner)
        path = timer.plist_path(self.base / "LaunchAgents")
        original = path.read_bytes()
        runner.timeout_bootstraps = 1
        with self.assertRaises(timer.TimerError) as caught:
            self.install(runner, start="22:00")
        self.assertIn("TimeoutExpired", str(caught.exception))
        self.assertIn("已恢复", str(caught.exception))
        self.assertEqual(path.read_bytes(), original)
        self.assertTrue(runner.loaded)

        # 配置没变也会先卸载旧任务；失败时同样必须把旧任务装回去。
        runner.timeout_bootstraps = 1
        with self.assertRaises(timer.TimerError) as caught:
            self.install(runner, start="22:00")
        self.assertIn("已恢复", str(caught.exception))
        self.assertEqual(path.read_bytes(), original)
        self.assertTrue(runner.loaded)

    def test_packaged_module_program_is_valid_in_status(self):
        runner = LaunchRunner()
        program = [
            sys.executable,
            "-m",
            "usb_agent_light.cli",
            "--port",
            "/dev/explicit",
            "sync",
        ]
        self.install(runner, program=program)
        info = timer.status(
            {"dnd": {"enabled": True, "start": "23:00", "end": "07:00"}},
            directory=self.base / "LaunchAgents",
            runner=runner,
            uid=501,
        )
        self.assertEqual(info["problems"], [])
        self.assertTrue(info["in_sync"])


if __name__ == "__main__":
    unittest.main()
