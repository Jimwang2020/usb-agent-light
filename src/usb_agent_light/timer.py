"""macOS launchd 定时任务：免打扰开始时关灯，结束时恢复显示。

只生成并加载一个用户级 LaunchAgent（~/Library/LaunchAgents），按日历触发，
无常驻进程。触发的命令是 `usb-agent-light sync`，它每次都会重新读取配置。

更新流程（2026-12-14 审查后调整）：先写新 plist，确认写成功后才卸载旧任务再
加载新任务；加载失败时尽力恢复原来的 plist 并重新加载，避免一次失败的更新
把原本可用的定时任务弄丢。
"""

from __future__ import annotations

import os
import plistlib
import subprocess
import sys
import tempfile
from pathlib import Path

from .config import DEFAULT_DND_END, DEFAULT_DND_START, dnd_minutes, parse_hhmm
from .state import default_state_dir

LABEL = "local.usb-agent-light.dnd"
LAUNCHCTL = "/bin/launchctl"
# 免打扰开始后隔几分钟再补跑一次，防第一次没关成（串口偶发失败等）。
RETRY_MINUTES = 2
RUN_TIMEOUT = 15
# 安装时如果设置了这些环境变量，原样（转成绝对路径）写进 plist，
# 保证定时任务在 launchd 的精简环境里读到同一套配置/串口/状态目录。
ENV_PASSTHROUGH = (
    "USB_AGENT_LIGHT_CONFIG",
    "USB_AGENT_LIGHT_STATE_DIR",
    "USB_AGENT_LIGHT_PORT",
)


class TimerError(RuntimeError):
    """launchd 操作失败。"""


def plist_path(directory: Path | str | None = None) -> Path:
    base = (
        Path(directory).expanduser()
        if directory
        else Path.home() / "Library" / "LaunchAgents"
    )
    return base / f"{LABEL}.plist"


def installed_program(directory: Path | str | None = None) -> list[str] | None:
    """Read an existing command so a DND-only update can preserve its explicit port."""
    try:
        with open(plist_path(directory), "rb") as handle:
            data = plistlib.load(handle)
    except Exception:
        # 与 status 一致：损坏的 plist 只视为没有可保留命令，由安装流程重建。
        return None
    if not isinstance(data, dict):
        return None
    program = data.get("ProgramArguments")
    if not isinstance(program, list) or not all(
        isinstance(part, str) and part for part in program
    ):
        return None
    return list(program)


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def default_program() -> list[str]:
    """Use the checkout launcher, or the installed module when packaged."""
    launcher = repo_root() / "bin" / "usb-agent-light"
    if launcher.is_file():
        return [sys.executable or "/usr/bin/python3", str(launcher), "sync"]
    return [
        sys.executable or "/usr/bin/python3",
        "-m",
        "usb_agent_light.cli",
        "sync",
    ]


def default_log_path() -> Path:
    return default_state_dir() / "timer.log"


def passthrough_env() -> dict:
    env = {}
    for name in ENV_PASSTHROUGH:
        value = os.environ.get(name)
        if value:
            env[name] = os.path.abspath(os.path.expanduser(value))
    return env


def calendar_minutes(cfg: dict) -> list[int]:
    """返回每天触发的时刻（当天第几分钟）：开始、开始 + 补跑、结束。"""
    window = dnd_minutes(cfg)
    if window is None:
        sh, sm = parse_hhmm(DEFAULT_DND_START)
        eh, em = parse_hhmm(DEFAULT_DND_END)
        window = (sh * 60 + sm, eh * 60 + em)
    start_min, end_min = window
    minutes: list[int] = []
    for value in (start_min, (start_min + RETRY_MINUTES) % 1440, end_min):
        if value not in minutes:
            minutes.append(value)
    return minutes


