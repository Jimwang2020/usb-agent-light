#!/usr/bin/env python3
"""Offline checks that must pass before publishing the public repository."""

from __future__ import annotations

import ast
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP_PARTS = {".git", "__pycache__", ".venv", "venv", "build", "dist"}
FORBIDDEN = (
    "/Users/" + "jim",
    "AI" + "Work",
    "usb-" + "usb-",
    "agent_" + "alert",
    "AGENT_" + "ALERT_",
    "local.agent-" + "alert",
    "Mag" + "pie",
    "192." + "168.",
    "100.79." + "228.63",
    "100.77." + "69.69",
)
PLACEHOLDER = re.compile(r"\{\{[A-Z][A-Z0-9_]*_[a-z0-9]+\}\}")
LEGACY_PORT = re.compile(r"\bAGENT_" + r"LIGHT_PORT\b")
REQUIRED = (
    "LICENSE",
    "README.md",
    "README.zh-CN.md",
    "SECURITY.md",
    "CONTRIBUTING.md",
    "docs/protocol.md",
    "docs/claude-code.md",
    "spec/specs/SPEC-001.md",
    ".github/workflows/tests.yml",
)


def text_files() -> list[Path]:
    result = []
    for path in ROOT.rglob("*"):
        if not path.is_file() or path.is_symlink():
            continue
        if any(
            part in SKIP_PARTS or part.endswith(".egg-info")
            for part in path.relative_to(ROOT).parts
        ):
            continue
        if path.suffix in (".pyc", ".png", ".jpg", ".jpeg", ".gif"):
            continue
        result.append(path)
    return sorted(result)


def source_version() -> str:
    path = ROOT / "src" / "usb_agent_light" / "__init__.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "__version__" for t in node.targets)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            return node.value.value
    raise ValueError("__version__ is not a literal string")


def text_errors(relative: Path | str, text: str) -> list[str]:
    errors = []
    for marker in FORBIDDEN:
        if marker in text:
            errors.append(f"private/legacy marker {marker!r} in {relative}")
    if LEGACY_PORT.search(text):
        errors.append(f"legacy port variable in {relative}")
    match = PLACEHOLDER.search(text)
    if match:
        errors.append(f"unresolved placeholder in {relative}: {match.group(0)}")
    return errors


def check() -> list[str]:
    errors = []
    for name in REQUIRED:
        if not (ROOT / name).is_file():
            errors.append(f"missing required file: {name}")

    files = text_files()
    for path in files:
        relative = path.relative_to(ROOT)
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        errors.extend(text_errors(relative, text))

    try:
        version = source_version()
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        if f"## {version}" not in changelog:
            errors.append(f"CHANGELOG.md has no entry for {version}")
    except (OSError, ValueError, SyntaxError) as exc:
        errors.append(f"version check failed: {exc}")

    for name in ("usb-agent-light", "usb-agent-light-install-hooks"):
        path = ROOT / "bin" / name
        if not os.access(path, os.X_OK):
            errors.append(f"launcher is not executable: {path}")

    return errors


def main() -> int:
    errors = check()
    for error in errors:
        print(f"ERROR: {error}", file=sys.stderr)
    if errors:
        return 1
    print(f"Public release checks passed: {len(text_files())} files, version {source_version()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
