# Worklog

## 2026-12-30 · First public open-source package

- Created a fresh `usb-agent-light` repository around the tested USB driver, Claude Code hooks, multi-session state, quiet hours, and timer logic.
- Renamed the package, CLI, environment variables, configuration/state paths, and `launchd` label; removed private absolute paths and internal operational material.
- Chose a narrow hardware-compatibility claim, fresh public history, and the MIT license. Existing local production integrations remain unchanged.
- Added bilingual documentation, protocol observations, SPEC-001, ADR-001, and macOS/Linux CI.

Remaining verification: real hardware on Linux, Windows support, and additional lamp models are not claimed by this release.

## 2026-12-30 · Pre-release review and hardening

- Addressed all ten important review findings: bounded serial reads, whitelisted writes, exact echoes, explicit-port propagation, finite test durations, structured state recovery, clean device errors, and timer rollback/status handling.
- Documented that state TTL is not a real-time hardware scheduler; expiration is applied by later events or `sync`, without adding a daemon.
- Added eleven focused regression tests. Python 3.13 runs all 160 tests successfully; source compilation, a temporary-venv package install, both console commands, release hygiene, local security checks, and Trivy secret scanning also pass.
- All tests used temporary directories, fake hardware, or pseudo-terminals. No real lamp, production integration, Claude Code settings, or real `launchd` job was changed.

## 2026-12-30 · Final review sign-off

- Follow-up review closed the remaining DND port-preservation, malformed-label, oversized-timestamp, and TTL writer/reader boundary cases. The final reviewer found no remaining important issues.
- The final suite is 164 tests, all passing on Python 3.13. Source compilation, release hygiene, and temporary-venv packaging checks remain required before the public push.
- GitHub publication, CI results, and the Release URL are recorded separately after they actually occur.

## 2026-12-30 · GitHub repository created, code push blocked

- Created `https://github.com/Jimwang2020/usb-agent-light` as a public repository and verified `private=false`; the only configured remote is `github`.
- `git-push-all` could not complete the code push. HTTPS reads, HTTP/1.1 responses, and the `gh` credential helper work, but HTTPS writes fail; SSH is also unavailable. The remote repository remains empty.
- Stopped retrying after diagnosis. No GitHub Actions run or Release was created, and draft documentation-site pages were withdrawn rather than published against an empty repository.
- Local commits `d24018a` and `50f9a68` preserve the complete reviewed v0.1.0 source. Existing production lamp control remains unchanged.

## 2026-12-30 · Public repository and v0.1.0 release completed

- The first push failure was traced to the GitHub OAuth token lacking `workflow` scope, not a code defect. After Jim approved and completed the scope addition, `git-push-all` succeeded (1 success, 0 skipped).
- All four GitHub Actions jobs passed on macOS and Ubuntu with Python 3.10 and 3.13 (run `52730734449`).
- Published GitHub Release `v0.1.0`: https://github.com/Jimwang2020/usb-agent-light/releases/tag/v0.1.0 . The remote repository is Public and contains the reviewed source.
