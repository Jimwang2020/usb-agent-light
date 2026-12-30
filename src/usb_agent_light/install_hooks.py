#!/usr/bin/env python3
"""把 usb-agent-light hooks 合并进 Claude Code 用户设置。

只新增 command handler，不改模型、权限或其他 hooks；安装前自动备份。
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import stat
import sys
import tempfile
import time
from pathlib import Path


def default_command() -> str:
    """Locate the CLI in a source checkout or an installed environment."""
    launcher = Path(__file__).resolve().parents[2] / "bin" / "usb-agent-light"
    if launcher.is_file():
        return f"{shlex.quote(str(launcher))} hook"
    installed = shutil.which("usb-agent-light")
    if installed:
        return f"{shlex.quote(installed)} hook"
    return f"{shlex.quote(sys.executable)} -m usb_agent_light.cli hook"


COMMAND = default_command()
EVENT_MATCHERS = {
    "PermissionRequest": None,
    "Notification": None,
    "PreToolUse": "AskUserQuestion",
    "PostToolUse": None,
    "PostToolUseFailure": None,
    "PermissionDenied": None,
    "Stop": None,
    "StopFailure": None,
    "UserPromptSubmit": None,
    "SessionEnd": None,
    "Interrupt": None,
}


def handler() -> dict:
    return {"type": "command", "command": COMMAND, "timeout": 5}


def contains_handler(groups: list, matcher: str | None) -> bool:
    for group in groups:
        if not isinstance(group, dict):
            continue
        group_matcher = group.get("matcher")
        if matcher is None:
            matched = not group_matcher
        else:
            matched = group_matcher == matcher
        if not matched:
            continue
        for item in group.get("hooks", []):
            if (
                isinstance(item, dict)
                and item.get("type") == "command"
                and item.get("command") == COMMAND
            ):
                return True
    return False


def install(data: dict) -> list[str]:
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError("settings.json 的 hooks 不是对象")
    changed = []
    for event, matcher in EVENT_MATCHERS.items():
        groups = hooks.setdefault(event, [])
        if not isinstance(groups, list):
            raise ValueError(f"hooks.{event} 不是数组")
        if contains_handler(groups, matcher):
            continue
        group = {"hooks": [handler()]}
        if matcher is not None:
            group["matcher"] = matcher
        groups.append(group)
        changed.append(event)
    return changed


def uninstall(data: dict) -> list[str]:
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return []
    changed = []
    for event in EVENT_MATCHERS:
        groups = hooks.get(event)
        if not isinstance(groups, list):
            continue
        new_groups = []
        event_changed = False
        for group in groups:
            if not isinstance(group, dict):
                new_groups.append(group)
                continue
            handlers = group.get("hooks")
            if not isinstance(handlers, list):
                new_groups.append(group)
                continue
            kept = [
                item
                for item in handlers
                if not (
                    isinstance(item, dict)
                    and item.get("type") == "command"
                    and item.get("command") == COMMAND
                )
            ]
            if len(kept) != len(handlers):
                event_changed = True
            if kept:
                new_groups.append({**group, "hooks": kept})
        if event_changed:
            if new_groups:
                hooks[event] = new_groups
            else:
                hooks.pop(event, None)
            changed.append(event)
    if not hooks:
        data.pop("hooks", None)
    return changed


def atomic_write(path: Path, data: dict) -> None:
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600
    fd, temporary = tempfile.mkstemp(prefix=".settings-", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="安装或移除 usb-agent-light Claude Code hooks")
    parser.add_argument(
        "--settings",
        default=str(Path.home() / ".claude" / "settings.json"),
        help="settings.json 路径",
    )
    parser.add_argument("--remove", action="store_true", help="移除本工具添加的 hooks")
    parser.add_argument("--dry-run", action="store_true", help="只显示会改什么，不写文件")
    args = parser.parse_args(argv)

    path = Path(args.settings).expanduser()
    if not path.exists():
        print(f"错误：找不到 {path}", file=sys.stderr)
        return 2
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"错误：无法解析设置文件：{exc}", file=sys.stderr)
        return 2
    if not isinstance(data, dict):
        print("错误：settings.json 顶层不是对象", file=sys.stderr)
        return 2

    changed = uninstall(data) if args.remove else install(data)
    action = "移除" if args.remove else "新增"
    if not changed:
        print(f"无需变更：hooks 已是最新状态。")
        return 0
    print(f"将{action} {len(changed)} 个事件：{', '.join(changed)}")
    if args.dry_run:
        print("dry-run：未写文件。")
        return 0

    backup = path.with_name(path.name + ".bak-" + time.strftime("%Y%m%d-%H%M%S"))
    shutil.copy2(path, backup)
    os.chmod(backup, 0o600)
    atomic_write(path, data)
    print(f"已写入：{path}")
    print(f"备份：{backup}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
