"""USB 三色灯串口控制。

只实现同款 CH340 三色灯实测过的直接控制命令：
4800、8N1、站号 01、寄存器 00C2、Modbus CRC16。
"""

from __future__ import annotations

import glob
import os
import select
import termios
import time
from typing import Iterable

BAUD_RATE = 4800
STATION = 0x01
REGISTER = 0xC2
DEFAULT_TIMEOUT = 0.6
MAX_RETRIES = 1

# 实灯验证过的状态。0060 只回显不执行，不能用于关灯。
STATE_CODES = {
    "red": 0x0031,      # 红灯快闪
    "yellow": 0x0022,   # 黄灯慢闪
    "green": 0x0013,    # 绿灯常亮
    "off": 0x0061,      # 灭灯并关蜂鸣
}

STATE_LABELS = {
    "red": "红灯快闪",
    "yellow": "黄灯慢闪",
    "green": "绿灯常亮",
    "off": "灭灯",
}

PORT_PATTERNS = (
    "/dev/cu.usbserial-*",
    "/dev/cu.wchusbserial*",
)


class LightError(RuntimeError):
    """灯控基类异常。"""


class LightNotFound(LightError):
    """没有找到可用串口。"""


class LightAmbiguous(LightError):
    """候选串口不唯一。"""


class LightProtocolError(LightError):
    """串口回显缺失或不匹配。"""


def crc16_modbus(data: bytes) -> bytes:
    """返回 Modbus RTU CRC16，线上低字节在前。"""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return bytes((crc & 0xFF, (crc >> 8) & 0xFF))


def build_frame(value: int, station: int = STATION) -> bytes:
    """构造写 00C2 寄存器的 8 字节直接控制帧。"""
    if not 0 <= value <= 0xFFFF:
        raise ValueError("寄存器值超出 16 位范围")
    body = bytes(
        (station, 0x06, 0x00, REGISTER, (value >> 8) & 0xFF, value & 0xFF)
    )
    return body + crc16_modbus(body)


def discover_port(
    explicit: str | None = None,
    env: dict[str, str] | None = None,
) -> str:
    """寻找唯一的 USB 串口。

    优先级：显式参数 > USB_AGENT_LIGHT_PORT > 唯一匹配候选。
    0 个或多个候选都拒绝，避免把命令发给错误设备。
    """
    if explicit:
        if not os.path.exists(explicit):
            raise LightNotFound(f"指定的串口不存在：{explicit}")
        return explicit

    environ = os.environ if env is None else env
    from_env = environ.get("USB_AGENT_LIGHT_PORT")
    if from_env:
        if not os.path.exists(from_env):
            raise LightNotFound(f"USB_AGENT_LIGHT_PORT 指向的串口不存在：{from_env}")
        return from_env

    candidates: list[str] = []
    for pattern in PORT_PATTERNS:
        candidates.extend(glob.glob(pattern))
    candidates = sorted(set(candidates))

    if not candidates:
        raise LightNotFound(
            "没有找到 USB 串口。请检查灯的数据线、转接头和电源；"
            "如已知端口，可设置 USB_AGENT_LIGHT_PORT。"
        )
    if len(candidates) > 1:
        joined = "、".join(candidates)
        raise LightAmbiguous(
            f"找到多个候选串口：{joined}。为避免点错设备，请用 "
            "USB_AGENT_LIGHT_PORT 明确指定。"
        )
    return candidates[0]


