# AGENTS.md

## Project goal

Provide a small, local, dependency-free tool that turns a compatible CH340 USB three-color lamp into a status indicator for Claude Code and other coding agents.

## Non-negotiable rules

- The version has one source of truth: `src/usb_agent_light/__init__.py`.
- Changes to behavior, interfaces, hardware commands, or acceptance criteria must update the matching `spec/specs/SPEC-*.md` in the same commit. ADRs are append-only.
- Only send whitelisted values to register `00C2`. Never send arbitrary values, change the station or baud rate, or write unknown registers.
- CH340's VID/PID is not sufficient proof of compatibility. Automatic discovery must refuse zero or ambiguous candidates rather than guess.
- Serial operations need finite timeouts and exact echo validation. Hardware experiments must turn the lamp and buzzer off in a `finally` path.
- Tests and experiments must redirect `USB_AGENT_LIGHT_STATE_DIR` and `USB_AGENT_LIGHT_CONFIG` to temporary directories. They must not touch a real lamp, real Claude Code settings, or real `launchd` jobs.
- Claude Code hooks only record and display state. They always exit `0`, never emit permission or stop decisions, and never log prompts or tool input.
- State and configuration files use atomic writes, file locks, and restrictive permissions. Preserve this behavior.
- No telemetry, network listener, or background polling service.
- Do not add a third-party runtime dependency without first discussing why the standard library is insufficient.
- A completed spec does not mean a release has been published. Record releases in `CHANGELOG.md` and GitHub Releases.

## Local checks

```bash
PYTHONPATH="$PWD/src" python3 -m unittest discover -s tests -v
python3 -m compileall -q src
python3 tools/release_check.py
```

Run all three before every commit. CI must pass on all configured Python and operating-system combinations before release.

## Hardware claims

Distinguish clearly among:

1. frame/unit tests;
2. pseudo-terminal round trips;
3. real-hardware verification.

Never present the first two as real-lamp verification. Record the hardware identity, protocol, operating system, and observed result for every new compatibility claim.
