"""Detect pytest commands and pull failed test node IDs out of their output."""

from __future__ import annotations

import re
from typing import Iterable

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_NODE = r"(?P<node>[^\s:]+(?:::[^\s\[:]+)+(?:\[[^\]]*\])?)"
_SUMMARY_RE = re.compile(rf"^(?:FAILED|ERROR) {_NODE}(?: - .*)?$")
_VERBOSE_RE = re.compile(rf"^{_NODE} (?:FAILED|ERROR)(?:\s.*)?$")
_SHELL_PYTEST_RE = re.compile(r"(?<![\w.-])(?:pytest|py\.test)(?![\w-])")
_PYTEST_NAMES = ("pytest", "py.test")


def _program_name(arg: str) -> str:
    name = re.split(r"[\\/]", arg)[-1].lower()
    for suffix in (".exe", ".cmd", ".bat"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def is_pytest_command(command: list[str]) -> bool:
    """pytest / py.test / "python -m pytest" / a shell string that runs pytest."""
    if len(command) == 1 and any(ch.isspace() for ch in command[0]):
        return _SHELL_PYTEST_RE.search(command[0]) is not None
    for index, arg in enumerate(command):
        if _program_name(arg) in _PYTEST_NAMES:
            return True
        if arg == "-m" and index + 1 < len(command) and command[index + 1] in _PYTEST_NAMES:
            return True
    return False


def failed_test_from_line(line: str) -> str | None:
    """Node ID from a FAILED/ERROR summary line or a verbose result line, else None."""
    text = _ANSI_RE.sub("", line).rstrip()
    match = _SUMMARY_RE.match(text) or _VERBOSE_RE.match(text)
    return match.group("node") if match else None


def collect_failed_tests(lines: Iterable[str]) -> list[str]:
    """Failed test node IDs in first-seen order, without duplicates."""
    seen: dict[str, None] = {}
    for line in lines:
        node = failed_test_from_line(line)
        if node is not None:
            seen.setdefault(node, None)
    return list(seen)
