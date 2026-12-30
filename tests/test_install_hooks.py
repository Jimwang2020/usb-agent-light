import json
import os
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = str(ROOT / "bin" / "usb-agent-light-install-hooks")
COMMAND = f"{shlex.quote(str(ROOT / 'bin' / 'usb-agent-light'))} hook"
EVENTS = [
    "PermissionRequest",
    "Notification",
    "PreToolUse",
    "PostToolUse",
    "PostToolUseFailure",
    "PermissionDenied",
    "Stop",
    "StopFailure",
    "UserPromptSubmit",
    "SessionEnd",
    "Interrupt",
]


class InstallerTests(unittest.TestCase):
    def test_command_is_relocatable_and_shell_quoted(self):
        expected = str(ROOT / "bin" / "usb-agent-light")
        self.assertEqual(shlex.split(COMMAND), [expected, "hook"])
        self.assertTrue(Path(shlex.split(COMMAND)[0]).is_file())

    def test_install_idempotent_and_remove(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Path(tmp) / "settings.json"
            original = {
                "model": "keep-me",
                "permissions": {"allow": ["Read"]},
                "hooks": {
                    "Stop": [
                        {
                            "hooks": [
                                {"type": "command", "command": "echo keep"}
                            ]
                        }
                    ]
                },
            }
            settings.write_text(json.dumps(original), encoding="utf-8")

            first = subprocess.run(
                [INSTALLER, "--settings", str(settings)],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(first.returncode, 0, first.stderr)
            data = json.loads(settings.read_text(encoding="utf-8"))
            self.assertEqual(data["model"], "keep-me")
            self.assertEqual(data["permissions"]["allow"], ["Read"])
            self.assertTrue(any(settings.parent.glob("settings.json.bak-*")))
            for event in EVENTS:
                text = json.dumps(data["hooks"][event], ensure_ascii=False)
                self.assertIn(COMMAND, text, event)
            stop_commands = json.dumps(data["hooks"]["Stop"], ensure_ascii=False)
            self.assertIn("echo keep", stop_commands)

            second = subprocess.run(
                [INSTALLER, "--settings", str(settings)],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(second.returncode, 0)
            self.assertIn("无需变更", second.stdout)
            data_after = json.loads(settings.read_text(encoding="utf-8"))
            count = json.dumps(data_after["hooks"], ensure_ascii=False).count(COMMAND)
            self.assertEqual(count, len(EVENTS))

            removed = subprocess.run(
                [INSTALLER, "--settings", str(settings), "--remove"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(removed.returncode, 0, removed.stderr)
            final = json.loads(settings.read_text(encoding="utf-8"))
            self.assertEqual(final["model"], "keep-me")
            self.assertNotIn(COMMAND, json.dumps(final))
            self.assertIn("echo keep", json.dumps(final["hooks"]["Stop"]))

    def test_dry_run_does_not_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Path(tmp) / "settings.json"
            settings.write_text('{"model": "x"}', encoding="utf-8")
            before = settings.read_text(encoding="utf-8")
            proc = subprocess.run(
                [INSTALLER, "--settings", str(settings), "--dry-run"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(settings.read_text(encoding="utf-8"), before)


if __name__ == "__main__":
    unittest.main()
