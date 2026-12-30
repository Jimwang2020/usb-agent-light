# Changelog

## 0.1.0 — 2026-12-30

- First independent public release.
- Added dependency-free CH340 USB lamp control with safe discovery, CRC generation, exact echo validation, and bounded retries.
- Added red/yellow/green/off CLI states and pseudo-terminal round-trip tests.
- Added per-session event aggregation, expiration, state locking, atomic persistence, and hardware-failure cooldown. Expiration is applied by later events or `sync`, not by a background real-time lamp scheduler.
- Hardened serial reads, exact echo checks, state recovery, explicit-port propagation, non-finite duration rejection, and timer rollback after pre-release review.
- Added Claude Code hooks, including tool-use failure cleanup, with a dry-run, backup-preserving installer and removal support.
- Added quiet hours and an optional calendar-based macOS `launchd` timer.
- Added English and Chinese documentation, verified protocol notes, CI, contribution guidance, and the MIT license.

Real-hardware verification: two units of the documented lamp model on macOS. Linux CI and explicit-port support do not constitute real-lamp verification.
