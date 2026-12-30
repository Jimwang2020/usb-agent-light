"""usb-agent-light 命令行入口。"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from functools import partial

from . import timer as timer_module
from .config import (
    ConfigError,
    default_config_path,
    is_in_dnd,
    load_config,
    parse_range,
    read_config,
    save_config,
)
from .core import AlertService
from .hooks import run_hook
from .light import STATE_LABELS, LightError, UsbLight, discover_port
from .timer import TimerError

LABELS = dict(STATE_LABELS)


def _make_output_safe() -> None:
    """输出编码兜底：显式 ASCII 环境下也绝不因打印中文而崩溃。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        encoding = (getattr(stream, "encoding", "") or "").lower()
        encoding = encoding.replace("-", "").replace("_", "")
        try:
            if encoding in ("ascii", "usascii", "646"):
                reconfigure(encoding="utf-8", errors="backslashreplace")
            else:
                reconfigure(errors="backslashreplace")
        except (ValueError, OSError):
            pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="usb-agent-light",
        description="USB 三色提醒灯控制与 Claude Code 状态接入",
    )
    parser.add_argument("--port", help="显式指定串口；默认自动发现唯一候选")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("hook", help="Claude Code stdin hook（静默，始终退出 0）")
    sub.add_parser("discover", help="显示将使用的串口")

    set_parser = sub.add_parser("set", help="直接设置灯态（硬件测试用）")
    set_parser.add_argument("state", choices=("red", "yellow", "green", "off"))
    set_parser.add_argument(
        "--force", action="store_true", help="免打扰时段内也执行点灯"
    )

    test_parser = sub.add_parser("test", help="播放红黄绿灯语并自动关灯")
    test_parser.add_argument(
        "--duration", type=float, default=3.0, help="每种状态持续秒数，默认 3"
    )
    test_parser.add_argument(
        "--force", action="store_true", help="免打扰时段内也执行点灯"
    )

    event_parser = sub.add_parser("event", help="写入某个 Agent 会话的状态")
    event_parser.add_argument("--source", required=True, help="如 claude-code、deepseek")
    event_parser.add_argument("--session", required=True, help="会话编号")
    event_parser.add_argument(
        "--level", required=True, choices=("red", "yellow", "green", "off")
    )
    event_parser.add_argument("--label", default="", help="事项说明")
    event_parser.add_argument("--ttl", type=int, default=None, help="有效秒数")

    status_parser = sub.add_parser("status", help="查看聚合状态、免打扰和定时任务")
    status_parser.add_argument("--json", action="store_true", help="输出 JSON")

    sub.add_parser(
        "sync", help="让灯与当前状态、免打扰设置一致（定时任务运行的就是它）"
    )

    dnd_parser = sub.add_parser("dnd", help="查看或设置夜间免打扰")
    dnd_parser.add_argument(
        "value",
        nargs="?",
        default=None,
        help="不填=查看；on/off=开关；或时段，如 23:00-07:00",
    )

    timer_parser = sub.add_parser(
        "timer", help="管理到点关灯、结束恢复的 launchd 定时任务"
    )
    timer_sub = timer_parser.add_subparsers(dest="timer_command", required=True)
    timer_sub.add_parser("status", help="查看定时任务是否安装、与配置是否一致")
    for name, text in (
        ("install", "写入并加载定时任务"),
        ("remove", "卸载并删除定时任务"),
    ):
        sub_parser = timer_sub.add_parser(name, help=text)
        sub_parser.add_argument(
            "--dry-run", action="store_true", help="只显示会改什么，不实际改动"
        )

    sub.add_parser("clear", help="清空全部会话并关灯")
    return parser


def _config_path(service: AlertService | None):
    return service.config_path if service is not None else None


def _config_file(service: AlertService | None):
    return _config_path(service) or default_config_path()


def _timer_program(port: str | None) -> list[str] | None:
    """Persist an explicit port in the launchd command when one was supplied."""
    if port is None:
        return None
    program = timer_module.default_program()
    return [*program[:-1], "--port", port, program[-1]]


