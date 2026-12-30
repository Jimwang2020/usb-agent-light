# Security policy

## Supported version

Security fixes are applied to the latest `main` branch. There is no long-term support branch yet.

## Reporting

Prefer GitHub's private vulnerability reporting for this repository when available. Do not include passwords, tokens, private conversation content, personal paths, or internal addresses in a public issue.

Useful reports include the affected command or function, reproduction steps using temporary directories or fake hardware, expected behavior, and actual behavior.

## Security boundaries

- The tool intentionally writes only a small whitelist of serial commands. Do not expand it to arbitrary register writes.
- Automatic discovery refuses ambiguous devices. Explicitly selecting an unknown serial device is outside the safe use case.
- Claude Code hooks must always exit `0`, never make permission decisions, and never log prompt or tool-input content.
- Hook installation and the optional macOS timer modify user-level configuration only when the user runs the documented commands.
- There is no network listener, telemetry, or update downloader.

## Scope note

The project has no third-party Python runtime dependencies. Automated dependency scanners therefore may have no dependency manifest to inspect; that is not equivalent to a guarantee that the source has no vulnerabilities.
