"""本地配置读写与夜间免打扰判断。

配置文件默认在 ~/.config/usb-agent-light/config.json；不存在或损坏时按默认值处理
（默认开启 23:00–07:00 免打扰），保证灯控永远不会因为配置问题卡住 Claude Code。

读取规则（2026-12-14 审查后收紧）：只接受「普通文件、不超过 64KB」的配置；
管道、目录、设备、超大文件、超长路径一律按默认值处理并给出提示，
保证读配置永远不会阻塞或抛异常。
"""

from __future__ import annotations

import json
import os
import stat
import tempfile
import time
from pathlib import Path

CONFIG_VERSION = 1
DEFAULT_DND_START = "23:00"
DEFAULT_DND_END = "07:00"
MAX_CONFIG_BYTES = 64 * 1024

# 允许中文输入法常见的全角冒号、各种横线，以及「至」「到」。
_RANGE_SEPARATORS = "－—–~～至到"
_FULLWIDTH = {ord("："): ":", ord("－"): "-"}
for _code in range(0xFF10, 0xFF1A):  # 全角数字 ０-９
    _FULLWIDTH[_code] = chr(ord("0") + _code - 0xFF10)


class ConfigError(ValueError):
    """配置格式或取值不合法。"""


def default_config_path() -> Path:
    configured = os.environ.get("USB_AGENT_LIGHT_CONFIG")
    if configured:
        return Path(os.path.abspath(os.path.expanduser(configured)))
    return Path.home() / ".config" / "usb-agent-light" / "config.json"


def default_config() -> dict:
    return {
        "version": CONFIG_VERSION,
        "dnd": {
            "enabled": True,
            "start": DEFAULT_DND_START,
            "end": DEFAULT_DND_END,
        },
    }


def parse_hhmm(value: object) -> tuple[int, int]:
    """解析 HH:MM（24 小时制，小时可省前导 0），返回 (hour, minute)。"""
    if not isinstance(value, str):
        raise ConfigError(f"时间格式不正确：{value!r}，应为 HH:MM（如 23:00）")
    text = value.strip().translate(_FULLWIDTH)
    parts = text.split(":")
    if len(parts) != 2 or not all(p.isdecimal() for p in parts):
        raise ConfigError(f"时间格式不正确：{value!r}，应为 HH:MM（如 23:00）")
    try:
        hour, minute = int(parts[0]), int(parts[1])
    except ValueError as exc:  # 个别 Unicode 数字 isdecimal 为真但 int 不认
        raise ConfigError(f"时间格式不正确：{value!r}，应为 HH:MM（如 23:00）") from exc
    if hour > 23 or minute > 59:
        raise ConfigError(f"时间超出范围：{value!r}，小时 00–23，分钟 00–59")
    return hour, minute


def format_hhmm(hour: int, minute: int) -> str:
    return f"{hour:02d}:{minute:02d}"


def parse_range(text: str) -> tuple[str, str]:
    """解析「开始-结束」时段，返回规范化后的 ("HH:MM", "HH:MM")。"""
    if not isinstance(text, str):
        raise ConfigError(f"时段格式不正确：{text!r}，应为 HH:MM-HH:MM（如 23:00-07:00）")
    normalized = text.strip().translate(_FULLWIDTH)
    for separator in _RANGE_SEPARATORS:
        normalized = normalized.replace(separator, "-")
    normalized = " ".join(normalized.split())
    parts = [p.strip() for p in normalized.split("-")]
    if len(parts) != 2 or not all(parts):
        raise ConfigError(
            f"时段格式不正确：{text!r}，应为 HH:MM-HH:MM（如 23:00-07:00）"
        )
    start = format_hhmm(*parse_hhmm(parts[0]))
    end = format_hhmm(*parse_hhmm(parts[1]))
    if start == end:
        raise ConfigError("免打扰的开始时间与结束时间不能相同")
    return start, end


def dnd_minutes(cfg: dict) -> tuple[int, int] | None:
    """返回免打扰时段的 (开始, 结束) 分钟数；配置不可用时返回 None。"""
    dnd = (cfg or {}).get("dnd") or {}
    try:
        sh, sm = parse_hhmm(dnd.get("start", DEFAULT_DND_START))
        eh, em = parse_hhmm(dnd.get("end", DEFAULT_DND_END))
    except ConfigError:
        return None
    start_min, end_min = sh * 60 + sm, eh * 60 + em
    if start_min == end_min:
        return None
    return start_min, end_min


def dnd_window_start(cfg: dict, now: float) -> float | None:
    """当前免打扰窗口的开始时刻（本地时间戳）；配置不可用时返回 None。

    跨午夜窗口（如 23:00–07:00）在凌晨时属于「昨天 23:00 开始」的窗口。
    """
    window = dnd_minutes(cfg)
    if window is None:
        return None
    local = time.localtime(now)
    seconds_into_day = local.tm_hour * 3600 + local.tm_min * 60 + local.tm_sec
    midnight = now - seconds_into_day
    start = midnight + window[0] * 60
    if start > now:
        start -= 24 * 3600
    return start