def _now(service: AlertService | None) -> float:
    """与灯态判断同源的时钟；测试注入 store.clock 时 CLI 判断保持一致。"""
    return service.store.clock() if service is not None else time.time()


def _window(dnd: dict) -> str:
    return f"{dnd.get('start')}-{dnd.get('end')}"


def _timer_line(info: dict) -> str:
    if not info.get("plist_exists"):
        return (
            "定时任务：未安装（到点不会自动关灯；"
            "运行 bin/usb-agent-light timer install 安装）"
        )
    if not info.get("loaded"):
        return (
            "定时任务：配置文件在但未加载"
            "（运行 bin/usb-agent-light timer install 重新加载）"
        )
    problems = info.get("problems") or []
    if problems:
        return (
            "定时任务：已加载，但有问题："
            + "；".join(problems)
            + "。运行 bin/usb-agent-light timer install 修复"
        )
    return f"定时任务：已安装，每天 {info.get('calendar')} 自动同步"


def _print_status(status: dict, timer_info: dict) -> None:
    aggregate = status["aggregate"]
    dnd = status.get("dnd") or {}
    suffix = "（免打扰中，灯不亮）" if dnd.get("active") else ""
    print(f"总状态：{LABELS.get(aggregate, aggregate)}{suffix}")
    applied = status.get("applied") or {}
    print(f"硬件已输出：{LABELS.get(applied.get('level'), applied.get('level'))}")
    if dnd.get("enabled"):
        state = "现在生效中，灯保持熄灭" if dnd.get("active") else "尚未到时段"
        print(f"免打扰：已开启 {_window(dnd)}（{state}）")
    else:
        print(f"免打扰：已关闭（时段仍记为 {_window(dnd)}）")
    print(_timer_line(timer_info))
    if status.get("config_warning"):
        print(f"配置提醒：{status['config_warning']}")
    if status.get("last_error"):
        print(f"最近硬件错误：{status['last_error'].get('message')}")
    items = status.get("items") or []
    if not items:
        print("当前没有活动事项。")
        return
    print("活动事项：")
    for item in items:
        remaining = item.get("remaining_seconds")
        remain_text = f"，剩余 {remaining} 秒" if remaining is not None else ""
        label = f"，{item['label']}" if item.get("label") else ""
        print(
            f"- {LABELS.get(item.get('level'), item.get('level'))} "
            f"{item.get('key')}{label}{remain_text}"
        )


def _refuse_in_dnd(service: AlertService | None, what: str) -> int:
    """免打扰时段内默认不执行手动点灯；不在时段内返回 0，否则返回 2 并提示。"""
    dnd = load_config(_config_path(service)).get("dnd") or {}
    if not is_in_dnd({"dnd": dnd}, _now(service)):
        return 0
    print(
        f"错误：现在处于免打扰时段（{_window(dnd)}），不执行{what}。"
        "确需测试请加 --force，或先用 usb-agent-light dnd off 临时关闭免打扰。",
        file=sys.stderr,
    )
    return 2


def _sync_text(result: dict, now: float) -> str:
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))
    if result["dnd_active"]:
        dnd = result.get("dnd") or {}
        text = f"免打扰生效中（{_window(dnd)}），灯保持熄灭"
    elif result["aggregate"] != "off":
        text = f"恢复显示：{STATE_LABELS.get(result['aggregate'], result['aggregate'])}"
    else:
        text = "当前没有提醒，灭灯"
    return f"{stamp} 同步：{text}"


