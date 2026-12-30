# USB Agent Light · USB 三色提醒灯

[English README](README.md) · [硬件协议](docs/protocol.md) · [Claude Code 接入](docs/claude-code.md)

把兼容的 CH340 USB 三色灯变成编程 Agent 的实体状态灯：需要处理时亮红灯，等待回答时亮黄灯，本轮完成时亮绿灯。

| 灯语 | 含义 |
|---|---|
| 红灯快闪 | 权限确认、接口失败等需要人工处理 |
| 黄灯慢闪 | 正在等待普通回答 |
| 绿灯常亮 | 本轮回答完成，可以查看 |
| 灭灯 | 没有有效提醒 |

项目包含零第三方依赖的 Python 命令行、Claude Code hooks、多会话优先级聚合、提醒过期和夜间免打扰。不开网络服务、不收集使用数据、不需要常驻进程。

> ⚠️ **先核对硬件**：CH340 只是常见的 USB 转串口芯片，不代表插上任何 CH340 设备都能用，更不能对不明串口设备试发命令。首版只保证下文记录的同款协议灯。

## 硬件与系统

- USB 芯片：CH340，VID `0x1A86`、PID `0x7523`。
- 串口：`4800 8N1`；站号 `01`；功能码 `06`；寄存器 `00C2`；Modbus CRC16。
- 已在 macOS 上用两盏同型号实灯验证。
- Linux 跑自动测试，可尝试用 `--port /dev/ttyUSB0` 明确指定串口；尚未做实灯验证。
- Windows 首版不支持。
- 外观相同或芯片相同，不代表协议相同。购买和排查前先看[硬件协议](docs/protocol.md)。

## 快速开始

需要 macOS、Python 3.10 或更新版本，不需要安装第三方 Python 包。

```bash
git clone https://github.com/Jimwang2020/usb-agent-light.git
cd usb-agent-light

./bin/usb-agent-light discover   # 找灯
./bin/usb-agent-light test       # 红 → 黄 → 绿 → 灭
```

默认夜间 `23:00–07:00` 免打扰。时段内做手动测试要加 `--force`，测完执行 `./bin/usb-agent-light set off`。

找不到串口或同时找到多个候选时，明确指定，不让程序猜：

```bash
./bin/usb-agent-light --port /dev/cu.usbserial-1234 set green
# 也可以
USB_AGENT_LIGHT_PORT=/dev/cu.usbserial-1234 ./bin/usb-agent-light set green
```

## 常用命令

```bash
./bin/usb-agent-light set red
./bin/usb-agent-light set yellow
./bin/usb-agent-light set green
./bin/usb-agent-light set off

./bin/usb-agent-light status
./bin/usb-agent-light status --json
./bin/usb-agent-light sync
./bin/usb-agent-light clear
```

- `set`：直接控制硬件，主要用于测试。
- `event`：记录某个 Agent 会话的提醒，并按优先级点灯。
- `sync`：按当前记录重新输出，拔插 USB 后可用它恢复。
- `clear`：清空全部会话记录并关灯。

## 接入 Claude Code

建议使用当前版本；完整的 `Interrupt` 中断清灯需要 Claude Code 2.1.335 或更新版本。先看会改什么，再安装：

```bash
./bin/usb-agent-light-install-hooks --dry-run
./bin/usb-agent-light-install-hooks
```

安装器只往 `~/.claude/settings.json` 增加本项目的命令处理器，不改模型、权限和其他 hooks，写入前自动留下带时间戳的备份。

```bash
./bin/usb-agent-light-install-hooks --remove   # 移除本项目 hooks
```

hooks 始终退出 `0`，绝不替用户批准或拒绝权限。事件对应关系见 [Claude Code 接入说明](docs/claude-code.md)。

## 接入其他 Agent

只要能执行本地命令，就能接入：

```bash
./bin/usb-agent-light event \
  --source my-agent --session demo --level red --label "需要确认"

./bin/usb-agent-light event \
  --source my-agent --session demo --level off
```

优先级固定为 **红＞黄＞绿＞灭**，一个会话不会误清另一个会话的红灯。默认有效期：红灯 2 小时、黄灯 30 分钟、绿灯 10 分钟；可用 `--ttl` 调整。

有效期到点只会把记录标为过期，不是实灯定时器。实灯保持上一次输出，直到下一次事件或 `sync` 时才应用过期后的状态；程序不会为到期提醒另开常驻进程。

## 夜间免打扰

```bash
./bin/usb-agent-light dnd                 # 查看
./bin/usb-agent-light dnd 22:30-06:30     # 修改时段
./bin/usb-agent-light dnd off             # 临时关闭
./bin/usb-agent-light dnd on              # 重新开启
```

时段内提醒照常记录，但灯保持熄灭。macOS 可选装一个按日历触发的 `launchd` 任务，在开始时关灯、结束后恢复仍未过期的提醒：

```bash
./bin/usb-agent-light timer install --dry-run
./bin/usb-agent-light timer install
./bin/usb-agent-light timer status
./bin/usb-agent-light timer remove
```

它不包含 `KeepAlive`、轮询或常驻后台进程。

## 本地开发

```bash
PYTHONPATH="$PWD/src" python3 -m unittest discover -s tests -v
python3 -m compileall -q src
python3 tools/release_check.py
```

测试只使用临时目录、假硬件和伪串口，不得触碰真实灯、真实 Claude Code 设置或真实 `launchd` 任务。

欢迎贡献，先读 [CONTRIBUTING.md](CONTRIBUTING.md)；安全问题见 [SECURITY.md](SECURITY.md)。

## 许可证

[MIT](LICENSE) © 2026 Jimwang2020