class UsbLight:
    """一个最小的 USB 灯串口会话。"""

    def __init__(
        self,
        port: str | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        retries: int = MAX_RETRIES,
    ) -> None:
        self.port_arg = port
        self.timeout = timeout
        self.retries = max(0, retries)
        self.port: str | None = None
        self.fd: int | None = None
        self.saved_attrs = None

    def __enter__(self) -> "UsbLight":
        self.open()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def open(self) -> None:
        if self.fd is not None:
            return
        self.port = discover_port(self.port_arg)
        try:
            fd = os.open(self.port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        except OSError as exc:
            raise LightError(f"打不开串口 {self.port}：{exc}") from exc
        try:
            self.saved_attrs = termios.tcgetattr(fd)
            self._configure(fd)
        except (OSError, termios.error) as exc:
            os.close(fd)
            raise LightError(f"配置串口 {self.port} 失败：{exc}") from exc
        self.fd = fd

    def close(self) -> None:
        """关闭串口，不自动改变灯态；设备中途拔出也转换成 LightError。"""
        if self.fd is None:
            return
        fd, attrs = self.fd, self.saved_attrs
        self.fd = None
        self.saved_attrs = None
        try:
            if attrs is not None:
                termios.tcsetattr(fd, termios.TCSANOW, attrs)
        except (OSError, termios.error) as exc:
            raise LightError(f"恢复串口设置失败：{exc}") from exc
        finally:
            try:
                os.close(fd)
            except OSError:
                pass

    @staticmethod
    def _configure(fd: int) -> None:
        attrs = termios.tcgetattr(fd)
        attrs[0] = 0  # 原始输入
        attrs[1] = 0  # 原始输出
        attrs[3] = 0  # 无回显、无规范模式、无信号
        attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
        attrs[4] = termios.B4800
        attrs[5] = termios.B4800
        attrs[6][termios.VMIN] = 0
        attrs[6][termios.VTIME] = 0
        termios.tcsetattr(fd, termios.TCSANOW, attrs)
        termios.tcflush(fd, termios.TCIOFLUSH)

    def _write_all(self, frame: bytes, timeout: float = 0.8) -> None:
        if self.fd is None:
            raise LightError("串口尚未打开")
        view = memoryview(frame)
        deadline = time.monotonic() + timeout
        while view:
            try:
                written = os.write(self.fd, view)
            except BlockingIOError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("串口写入超时")
                select.select([], [self.fd], [], remaining)
                continue
            if written <= 0:
                raise OSError("串口写入返回 0")
            view = view[written:]
        # macOS 的 tcdrain 在部分设备上可能无界阻塞；按波特率估算发送时间，
        # 给驱动一个有限的排空窗口即可，随后由读取超时处理响应。
        frame_seconds = len(frame) * 10 / BAUD_RATE
        time.sleep(min(0.1, frame_seconds + 0.02))

    def _read_response(self, timeout: float | None = None) -> bytes:
        """Read a bounded response with both idle and non-extendable total deadlines."""
        if self.fd is None:
            raise LightError("串口尚未打开")
        total_timeout = self.timeout if timeout is None else timeout
        deadline = time.monotonic() + total_timeout
        data = bytearray()
        idle_deadline: float | None = None
        max_response_bytes = 64
        while len(data) < max_response_bytes:
            now = time.monotonic()
            active_deadline = min(deadline, idle_deadline or deadline)
            remaining = active_deadline - now
            if remaining <= 0:
                break
            readable, _, _ = select.select([self.fd], [], [], remaining)
            if not readable:
                break
            try:
                chunk = os.read(self.fd, max_response_bytes - len(data))
            except BlockingIOError:
                continue
            if not chunk:
                break
            data.extend(chunk)
            # 新数据只允许设置较短的空闲截止，绝不能延长总截止时间。
            idle_deadline = min(deadline, time.monotonic() + 0.15)
        return bytes(data)

    def send_value(self, value: int) -> tuple[bytes, bytes]:
        """发送四种公开灯态之一，并要求设备的 8 字节回显完全一致。"""
        if not isinstance(value, int) or isinstance(value, bool) or value not in STATE_CODES.values():
            raise ValueError("只允许发送 red/yellow/green/off 四种公开灯态")
        frame = build_frame(value)
        last_error: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                if self.fd is None:
                    raise LightError("串口尚未打开")
                termios.tcflush(self.fd, termios.TCIOFLUSH)
                self._write_all(frame)
                response = self._read_response()
                if not response:
                    raise LightProtocolError("串口没有回显")
                if response != frame:
                    raise LightProtocolError(
                        f"回显与请求不完全一致：请求 {frame.hex(' ').upper()}，"
                        f"收到 {response.hex(' ').upper()}"
                    )
                return frame, response
            except (LightProtocolError, TimeoutError, OSError) as exc:
                last_error = exc
                if attempt < self.retries:
                    time.sleep(0.1)
        raise LightProtocolError(f"命令发送失败：{last_error}")

    def set_state(self, state: str) -> None:
        if state not in STATE_CODES:
            raise ValueError(f"未知状态：{state}；可选 {', '.join(STATE_CODES)}")
        self.send_value(STATE_CODES[state])

    def test_sequence(self, duration: float = 3.0) -> Iterable[str]:
        """依次播放红快闪、黄慢闪、绿常亮，最后关灯。"""
        try:
            for state in ("red", "yellow", "green"):
                self.set_state(state)
                yield state
                time.sleep(duration)
        finally:
            self.set_state("off")
