import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from usb_agent_light.hooks import handle_payload, map_payload

CLI = str(Path(__file__).resolve().parents[1] / "bin" / "usb-agent-light")


class FakeService:
    def __init__(self):
        self.calls = []

    def apply_event(self, **kwargs):
        self.calls.append(kwargs)
        return kwargs


class HookMappingTests(unittest.TestCase):
    def test_permission_request_is_immediate_red(self):
        change = map_payload(
            {
                "hook_event_name": "PermissionRequest",
                "session_id": "s1",
                "tool_name": "Bash",
            }
        )
        self.assertEqual(change["level"], "red")
        self.assertEqual(change["label"], "Bash")
        self.assertEqual(change["session_id"], "s1")

    def test_notification_types(self):
        permission = map_payload(
            {
                "hook_event_name": "Notification",
                "session_id": "s1",
                "notification_type": "permission_prompt",
            }
        )
        self.assertEqual(permission["level"], "red")
        self.assertIsNone(permission["label"])

        idle = map_payload(
            {
                "hook_event_name": "Notification",
                "session_id": "s1",
                "notification_type": "idle_prompt",
            }
        )
        self.assertEqual(idle["level"], "yellow")

    def test_ask_user_question_is_yellow(self):
        change = map_payload(
            {
                "hook_event_name": "PreToolUse",
                "session_id": "s1",
                "tool_name": "AskUserQuestion",
            }
        )
        self.assertEqual(change["level"], "yellow")
        self.assertEqual(change["label"], "AskUserQuestion")

    def test_other_pre_tool_use_ignored(self):
        self.assertIsNone(
            map_payload(
                {
                    "hook_event_name": "PreToolUse",
                    "session_id": "s1",
                    "tool_name": "Bash",
                }
            )
        )

    def test_stop_and_failure(self):
        stop = map_payload({"hook_event_name": "Stop", "session_id": "s1"})
        self.assertEqual(stop["level"], "green")
        failure = map_payload(
            {"hook_event_name": "StopFailure", "session_id": "s1", "error": "rate_limit"}
        )
        self.assertEqual(failure["level"], "red")
        self.assertEqual(failure["label"], "api:rate_limit")

    def test_post_tool_use_has_expected_label(self):
        for event in ("PostToolUse", "PostToolUseFailure"):
            with self.subTest(event=event):
                change = map_payload(
                    {
                        "hook_event_name": event,
                        "session_id": "s1",
                        "tool_name": "Bash",
                    }
                )
                self.assertEqual(change["level"], "off")
                self.assertEqual(change["expected_label"], "Bash")

    def test_handle_payload_uses_service(self):
        service = FakeService()
        handled = handle_payload(
            {
                "hook_event_name": "UserPromptSubmit",
                "session_id": "s1",
            },
            service=service,
        )
        self.assertTrue(handled)
        self.assertEqual(service.calls[0]["level"], "off")


class HookProcessTests(unittest.TestCase):
    def test_invalid_json_is_silent_and_exits_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ)
            env["USB_AGENT_LIGHT_STATE_DIR"] = tmp
            proc = subprocess.run(
                [CLI, "hook"],
                input="not-json",
                text=True,
                capture_output=True,
                env=env,
                timeout=5,
            )
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(proc.stdout, "")
            self.assertEqual(proc.stderr, "")


if __name__ == "__main__":
    unittest.main()
