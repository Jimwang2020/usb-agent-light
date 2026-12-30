"""Claude Code hooks 适配器。

原则：只记录并输出灯态，永远不向 stdout 输出权限或停止决定，退出码始终为 0。
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from .core import AlertService
from .state import default_state_dir

MAX_INPUT_BYTES = 2_000_000


def _log(message: str) -> None:
    """只记录事件名和错误类型，不记录 prompt、tool_input 等敏感内容。"""
    try:
        directory = default_state_dir()
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = directory / "hook.log"
        if path.exists() and path.stat().st_size > 1_000_000:
            path.replace(directory / "hook.log.old")
        safe = " ".join(str(message).splitlines())[:500]
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {safe}\n")
    except Exception:
        # hook 日志失败也不能影响 Claude Code。
        pass


def map_payload(payload: dict) -> dict | None:
    """把官方 hook JSON 映射成一次状态变更。"""
    event = payload.get("hook_event_name")
    session_id = str(payload.get("session_id") or "unknown")
    tool_name = str(payload.get("tool_name") or "")
    source = os.environ.get("USB_AGENT_LIGHT_SOURCE", "claude-code")
    common = {"source": source, "session_id": session_id}

    if event == "PermissionRequest":
        # 权限框出现前立即触发；label 供 PostToolUse 精确清除。
        return {**common, "level": "red", "label": tool_name}

    if event == "Notification":
        kind = str(payload.get("notification_type") or "")
        if kind == "permission_prompt":
            # 比 PermissionRequest 晚，只作补位；不覆盖已记录的工具名。
            return {**common, "level": "red", "label": None}
        if kind in ("idle_prompt", "agent_needs_input"):
            return {**common, "level": "yellow", "label": kind}
        if kind == "auth_storage_failure":
            return {**common, "level": "red", "label": kind}
        if kind in ("elicitation_dialog", "elicitation_url_dialog"):
            return {**common, "level": "yellow", "label": "elicitation"}
        if kind in ("elicitation_complete", "elicitation_response"):
            return {
                **common,
                "level": "off",
                "expected_label": "elicitation",
            }
        return None

    if event == "PreToolUse" and tool_name == "AskUserQuestion":
        return {**common, "level": "yellow", "label": tool_name}

    if event in ("PostToolUse", "PostToolUseFailure"):
        # 工具结束（成功或失败）后按工具名清除对应权限红灯。
        # PermissionRequest 不含 tool_use_id，同名并行请求无法进一步区分。
        return {
            **common,
            "level": "off",
            "expected_label": tool_name or None,
        }

    if event == "PermissionDenied":
        return {
            **common,
            "level": "off",
            "expected_label": tool_name or None,
        }

    if event == "Stop":
        return {**common, "level": "green", "label": "response-complete"}

    if event == "StopFailure":
        error = str(payload.get("error") or "unknown")
        return {**common, "level": "red", "label": f"api:{error}"}

    if event in ("UserPromptSubmit", "SessionEnd", "Interrupt"):
        return {**common, "level": "off"}

    return None


def handle_payload(payload: dict, service: AlertService | None = None) -> bool:
    change = map_payload(payload)
    if change is None:
        return False
    (service or AlertService()).apply_event(**change)
    return True


def run_hook() -> int:
    """stdin 读取到 EOF；任何异常都静默记录并 exit 0。"""
    try:
        raw = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
        if len(raw) > MAX_INPUT_BYTES:
            raise ValueError("hook 输入过大")
        payload = json.loads(raw.decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("hook 输入不是 JSON 对象")
        handle_payload(payload)
    except Exception as exc:
        _log(f"hook 处理失败：{type(exc).__name__}: {exc}")
    return 0
