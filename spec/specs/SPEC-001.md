# SPEC-001 · USB Agent Light first public release

Date: 2026-12-30

## Goal

Publish a clean, independently usable open-source project for controlling one verified model of CH340 USB three-color tower light and connecting it to coding-agent status events.

## In scope

- Python 3.10+ command-line tool using only the standard library.
- Direct hardware states: red fast blink, yellow slow blink, green steady, and off.
- Safe serial discovery, explicit port override, bounded I/O, CRC generation, and exact echo validation.
- Per-source/per-session event state, priority aggregation, labels, expiration, and hardware-failure cooldown.
- Claude Code hook mapping and an installer that preserves unrelated settings and creates backups.
- Quiet hours, cross-midnight windows, manual override, and optional macOS calendar-based synchronization.
- English and Chinese user documentation, protocol notes, automated tests, and MIT licensing.

## Explicitly out of scope

- Windows hardware support.
- A claim of real-hardware verification on Linux.
- Generic support for every CH340 serial device or visually similar tower light.
- Buzzer/PWM commands in the public CLI; existing observations are documentation only.
- A graphical application, web service, telemetry, cloud account, or daemon.
- Existing private repositories, internal infrastructure documentation, and production client configuration.

## Behavioral contract

### Hardware

- Serial parameters are 4800 8N1, station `01`, function `06`, register `00C2`.
- The four state values are red `0031`, yellow `0022`, green `0013`, and off `0061`.
- `0060` must not be used as off because the tested lamps echoed it without turning off.
- Zero or multiple automatic port candidates are errors. An explicit missing port is also an error.
- A write is successful only after an exact request echo. Retry at most once.

### State

- Priority is red > yellow > green > off.
- State keys are source plus session. One session cannot clear another session's alert.
- A tool completion or tool-use failure clears only an alert with the matching tool label. This is name-based, best-effort matching because permission events do not provide a tool-use ID.
- Default lifetimes: red 7200 seconds, yellow 1800 seconds, green 600 seconds.
- State writes are locked and atomic; directories are `0700`, state files `0600`.
- Hardware failures are recorded and do not escape through the hook path.

### Claude Code hooks

- The installer has dry-run and removal modes and preserves unrelated model, permission, and hook settings.
- Hook execution always exits `0`, writes no decision to stdout, and never logs prompt or tool-input content.
- Supported event mapping, including `PostToolUseFailure`, is documented in `docs/claude-code.md`; unknown events are ignored.
- Full `Interrupt` handling requires Claude Code 2.1.335 or newer. `PermissionDenied` must not be described as covering every manual or rule-based rejection.

### Quiet hours

- Default window: `[23:00, 07:00)` local time.
- Missing or invalid configuration falls back safely to the default enabled window with a warning where appropriate.
- Events during quiet hours update state but do not light the lamp. The first event in each window attempts one off command.
- `sync` always writes the effective hardware state and is not subject to the failure cooldown.
- Manual non-off `set` and `test` require `--force` during quiet hours; off is always allowed.
- The optional macOS timer runs at window start, two minutes later, and window end. It uses neither `KeepAlive` nor `RunAtLoad`.

## Acceptance criteria

1. All unit tests pass with no real lamp, settings, state, or `launchd` access.
2. Source compilation succeeds.
3. README quick-start commands match the actual command names.
4. The repository contains no personal absolute paths, internal service addresses, credentials, tokens, or private work logs.
5. Hardware support and unverified platforms are described without overclaiming.
6. The MIT license and security/contribution guidance are present.
7. GitHub Actions runs the unit suite on macOS and Linux with the declared Python versions.
8. Public publication is recorded separately from this specification's completion.