def _handle_dnd(args, service: AlertService, runner, timer_directory) -> int:
    now = _now(service)
    if args.value is None:
        cfg, warning = read_config(_config_path(service))
        dnd = cfg["dnd"]
        if dnd["enabled"]:
            state = "现在生效中，灯保持熄灭" if is_in_dnd(cfg, now) else "尚未到时段"
            print(f"夜间免打扰：已开启 {_window(dnd)}（{state}）")
        else:
            print(f"夜间免打扰：已关闭（时段仍记为 {_window(dnd)}）")
        print(f"配置文件：{_config_file(service)}")
        print(_timer_line(timer_module.status(cfg, runner=runner, directory=timer_directory)))
        if warning:
            print(f"配置提醒：{warning}")
        return 0

    # 读配置 → 保存 → 立刻 sync → 更新定时任务，整段加锁，防止并发互相覆盖。
    with service.store.settings_locked():
        cfg, warning = read_config(_config_path(service))
        if warning:
            print(f"配置提醒：{warning}")
        timer_installed = timer_module.plist_path(timer_directory).exists()
        try:
            if args.value.lower() in ("on", "off"):
                cfg["dnd"]["enabled"] = args.value.lower() == "on"
            else:
                start, end = parse_range(args.value)
                cfg["dnd"]["enabled"] = True
                cfg["dnd"]["start"], cfg["dnd"]["end"] = start, end
            path = save_config(cfg, _config_path(service))
        except ConfigError as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 2

        # 改完立刻让灯与新设置一致（刚进入免打扰就关灯，刚关闭就恢复显示）。
        result = service.sync()
        dnd = cfg["dnd"]
        if dnd["enabled"]:
            now_text = "正在" if result["dnd_active"] else "不在"
            print(f"已开启夜间免打扰：{_window(dnd)}（现在{now_text}免打扰时段）")
        else:
            print(f"已关闭夜间免打扰（时段仍记为 {_window(dnd)}）")
        print(f"配置文件：{path}")
        print(_sync_text(result, _now(service)))
        if not result["hardware_ok"]:
            print(f"警告：灯未输出：{result['hardware_error']}", file=sys.stderr)

        if timer_installed:
            try:
                timer_module.install(
                    cfg,
                    runner=runner,
                    directory=timer_directory,
                    program=_timer_program(args.port)
                    or timer_module.installed_program(timer_directory),
                )
            except TimerError as exc:
                print(
                    f"警告：免打扰设置已保存，但定时任务更新失败：{exc}",
                    file=sys.stderr,
                )
                return 1
            times = timer_module.describe_minutes(timer_module.calendar_minutes(cfg))
            print(f"定时任务已同步更新：每天 {times} 自动同步")
        elif dnd["enabled"]:
            print("提示：还没安装定时任务，到点后如果没有新事件，亮着的灯不会自动关。")
            print("      运行 bin/usb-agent-light timer install 安装。")
    return 0


def _handle_timer(args, service: AlertService | None, runner, timer_directory) -> int:
    if args.timer_command == "status":
        cfg, warning = read_config(_config_path(service))
        info = timer_module.status(cfg, runner=runner, directory=timer_directory)
        print(f"定时任务标签：{info['label']}")
        print(f"配置文件：{info['plist']}")
        print(f"当前状态：{'已加载' if info['loaded'] else '未加载'}")
        print(f"触发时间：{info.get('calendar') or '无'}")
        print(f"应触发时间：{info['expected_calendar']}")
        program = info.get("program")
        print(f"执行命令：{' '.join(program) if program else '无'}")
        print(f"运行日志：{info.get('log_path') or timer_module.default_log_path()}")
        print(_timer_line(info))
        if warning:
            print(f"配置提醒：{warning}")
        return 0

    with service.store.settings_locked():
        cfg, warning = read_config(_config_path(service))
        if warning:
            print(f"配置提醒：{warning}")
        try:
            if args.timer_command == "install":
                lines = timer_module.install(
                    cfg,
                    runner=runner,
                    directory=timer_directory,
                    program=_timer_program(args.port),
                    dry_run=args.dry_run,
                )
            else:
                lines = timer_module.remove(
                    runner=runner, directory=timer_directory, dry_run=args.dry_run
                )
        except TimerError as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 2
        for line in lines:
            print(line)
        if args.timer_command == "install" and not args.dry_run:
            # 装完立刻按当前设置同步一次灯态：夜里安装时别让亮着的灯等到早上。
            result = service.sync()
            print(_sync_text(result, _now(service)))
            if not result["hardware_ok"]:
                print(f"警告：灯未输出：{result['hardware_error']}", file=sys.stderr)
    return 0