def calendar_entries(cfg: dict) -> list[dict]:
    return [{"Hour": m // 60, "Minute": m % 60} for m in calendar_minutes(cfg)]


def describe_minutes(minutes: list[int]) -> str:
    return "、".join(f"{m // 60:02d}:{m % 60:02d}" for m in minutes)


def build_plist(
    cfg: dict,
    program: list[str] | None = None,
    log_path: Path | str | None = None,
) -> dict:
    return {
        "Label": LABEL,
        "ProgramArguments": list(program or default_program()),
        "StartCalendarInterval": calendar_entries(cfg),
        "StandardOutPath": str(log_path or default_log_path()),
        "StandardErrorPath": str(log_path or default_log_path()),
        # launchd 环境里没有语言设置，显式指定，保证中文日志和串口路径处理稳定。
        "EnvironmentVariables": {
            "PYTHONIOENCODING": "utf-8",
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            **passthrough_env(),
        },
    }


def _run(runner, command: list[str]):
    if runner is not None:
        return runner(command)
    return subprocess.run(
        command, capture_output=True, text=True, timeout=RUN_TIMEOUT
    )


def _returncode(result) -> int:
    return getattr(result, "returncode", 1)


def _domain(uid: int | None) -> str:
    return f"gui/{os.getuid() if uid is None else uid}"


def _is_loaded(runner, uid: int | None) -> bool:
    try:
        result = _run(runner, [LAUNCHCTL, "print", f"{_domain(uid)}/{LABEL}"])
    except (OSError, subprocess.TimeoutExpired):
        return False
    return _returncode(result) == 0


def _bootout(runner, uid: int | None) -> None:
    """卸载旧任务；本来就没加载时 launchd 会报错，属正常，忽略。"""
    try:
        _run(runner, [LAUNCHCTL, "bootout", f"{_domain(uid)}/{LABEL}"])
    except (OSError, subprocess.TimeoutExpired):
        pass


def _read_bytes(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except OSError:
        return None


def _write_bytes(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(
        prefix=".usb-agent-light-", suffix=".plist", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    # launchd 不接受组/其他人可写的 plist。
    try:
        os.chmod(path, 0o644)
    except OSError:
        pass


def install(
    cfg: dict,
    *,
    directory: Path | str | None = None,
    program: list[str] | None = None,
    log_path: Path | str | None = None,
    runner=None,
    dry_run: bool = False,
    uid: int | None = None,
) -> list[str]:
    """写入并加载 LaunchAgent，返回给用户看的说明行。"""
    path = plist_path(directory)
    log = Path(log_path or default_log_path())
    data = build_plist(cfg, program, log)
    payload = plistlib.dumps(data, sort_keys=False)
    times = describe_minutes(calendar_minutes(cfg))
    lines = [
        f"定时任务标签：{LABEL}",
        f"配置文件：{path}",
        f"触发时间：每天 {times}（开始、补跑、结束）",
        f"执行命令：{' '.join(data['ProgramArguments'])}",
        f"运行日志：{log}",
    ]
    if dry_run:
        lines.append("dry-run：未写文件，未改动 launchd。")
        return lines

    domain = _domain(uid)
    try:
        log.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        previous = _read_bytes(path)
        _write_bytes(path, payload)
    except OSError as exc:
        # 写文件失败发生在卸载之前，原任务不受影响。
        raise TimerError(f"定时任务配置写不进去：{exc}；原任务未改动。") from exc

    if _is_loaded(runner, uid):
        _bootout(runner, uid)
    launch_error = None
    try:
        result = _run(runner, [LAUNCHCTL, "bootstrap", domain, str(path)])
    except (OSError, subprocess.TimeoutExpired) as exc:
        result = None
        launch_error = exc
    if _returncode(result) != 0:
        if launch_error is not None:
            detail = f"{type(launch_error).__name__}: {launch_error}"
        else:
            detail = (getattr(result, "stderr", "") or getattr(result, "stdout", "") or "").strip()
            detail = detail or "未知原因"
        restored = False
        if previous is not None:
            # 即使配置内容没变，旧任务也已被 bootout，仍须重新 bootstrap 恢复。
            try:
                _write_bytes(path, previous)
                restored = (
                    _returncode(
                        _run(runner, [LAUNCHCTL, "bootstrap", domain, str(path)])
                    )
                    == 0
                )
            except (OSError, subprocess.TimeoutExpired):
                restored = False
        elif previous is None:
            # 首次安装就失败：删掉刚写的 plist，不留半装状态。
            try:
                path.unlink()
            except OSError:
                pass
        note = "已恢复原来的定时任务" if restored else "定时任务当前未加载，可稍后重跑本命令"
        raise TimerError(
            f"launchd 加载失败：{detail}。{note}；"
            f"也可手动执行 launchctl bootstrap {domain} {path}"
        ) from launch_error
    lines.append(f"已加载到 launchd（{domain}），到点自动运行 usb-agent-light sync。")
    return lines


def remove(
    *,
    directory: Path | str | None = None,
    runner=None,
    dry_run: bool = False,
    uid: int | None = None,
) -> list[str]:
    path = plist_path(directory)
    lines = [f"定时任务标签：{LABEL}", f"配置文件：{path}"]
    if dry_run:
        lines.append("dry-run：未卸载任务，未删除文件。")
        return lines
    domain = _domain(uid)
    if _is_loaded(runner, uid):
        _bootout(runner, uid)
        if _is_loaded(runner, uid):
            raise TimerError(
                "launchd 卸载失败：任务仍在加载状态，配置文件已保留；"
                f"请重试本命令，或手动执行 launchctl bootout {domain}/{LABEL}"
            )
    try:
        if path.exists():
            path.unlink()
            lines.append("已卸载任务并删除配置文件。")
        else:
            lines.append("任务已卸载（本来就没有配置文件）。")
    except OSError as exc:
        raise TimerError(f"删除配置文件失败：{exc}；任务已卸载，可稍后手动删除 {path}")
    return lines


def _parse_entries(data: dict) -> tuple[list[dict] | None, bool]:
    """解析磁盘 plist 里的日历条目；返回 (条目, 是否标准)。

    只认「仅含整数 Hour 与 Minute」的条目——launchd 对缺省字段按通配处理
    （只写 Minute 会每小时触发），那种必须报不标准。
    """
    raw = data.get("StartCalendarInterval") or []
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list) or not raw:
        return None, False
    parsed: list[dict] = []
    standard = True
    for entry in raw:
        if (
            isinstance(entry, dict)
            and set(entry) == {"Hour", "Minute"}
            and isinstance(entry["Hour"], int)
            and isinstance(entry["Minute"], int)
            and not isinstance(entry["Hour"], bool)
            and not isinstance(entry["Minute"], bool)
        ):
            parsed.append({"Hour": entry["Hour"], "Minute": entry["Minute"]})
        else:
            standard = False
    if not parsed:
        return None, standard
    return parsed, standard


def status(
    cfg: dict,
    *,
    directory: Path | str | None = None,
    runner=None,
    uid: int | None = None,
) -> dict:
    """核对磁盘上的 plist 与当前配置是否一致，并指出所有问题。"""
    path = plist_path(directory)
    expected = calendar_entries(cfg)
    problems: list[str] = []
    info: dict = {
        "label": LABEL,
        "plist": str(path),
        "plist_exists": False,
        "loaded": False,
        "program": None,
        "log_path": None,
        "calendar": "无",
        "expected_calendar": describe_minutes([e["Hour"] * 60 + e["Minute"] for e in expected]),
        "problems": problems,
        "in_sync": False,
    }
    try:
        info["plist_exists"] = path.exists()
    except OSError:
        info["plist_exists"] = False
    if info["plist_exists"]:
        data = None
        try:
            with open(path, "rb") as handle:
                data = plistlib.load(handle)
        except Exception:
            problems.append("定时任务配置文件损坏，无法解析")
            info["calendar"] = "无法解析"
        if data is not None:
            if data.get("Label") != LABEL:
                problems.append("任务标签与本项目不一致")
            entries, standard = _parse_entries(data)
            if entries is None:
                problems.append(
                    "触发时间条目缺失或不标准（缺 Hour 会按通配每小时触发）"
                )
                info["calendar"] = "无法解析"
            else:
                if not standard:
                    problems.append(
                        "触发时间条目缺失或不标准（缺 Hour 会按通配每小时触发）"
                    )
                info["calendar"] = describe_minutes(
                    [e["Hour"] * 60 + e["Minute"] for e in entries]
                )
                if entries != expected:
                    problems.append("触发时间与当前免打扰时段不一致")
            program = data.get("ProgramArguments")
            info["program"] = program if isinstance(program, list) else None
            if not isinstance(program, list) or not all(
                isinstance(p, str) and p for p in program
            ):
                problems.append("执行命令不完整")
            else:
                if not (program and os.path.isfile(program[0]) and os.access(program[0], os.X_OK)):
                    problems.append("定时任务用的 Python 不存在或不可执行")
                if len(program) >= 2 and program[1] == "-m":
                    if (
                        len(program) < 4
                        or program[2] != "usb_agent_light.cli"
                        or program[-1] != "sync"
                    ):
                        problems.append("定时任务的模块执行命令不完整")
                elif len(program) < 3 or program[-1] != "sync":
                    problems.append("定时任务执行命令缺少 sync")
                elif not os.path.isfile(program[1]):
                    problems.append("定时任务指向的启动器不存在")
            log_path = data.get("StandardOutPath")
            info["log_path"] = log_path
    info["loaded"] = _is_loaded(runner, uid)
    info["in_sync"] = bool(info["loaded"] and not problems)
    return info
