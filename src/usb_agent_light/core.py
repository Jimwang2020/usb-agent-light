"""状态聚合与硬件输出。"""

from __future__ import annotations

from pathlib import Path

from .config import (
    default_config_path,
    dnd_window_start,
    is_in_dnd,
    load_config,
    read_config,
)
from .light import UsbLight
from .state import (
    DEFAULT_TTLS,
    HW_FAIL_COOLDOWN,
    LEVELS,
    MAX_STATE_TIMESTAMP,
    StateStore,
    aggregate_level,
    prune_expired,
)


def _quiet_done(state: dict, cfg: dict, now: float) -> bool:
    """本免打扰窗口内是否已经成功灭过灯。

    窗口内第一次事件无条件灭一次灯（哪怕状态里记录的上一态是「灭」），
    覆盖手动 set 点亮、拔插灯后状态未知等情况；成功后本窗口不再重复写串口。
    """
    started = dnd_window_start(cfg, now)
    ok_at = state.get("dnd_off_at")
    if started is None or ok_at is None:
        return False
    try:
        return float(ok_at) >= started
    except (TypeError, ValueError):
        return False


def _cooldown_active(state: dict, target_level: str, now: float) -> bool:
    """同一目标灯态刚写入失败不久时，hook 路径先不重试，交给 sync 补跑。

    目的：串口设备存在但无回显等慢失败场景下，避免每条 hook 事件都在
    持锁状态下等串口超时，把 Claude Code 的 hook 拖过 5 秒。
    """
    fail = state.get("hw_fail") or {}
    try:
        at = float(fail.get("at"))
    except (TypeError, ValueError):
        return False
    return fail.get("level") == target_level and 0 <= now - at < HW_FAIL_COOLDOWN


