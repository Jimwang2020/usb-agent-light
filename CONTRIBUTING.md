# Contributing

Thank you for improving USB Agent Light.

## Start small

- Open an issue describing the problem and the proposed behavior before a large redesign.
- Keep the first release standard-library-only and local-only.
- Update `spec/specs/` whenever behavior, commands, or acceptance criteria change.
- Add a regression test for every bug fix.

## Tests

```bash
PYTHONPATH="$PWD/src" python3 -m unittest discover -s tests -v
python3 -m compileall -q src
python3 tools/release_check.py
```

Tests must use temporary directories, fake hardware, or pseudo-terminals. Never point automated tests at a real lamp, real Claude Code settings, or real `launchd` jobs.

## Hardware contributions

Do not guess commands. For a new compatibility claim, include:

- USB VID/PID and a useful device description;
- operating system and Python version;
- exact serial parameters and frame;
- expected and actual response;
- whether the result came from a unit test, pseudo-terminal, or real hardware;
- confirmation that the lamp and buzzer were turned off after testing.

Never attach credentials, private conversation content, personal paths, or internal service addresses.

## Commit style

Use concise commit messages with `feat:`, `fix:`, `docs:`, or `chore:` where applicable. Keep code, tests, and the relevant spec in the same change.
