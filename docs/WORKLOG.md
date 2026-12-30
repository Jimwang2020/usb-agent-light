# Worklog

## 2026-12-30 · First public open-source package

- Created a fresh `usb-agent-light` repository around the tested USB driver, Claude Code hooks, multi-session state, quiet hours, and timer logic.
- Renamed the package, CLI, environment variables, configuration/state paths, and `launchd` label; removed private absolute paths and internal operational material.
- Chose a narrow hardware-compatibility claim, fresh public history, and the MIT license. Existing local production integrations remain unchanged.
- Added bilingual documentation, protocol observations, SPEC-001, ADR-001, and macOS/Linux CI.

Remaining verification: real hardware on Linux, Windows support, and additional lamp models are not claimed by this release.
