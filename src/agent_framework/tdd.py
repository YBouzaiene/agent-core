"""Test-first (TDD) evidence helpers: fingerprints, red classification, cycle count."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path, PurePosixPath
from typing import Any

from agent_framework.evidence import FILE_EDITS, is_test_path

_SKIPPED_PARTS = frozenset({"__pycache__", ".pytest_cache", ".git", ".venv"})
_NUMBER_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}
_CYCLE = re.compile(
    r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b"
    r"(?:\s+(?:exactly|full|complete|red-green(?:-refactor)?|test-first|tdd))*"
    r"\s+cycles?\b",
    re.IGNORECASE,
)
_NOT_RED = ("modulenotfounderror", "no module named", "in setup", "syntaxerror")
_RED = ("cannot import name", "assertionerror", "fail:")


def fingerprints(workspace: Path, ignore: frozenset[Path] = frozenset()) -> tuple[str, str]:
    """Return (implementation, all-files) content fingerprints; no Git needed."""

    impl = hashlib.sha256()
    every = hashlib.sha256()
    for path in sorted(workspace.rglob("*")):
        relative = path.relative_to(workspace)
        parts = PurePosixPath(relative.as_posix()).parts
        if path.resolve() in ignore:
            continue
        if _SKIPPED_PARTS & set(parts) or path.suffix == ".pyc" or not path.is_file():
            continue
        try:
            data = path.read_bytes()
        except OSError:
            data = b"<unreadable>"
        entry = relative.as_posix().encode() + b"\0" + hashlib.sha256(data).digest()
        every.update(entry)
        if not is_test_path(relative.as_posix()):
            impl.update(entry)
    return impl.hexdigest(), every.hexdigest()


def is_red(result: dict[str, Any]) -> bool:
    """A failing check is red for an assertion or a missing imported name only."""

    code = result.get("exit_code")
    if result.get("timed_out") or type(code) is not int or code == 0:
        return False
    text = f"{result.get('stdout', '')}\n{result.get('stderr', '')}".lower()
    if any(marker in text for marker in _NOT_RED):
        return False
    return any(marker in text for marker in _RED)


def required_cycles(task: str) -> int:
    """Cycle count named near the word cycle(s) in the task; one when none is named."""

    found = _CYCLE.findall(task)
    if not found:
        return 1
    word = found[-1].lower()
    return int(word) if word.isdigit() else _NUMBER_WORDS[word]


def _paths(name: str, arguments: dict[str, Any]) -> list[str]:
    paths = [arguments.get("path", arguments.get("source", ""))]
    if name == "move_path":
        paths.append(arguments.get("destination", ""))
    return paths


class TddState:
    """Evidence of the red/green/refactor cycles of one TDD task."""

    def __init__(self, task: str) -> None:
        self.required = required_cycles(task)
        self.cycles = 0
        self.phase = "idle"  # idle (no red yet), red, green or stale
        self.check: tuple[str, ...] | None = None
        self.impl_at_red = ""
        self.green_all = ""
        self.impl_changed = False
        self.blocked = False
        self.refactor_red = False

    def edit_allowed(self, name: str, arguments: dict[str, Any]) -> bool:
        """Test files may always change; implementation edits need red and no block."""

        if name not in FILE_EDITS:
            return True
        if all(is_test_path(item) for item in _paths(name, arguments)):
            return True
        return self.phase != "idle" and not self.blocked

    def observe(
        self,
        name: str,
        arguments: dict[str, Any],
        result: Any,
        all_before: str,
        all_after: str,
        impl_after: str,
    ) -> None:
        """Update the evidence after one successful tool call."""

        if self.phase == "green" and all_after != self.green_all:
            self.phase = "stale"
        if name in FILE_EDITS and all_before != all_after:
            self._edit(name, arguments, impl_after)
        elif name == "run_command" and all_before == all_after:
            self._command(arguments, result, all_after, impl_after)

    def _edit(self, name: str, arguments: dict[str, Any], impl_after: str) -> None:
        if all(is_test_path(item) for item in _paths(name, arguments)):
            if self.phase in ("green", "stale"):
                self.phase, self.check = "idle", None  # the next cycle needs its own red
            elif self.phase == "red" and self.impl_changed:
                self.blocked = True  # test corrected after an implementation step
            return
        if self.phase == "stale":
            self.blocked = True  # refactor: the check must pass again first
        elif self.phase == "red":
            self.impl_changed = impl_after != self.impl_at_red

    def _command(self, arguments: dict[str, Any], result: Any, all_after: str, impl: str) -> None:
        if not isinstance(result, dict) or arguments.get("purpose") != "verification":
            return
        argv = tuple(arguments["arguments"])
        if result.get("exit_code") == 0:
            self._pass(argv, all_after)
        elif is_red(result):
            self._fail(argv, impl)

    def _pass(self, argv: tuple[str, ...], all_after: str) -> None:
        if self.check is None or argv != self.check:
            return
        if self.phase == "red":
            if not self.impl_changed:
                return
            if not self.refactor_red:
                self.cycles += 1
        self.phase, self.blocked, self.green_all = "green", False, all_after
        self.refactor_red = False

    def _fail(self, argv: tuple[str, ...], impl: str) -> None:
        if self.phase == "idle":
            self.phase, self.check, self.impl_at_red = "red", argv, impl
            self.impl_changed = False
        elif self.phase == "red" and not self.impl_changed:
            self.check = argv  # a later failing command replaces the recorded check
        elif self.phase in ("green", "stale"):
            self.phase, self.impl_at_red = "red", impl  # a refactor broke the check
            self.impl_changed, self.blocked = False, False
            self.refactor_red = True

    def missing(self) -> str | None:
        """What a final answer lacks, or None when the task may finish."""

        if self.phase == "red":
            return "make the recorded check pass again with purpose verification"
        if self.phase in ("idle", "stale") and self.cycles:
            return "run the recorded check again so it passes on the current files"
        if self.cycles < self.required:
            left = self.required - self.cycles
            return f"{left} test-first cycle(s) remain: write a new failing test first"
        return None

    def remindable(self) -> bool:
        """Only a green state with cycles still owed is worth asking about again."""

        return self.phase == "green" and self.cycles < self.required