def normalize_config(raw: object) -> dict:
    """校验并规范化配置；不合法时抛出 ConfigError。"""
    if not isinstance(raw, dict):
        raise ConfigError("配置顶层必须是 JSON 对象")
    version = raw.get("version", CONFIG_VERSION)
    if version != CONFIG_VERSION:
        raise ConfigError(f"配置版本不支持：{version!r}")
    dnd = raw.get("dnd", {})
    if not isinstance(dnd, dict):
        raise ConfigError("dnd 必须是对象")
    start = format_hhmm(*parse_hhmm(dnd.get("start", DEFAULT_DND_START)))
    end = format_hhmm(*parse_hhmm(dnd.get("end", DEFAULT_DND_END)))
    if start == end:
        raise ConfigError("免打扰的开始时间与结束时间不能相同")
    enabled = dnd.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ConfigError("dnd.enabled 必须是 true 或 false")
    return {
        "version": CONFIG_VERSION,
        "dnd": {"enabled": enabled, "start": start, "end": end},
    }


def _target(path: Path | str | None) -> Path:
    return Path(path).expanduser() if path else default_config_path()


def _read_regular(target: Path) -> tuple[bytes | None, str | None]:
    """安全读取配置字节；只接受普通小文件。

    返回 (字节, 提示)：不存在 → (None, None)；读不了、类型不对、过大 → (None, 提示)。
    用 O_NONBLOCK 打开并用 fstat 检查类型，保证遇到 FIFO 等特殊文件绝不阻塞。
    """
    try:
        fd = os.open(str(target), os.O_RDONLY | os.O_NONBLOCK)
    except FileNotFoundError:
        return None, None
    except ValueError as exc:  # 路径含 \\0 等
        return None, f"配置路径不合法（{exc}）"
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        return None, f"配置文件打不开（{reason}）"
    owned = True
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return None, "配置文件不是普通文件（可能是管道/目录/设备）"
        if info.st_size > MAX_CONFIG_BYTES:
            return None, f"配置文件超过 {MAX_CONFIG_BYTES // 1024}KB"
        with os.fdopen(fd, "rb") as handle:
            owned = False  # fdopen 接管了 fd，由 with 负责关闭
            data = handle.read(MAX_CONFIG_BYTES + 1)
        if len(data) > MAX_CONFIG_BYTES:
            return None, f"配置文件超过 {MAX_CONFIG_BYTES // 1024}KB"
        return data, None
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        return None, f"配置文件读不出来（{reason}）"
    finally:
        if owned:
            os.close(fd)


def read_config(path: Path | str | None = None) -> tuple[dict, str | None]:
    """读取配置，返回 (配置, 提示)。不存在、损坏或不合法时回退默认值并给出提示。"""
    target = _target(path)
    fallback = f"，暂按默认值 23:00–07:00 处理；文件：{target}"
    try:
        data, problem = _read_regular(target)
    except Exception as exc:  # 双保险：读配置绝不允许把调用方炸掉
        return default_config(), f"配置读取异常（{type(exc).__name__}）{fallback}"
    if problem:
        return default_config(), f"{problem}{fallback}"
    if data is None:
        return default_config(), None
    try:
        parsed = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError, UnicodeDecodeError) as exc:
        return default_config(), f"配置文件读不出来（{type(exc).__name__}）{fallback}"
    try:
        return normalize_config(parsed), None
    except ConfigError as exc:
        return default_config(), f"配置文件有误（{exc}）{fallback}"


def load_config(path: Path | str | None = None) -> dict:
    """只取配置，不关心提示；供高频 hook 路径使用，保证不抛异常。"""
    try:
        return read_config(path)[0]
    except Exception:
        return default_config()


def save_config(cfg: dict, path: Path | str | None = None) -> Path:
    """校验后原子写入配置文件；目录 0700，文件 0600。返回文件路径。"""
    clean = normalize_config(cfg)
    target = _target(path)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(target.parent, 0o700)
    except OSError:
        pass

    fd, temporary = tempfile.mkstemp(
        prefix=".config-", suffix=".json", dir=str(target.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(clean, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return target


def is_in_dnd(cfg: dict | None, now: float | None = None) -> bool:
    """判断给定时刻（本地时间）是否处于免打扰时段 [开始, 结束)，支持跨午夜。"""
    dnd = (cfg or {}).get("dnd") or {}
    if not dnd.get("enabled", False):
        return False
    window = dnd_minutes(cfg)
    if window is None:
        return False
    start_min, end_min = window
    local = time.localtime(time.time() if now is None else now)
    cur_min = local.tm_hour * 60 + local.tm_min
    if start_min < end_min:
        return start_min <= cur_min < end_min
    # 跨午夜，例如 23:00–07:00。
    return cur_min >= start_min or cur_min < end_min