class AlertService:
    """把事件写入状态，并把聚合结果同步到 USB 灯。

    夜间免打扰：时段内照常记录状态，但硬件一律保持熄灭；每个窗口开始后的
    第一次事件（或 sync）会把灯关掉一次，之后不再重复写串口。

    硬件失败不向外抛，保证 Claude Code hook 永远不被灯的问题卡住。
    """

    def __init__(
        self,
        store: StateStore | None = None,
        light_factory=None,
        config_path: Path | str | None = None,
    ) -> None:
        self.store = store or StateStore()
        self.light_factory = light_factory or UsbLight
        self.config_path = Path(config_path).expanduser() if config_path else None

    def _write_hardware(
        self, state: dict, target_level: str, now: float, in_dnd: bool = False
    ) -> tuple[bool, str | None]:
        """调用方必须已持有状态锁；成功后更新 applied，失败记录冷却信息。"""
        try:
            with self.light_factory() as light:
                light.set_state(target_level)
            state["applied"] = {"level": target_level, "at": now}
            state["last_error"] = None
            state["hw_fail"] = None
            if in_dnd and target_level == "off":
                state["dnd_off_at"] = now
            return True, None
        except Exception as exc:
            # 所有硬件异常都只记录，不阻断 hook。
            hardware_error = f"{type(exc).__name__}: {exc}"
            state["last_error"] = {"at": now, "message": hardware_error[:500]}
            state["hw_fail"] = {"level": target_level, "at": now}
            return False, hardware_error

    def apply_event(
        self,
        source: str,
        session_id: str,
        level: str,
        label: str | None = None,
        ttl: int | None = None,
        expected_label: str | None = None,
    ) -> dict:
        if level not in LEVELS:
            raise ValueError(f"未知灯态：{level}")
        if ttl is not None and (not isinstance(ttl, int) or isinstance(ttl, bool)):
            raise ValueError("ttl 必须是整数秒")
        if ttl is not None and ttl > MAX_STATE_TIMESTAMP:
            raise ValueError("ttl 过大，到期时间不能超过 9999 年底")
        source = (source or "unknown").strip()[:64]
        session_id = (session_id or "unknown").strip()[:128]
        key = f"{source}:{session_id}"

        # 配置在锁外读取：配置文件再怪（管道、超大、损坏）也不会占住状态锁。
        cfg = load_config(self.config_path)
        with self.store.locked():
            state = self.store.load_locked()
            now = self.store.clock()
            prune_expired(state, now)
            state["revision"] = int(state.get("revision", 0)) + 1
            items = state.setdefault("items", {})
            applied_level = (state.get("applied") or {}).get("level", "off")

            if level == "off":
                # 工具结束只清除同名工具产生的提醒，避免误清其他工具的提醒。
                # PermissionRequest 不含 tool_use_id，同名并行请求只能按名称匹配。
                current = items.get(key)
                if (
                    expected_label is None
                    or current is None
                    or current.get("label") == expected_label
                ):
                    items.pop(key, None)
            else:
                if ttl is None:
                    ttl = DEFAULT_TTLS[level]
                expires_at = None
                if ttl > 0:
                    if now > MAX_STATE_TIMESTAMP - ttl:
                        raise ValueError("ttl 过大，到期时间不能超过 9999 年底")
                    expires_at = now + ttl
                existing = items.get(key)
                effective_label = label
                if (
                    effective_label is None
                    and existing is not None
                    and existing.get("level") == level
                ):
                    effective_label = existing.get("label")
                items[key] = {
                    "source": source,
                    "session_id": session_id,
                    "level": level,
                    "label": (effective_label or "")[:120],
                    "revision": int(state["revision"]),
                    "updated_at": now,
                    "expires_at": expires_at,
                }

            aggregate = aggregate_level(items, now)
            dnd_active = is_in_dnd(cfg, now)
            if dnd_active:
                effective_level = "off"
                need_output = not _quiet_done(state, cfg, now)
            else:
                effective_level = aggregate
                need_output = effective_level != applied_level or level != "off"
            if need_output and _cooldown_active(state, effective_level, now):
                need_output = False
            hardware_ok = True
            hardware_error = None
            if need_output:
                hardware_ok, hardware_error = self._write_hardware(
                    state, effective_level, now, dnd_active
                )

            self.store.save_locked(state)
            return {
                "source": source,
                "session_id": session_id,
                "level": level,
                "aggregate": aggregate,
                "effective_level": effective_level,
                "dnd_active": dnd_active,
                "hardware_ok": hardware_ok,
                "hardware_error": hardware_error,
                "revision": state["revision"],
            }

    def sync(self) -> dict:
        """让灯与「当前状态 + 免打扰设置」一致，总是写一次硬件。

        供 launchd 定时任务和手动恢复使用：免打扰开始时关灯；结束时如果还有
        未过期的提醒就重新点亮；拔插灯后也可用它把灯拉回正确状态。
        不受 hook 路径的失败冷却限制，失败也可以由下一次触发补跑。
        """
        cfg, config_warning = read_config(self.config_path)
        with self.store.locked():
            state = self.store.load_locked()
            now = self.store.clock()
            pruned = prune_expired(state, now)
            items = state.setdefault("items", {})
            aggregate = aggregate_level(items, now)
            dnd_active = is_in_dnd(cfg, now)
            effective_level = "off" if dnd_active else aggregate
            hardware_ok, hardware_error = self._write_hardware(
                state, effective_level, now, dnd_active
            )
            # sync 是显式同步，只要跑过就递增 revision，便于外部轮询感知。
            state["revision"] = int(state.get("revision", 0)) + 1
            self.store.save_locked(state)
            return {
                "aggregate": aggregate,
                "effective_level": effective_level,
                "dnd_active": dnd_active,
                "dnd": cfg.get("dnd") or {},
                "config_warning": config_warning,
                "hardware_ok": hardware_ok,
                "hardware_error": hardware_error,
                "revision": state.get("revision", 0),
            }

    def clear_all(self) -> dict:
        """清空所有会话并真正关灯（无条件写一次硬件，如实回报结果）。"""
        cfg = load_config(self.config_path)
        with self.store.locked():
            state = self.store.load_locked()
            now = self.store.clock()
            state["revision"] = int(state.get("revision", 0)) + 1
            state["items"] = {}
            hardware_ok, hardware_error = self._write_hardware(
                state, "off", now, is_in_dnd(cfg, now)
            )
            self.store.save_locked(state)
            return {
                "aggregate": "off",
                "effective_level": "off",
                "dnd_active": is_in_dnd(cfg, now),
                "hardware_ok": hardware_ok,
                "hardware_error": hardware_error,
                "revision": state["revision"],
            }

    def status(self) -> dict:
        state = self.store.read()
        now = self.store.clock()
        cfg, config_warning = read_config(self.config_path)
        dnd_cfg = cfg.get("dnd") or {}
        dnd_active = is_in_dnd(cfg, now)
        aggregate = aggregate_level(state.get("items", {}), now)
        items = []
        for key, item in sorted(state.get("items", {}).items()):
            expires_at = item.get("expires_at")
            items.append(
                {
                    "key": key,
                    "source": item.get("source"),
                    "session_id": item.get("session_id"),
                    "level": item.get("level"),
                    "label": item.get("label", ""),
                    "remaining_seconds": (
                        max(0, int(expires_at - now)) if expires_at else None
                    ),
                }
            )
        return {
            "aggregate": aggregate,
            "effective_level": "off" if dnd_active else aggregate,
            "dnd": {
                "enabled": bool(dnd_cfg.get("enabled", False)),
                "start": dnd_cfg.get("start"),
                "end": dnd_cfg.get("end"),
                "active": dnd_active,
            },
            "config_path": str(self.config_path or default_config_path()),
            "config_warning": config_warning,
            "items": items,
            "applied": state.get("applied", {"level": "off"}),
            "last_error": state.get("last_error"),
            "revision": state.get("revision", 0),
        }