def main(
    argv: list[str] | None = None,
    *,
    service: AlertService | None = None,
    light_factory=None,
    runner=None,
    timer_directory=None,
) -> int:
    args = build_parser().parse_args(argv)

    if args.command == "hook":
        return run_hook()

    _make_output_safe()

    if args.command == "discover":
        try:
            print(discover_port(args.port))
            return 0
        except LightError as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 2

    factory = light_factory or UsbLight
    service_factory = partial(factory, args.port) if args.port is not None else factory
    service = service or AlertService(light_factory=service_factory)

    if args.command == "set":
        forced_at_night = False
        if args.state != "off":
            if not args.force:
                refused = _refuse_in_dnd(service, "点灯")
                if refused:
                    return refused
            else:
                forced_at_night = is_in_dnd(
                    load_config(_config_path(service)), _now(service)
                )
        try:
            with factory(args.port) as light:
                light.set_state(args.state)
            print(f"已设置：{STATE_LABELS[args.state]}（{light.port}）")
            if forced_at_night:
                print("提醒：免打扰时段内用 --force 点亮的灯不会自动关，测试完请执行 set off。")
            return 0
        except LightError as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 2

    if args.command == "test":
        if not args.force:
            refused = _refuse_in_dnd(service, "灯语测试")
            if refused:
                return refused
        if not math.isfinite(args.duration) or args.duration <= 0 or args.duration > 30:
            print("错误：--duration 必须是 0 到 30 秒之间的有限数字", file=sys.stderr)
            return 2
        try:
            with factory(args.port) as light:
                print(f"使用串口：{light.port}")
                print("顺序：红灯快闪 → 黄灯慢闪 → 绿灯常亮 → 灭灯")
                for state in light.test_sequence(args.duration):
                    print(f"当前：{STATE_LABELS[state]}，{args.duration:g} 秒")
                print("测试结束，灯应已熄灭。")
            return 0
        except LightError as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 2
        except KeyboardInterrupt:
            print("\n已中断，脚本会尽力关灯。", file=sys.stderr)
            return 130

    if args.command == "event":
        try:
            result = service.apply_event(
                source=args.source,
                session_id=args.session,
                level=args.level,
                label=args.label,
                ttl=args.ttl,
            )
        except ValueError as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 2
        print(
            f"已写入：{args.source}:{args.session} → {STATE_LABELS[args.level]}；"
            f"当前聚合 {STATE_LABELS.get(result['aggregate'], result['aggregate'])}"
        )
        if result.get("dnd_active"):
            print("免打扰生效中：灯保持熄灭，提醒已记入状态，早上会话里可查。")
        if not result["hardware_ok"]:
            print(f"警告：灯未输出：{result['hardware_error']}", file=sys.stderr)
        return 0

    if args.command == "status":
        status = service.status()
        dnd = status.get("dnd") or {}
        timer_info = timer_module.status(
            {"dnd": {k: dnd.get(k) for k in ("enabled", "start", "end")}},
            runner=runner,
            directory=timer_directory,
        )
        if args.json:
            print(
                json.dumps(
                    {**status, "timer": timer_info}, ensure_ascii=False, indent=2
                )
            )
        else:
            _print_status(status, timer_info)
        return 0

    if args.command == "sync":
        result = service.sync()
        print(_sync_text(result, _now(service)))
        if result.get("config_warning"):
            print(f"配置提醒：{result['config_warning']}")
        if not result["hardware_ok"]:
            print(f"警告：灯未输出：{result['hardware_error']}", file=sys.stderr)
            return 1
        return 0

    if args.command == "dnd":
        return _handle_dnd(args, service, runner, timer_directory)

    if args.command == "timer":
        return _handle_timer(args, service, runner, timer_directory)

    if args.command == "clear":
        result = service.clear_all()
        if result["hardware_ok"]:
            print("已清空全部会话并关灯。")
        else:
            print(
                f"已清空全部会话，但灯没关掉：{result['hardware_error']}；"
                "请重试 clear 或检查灯的连接。"
            )
        return 0 if result["hardware_ok"] else 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
