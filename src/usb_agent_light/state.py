"""多会话灯态持久化与文件锁。"""

from __future__ import annotations

import contextlib
import fcntl
import json
import math
import os
import tempfile
import time
from pathlib import Path

STATE_VERSION = 1
LEVELS = ("off", "green", "yellow", "red")
PRIORITY = {"off": 0, "green": 1, "yellow": 2, "red": 3}
DEFAULT_TTLS = {"red": 7200, "yellow": 1800, "green": 600}
# 硬件写入失败后的冷却秒数：期间 hook 不再重复尝试同一目标灯态，交给 sync 补跑。
HW_FAIL_COOLDOWN = 30
# 状态里的 Unix 时间戳限定到 9999 年底，避免超大 JSON 整数在下游转 float 时溢出。
MAX_STATE_TIMESTAMP = 253402300799


class StateError(RuntimeError):
    """状态文件无法读取或写入。"""


def default_state_dir() -> Path:
    configured = os.environ.get("USB_AGENT_LIGHT_STATE_DIR")
    if configured:
        return Path(os.path.abspath(os.path.expanduser(configured)))
    return Path.home() / ".local" / "state" / "usb-agent-light"


def empty_state() -> dict:
    return {
        "version": STATE_VERSION,
        "revision": 0,
        "items": {},
        "applied": {"level": "off", "at": None},
        "last_error": None,
        # 本免打扰窗口内最后一次成功灭灯的时刻（见 core._quiet_done）。
        "dnd_off_at": None,
        # 最近一次失败的硬件写入 {"level": ..., "at": ...}，用于失败冷却。
        "hw_fail": None,
    }


def _valid_timestamp_or_none(value: object) -> bool:
    if value is None:
        return True
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if isinstance(value, float) and not math.isfinite(value):
        return False
    return 0 <= value <= MAX_STATE_TIMESTAMP


def _valid_level(value: object) -> bool:
    return isinstance(value, str) and value in PRIORITY


def _valid_state(raw: object) -> bool:
    """Reject structurally corrupt JSON before any caller touches nested fields."""
    if not isinstance(raw, dict) or raw.get("version") != STATE_VERSION:
        return False
    items = raw.get("items", {})
    if not isinstance(items, dict):
        return False
    for item in items.values():
        if not isinstance(item, dict) or not _valid_level(item.get("level", "off")):
            return False
        if any(
            not isinstance(item.get(field, ""), str)
            for field in ("label", "source", "session_id")
        ):
            return False
        if not _valid_timestamp_or_none(item.get("expires_at")):
            return False
    revision = raw.get("revision", 0)
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
        return False
    applied = raw.get("applied", {"level": "off", "at": None})
    if not isinstance(applied, dict) or not _valid_level(applied.get("level", "off")):
        return False
    if not _valid_timestamp_or_none(applied.get("at")):
        return False
    last_error = raw.get("last_error")
    if last_error is not None and (
        not isinstance(last_error, dict)
        or not _valid_timestamp_or_none(last_error.get("at"))
        or not isinstance(last_error.get("message", ""), str)
    ):
        return False
    if not _valid_timestamp_or_none(raw.get("dnd_off_at")):
        return False
    hw_fail = raw.get("hw_fail")
    if hw_fail is not None and (
        not isinstance(hw_fail, dict)
        or not _valid_level(hw_fail.get("level"))
        or not _valid_timestamp_or_none(hw_fail.get("at"))
        or hw_fail.get("at") is None
    ):
        return False
    return True


def aggregate_level(items: dict, now: float | None = None) -> str:
    current_time = time.time() if now is None else now
    level = "off"
    for item in items.values():
        expires_at = item.get("expires_at")
        if expires_at is not None and expires_at <= current_time:
            continue
        candidate = item.get("level", "off")
        if PRIORITY.get(candidate, 0) > PRIORITY[level]:
            level = candidate
    return level


def prune_expired(state: dict, now: float | None = None) -> bool:
    current_time = time.time() if now is None else now
    items = state.setdefault("items", {})
    expired = [
        key
        for key, item in items.items()
        if item.get("expires_at") is not None
        and item["expires_at"] <= current_time
    ]
    for key in expired:
        items.pop(key, None)
    return bool(expired)


class StateStore:
    """带进程锁和原子写入的状态文件。"""

    def __init__(self, directory: Path | str | None = None, clock=time.time) -> None:
        self.directory = Path(directory) if directory else default_state_dir()
        self.clock = clock
        self.state_path = self.directory / "state.json"
        self.lock_path = self.directory / "state.lock"
        self.settings_lock_path = self.directory / "settings.lock"

    def _ensure_directory(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(self.directory, 0o700)
        except OSError:
            pass

    @staticmethod
    def _hold_exclusive(lock_file) -> None:
        """加文件锁并把锁文件权限收到 0600（目录本身 0700，双保险）。"""
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            os.chmod(lock_file.name, 0o600)
        except OSError:
            pass

    @contextlib.contextmanager
    def locked(self):
        self._ensure_directory()
        with open(self.lock_path, "a+", encoding="utf-8") as lock_file:
            self._hold_exclusive(lock_file)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    @contextlib.contextmanager
    def settings_locked(self):
        """串行化「读配置 → 保存 → sync → 改定时任务」整段操作。

        与状态锁是两把锁；约定先拿本锁再拿状态锁，避免并发改配置/定时任务互相覆盖。
        """
        self._ensure_directory()
        with open(self.settings_lock_path, "a+", encoding="utf-8") as lock_file:
            self._hold_exclusive(lock_file)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    def _quarantine_locked(self) -> None:
        backup = self.state_path.with_suffix(
            f".corrupt-{time.strftime('%Y%m%d-%H%M%S')}"
        )
        try:
            self.state_path.replace(backup)
        except OSError:
            pass

    def load_locked(self) -> dict:
        if not self.state_path.exists():
            return empty_state()
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, RecursionError):
            self._quarantine_locked()
            return empty_state()
        if not _valid_state(raw):
            self._quarantine_locked()
            return empty_state()
        base = empty_state()
        base.update(raw)
        base.setdefault("items", {})
        base.setdefault("applied", {"level": "off", "at": None})
        return base

    def save_locked(self, state: dict) -> None:
        self._ensure_directory()
        fd, temporary = tempfile.mkstemp(
            prefix=".state-", suffix=".json", dir=str(self.directory)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(state, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary, 0o600)
            os.replace(temporary, self.state_path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def read(self) -> dict:
        """读取并清理过期项。"""
        with self.locked():
            state = self.load_locked()
            changed = prune_expired(state, self.clock())
            if changed:
                state["revision"] = int(state.get("revision", 0)) + 1
                self.save_locked(state)
            return state
