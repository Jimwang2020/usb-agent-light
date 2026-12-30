# USB Agent Light

[中文说明](README.zh-CN.md) · [Protocol](docs/protocol.md) · [Claude Code setup](docs/claude-code.md)

Turn a compatible CH340 USB three-color tower light into a physical status indicator for Claude Code and other coding agents.

- **Red, fast blink:** approval or intervention needed
- **Yellow, slow blink:** waiting for an answer
- **Green, steady:** response completed
- **Off:** no active notification

The project includes a dependency-free Python CLI, Claude Code hooks, per-session priority aggregation, expiration, and a quiet-hours schedule. It does not run a network service, collect telemetry, or require a daemon.

> **Hardware warning:** CH340 is a common USB-to-serial chip, not proof that a device is a compatible lamp. Only use the tested protocol described below. Never point this tool at an unknown serial device.

## Tested hardware and platforms

| Item | Status |
|---|---|
| USB chip | CH340, VID `0x1A86`, PID `0x7523` |
| Serial settings | 4800 baud, 8 data bits, no parity, 1 stop bit |
| Protocol | Station `01`, function `06`, register `00C2`, Modbus CRC16 |
| Hardware verification | Two units of the same lamp model on macOS |
| macOS | Tested with real hardware |
| Linux | Unit-tested in CI; use `--port /dev/ttyUSB0` explicitly; real lamp not yet verified |
| Windows | Not supported in this release |

See [the protocol notes](docs/protocol.md) before buying hardware. Lamps with the same appearance or USB chip may use a different protocol.

## Quick start

Requirements: macOS, Python 3.10 or newer, and a compatible lamp. No third-party Python packages are needed.

```bash
git clone https://github.com/Jimwang2020/usb-agent-light.git
cd usb-agent-light

./bin/usb-agent-light discover
./bin/usb-agent-light test
```

The test cycles red → yellow → green and then turns the lamp off. Quiet hours are enabled by default (`23:00–07:00`); during that window, manual tests require `--force`. Turn the lamp off afterwards with `./bin/usb-agent-light set off`.

If automatic discovery finds no port, or finds more than one, specify the port explicitly:

```bash
./bin/usb-agent-light --port /dev/cu.usbserial-1234 set green
# or
USB_AGENT_LIGHT_PORT=/dev/cu.usbserial-1234 ./bin/usb-agent-light set green
```

## Everyday commands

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

`set` controls hardware directly. `event` records an agent session and displays the highest-priority active state. `sync` reapplies the current state, which is useful after reconnecting USB. `clear` removes all session states and turns the lamp off.

## Claude Code integration

Use a current Claude Code release; full `Interrupt` handling requires 2.1.335 or newer. Preview the change first:

```bash
./bin/usb-agent-light-install-hooks --dry-run
./bin/usb-agent-light-install-hooks
```

The installer updates only this project's command handlers in `~/.claude/settings.json`, leaves other settings and hooks intact, and creates a timestamped backup. To remove the integration:

```bash
./bin/usb-agent-light-install-hooks --remove
```

Hooks always exit `0`; they never approve or deny a permission request. See [Claude Code setup and event mapping](docs/claude-code.md).

## Other agents

Any program that can run a local command can emit events:

```bash
./bin/usb-agent-light event \
  --source my-agent --session demo --level red --label "Approval needed"

./bin/usb-agent-light event \
  --source my-agent --session demo --level off
```

Priority is **red > yellow > green > off**. One session cannot clear another session's alert. Default lifetimes are two hours for red, 30 minutes for yellow, and 10 minutes for green.

A lifetime expires the recorded state; it is not a real-time hardware timer. The physical lamp keeps its last output until the next event or `sync` applies the expired state. There is no background expiration daemon.

## Quiet hours

```bash
./bin/usb-agent-light dnd                 # show settings
./bin/usb-agent-light dnd 22:30-06:30     # change the window
./bin/usb-agent-light dnd off             # disable temporarily
./bin/usb-agent-light dnd on              # enable again
```

Events are still recorded during quiet hours, but the lamp stays off. On macOS, an optional calendar-based `launchd` job turns the lamp off at the start and restores still-active alerts at the end:

```bash
./bin/usb-agent-light timer install --dry-run
./bin/usb-agent-light timer install
./bin/usb-agent-light timer status
./bin/usb-agent-light timer remove
```

No `KeepAlive`, polling loop, or background daemon is installed.

## Development

```bash
PYTHONPATH="$PWD/src" python3 -m unittest discover -s tests -v
python3 -m compileall -q src
python3 tools/release_check.py
```

Tests use temporary directories, fake hardware, and pseudo-terminals. They must not touch a real lamp, real Claude Code settings, or a real `launchd` job.

Contributions are welcome; please read [CONTRIBUTING.md](CONTRIBUTING.md). Security notes are in [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE) © 2026 Jimwang2020
