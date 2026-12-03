"""Repair evidence: classify tool results and track the edit and finish gates."""

from __future__ import annotations

import hashlib
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

FILE_EDITS = frozenset({"write_file", "apply_patch", "move_path", "remove_path"})
LOCALISING_TOOLS = frozenset({"read_file", "search_text", "list_symbols", "view_symbol"})
DENIED_MESSAGE = (
    "reproduce the defect with the task's check and localise its cause before editing "
    "implementation files"
)
_SETUP_MARKERS = (
    "modulenotfounderror",
    "importerror",
    "syntaxerror",
    "error collecting",
    "errors during collection",
    "no tests ran",
    "collected 0 items",
    "can't open file",
    "no such file",
    "command not found",
    "permission denied",
)
_ASSERTION = re.compile(r"assertionerror|\b\d+ failed|expected.*observed|\bfail:", re.IGNORECASE)
_SKIPPED_PARTS = frozenset({"__pycache__", ".pytest_cache"})


def is_test_path(value: Any) -> bool:
    """A test file has a tests directory, a test_ prefix or a _test.py suffix."""

    path = PurePosixPath(str(value).replace("\\", "/"))
    return "tests" in path.parts or path.name.startswith("test_") or path.name.endswith("_test.py")


def meaningful_failure(result: dict[str, Any]) -> bool:
    """Whether a failing command output shows an assertion-like failure, not a setup problem."""

    text = f"{result.get('stdout', '')}\n{result.get('stderr', '')}".lower()
    if any(marker in text for marker in _SETUP_MARKERS):
        return False
    return _ASSERTION.search(text) is not None


def fingerprint(workspace: Path) -> str:
    """Content fingerprint of the files Git tracks or would show, ignoring caches."""

    try:
        done = subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=workspace,
            capture_output=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if done.returncode != 0:
        return ""
    digest = hashlib.sha256()
    for raw in sorted(set(done.stdout.split(b"\0"))):
        name = raw.decode("utf-8", errors="replace")
        parts = PurePosixPath(name).parts
        if not name or _SKIPPED_PARTS & set(parts) or name.endswith(".pyc"):
            continue
        path = workspace / name
        try:
            data = path.read_bytes() if path.exists() else b"<absent>"
        except OSError:
            data = b"<unreadable>"
        digest.update(name.encode() + b"\0" + hashlib.sha256(data).digest())
    return digest.hexdigest()


@dataclass
class RepairState:
    """Evidence gathered so far in one repair, and the two gates derived from it."""

    baseline: str = ""
    check: tuple[str, ...] | None = None
    red: bool = False
    edit_open: bool = False
    passed: bool = False
    pass_fingerprint: str = ""
    diff_reviewed: bool = False
    task: str = ""

    def edit_allowed(self, name: str, arguments: dict[str, Any]) -> bool:
        """Test files may always change; implementation files need the edit gate."""

        if name not in FILE_EDITS:
            return True
        paths = [arguments.get("path", arguments.get("source", ""))]
        if name == "move_path":
            paths.append(arguments.get("destination", ""))
        return self.edit_open or all(is_test_path(item) for item in paths)

    def observe(
        self, name: str, arguments: dict[str, Any], result: Any, before: str, after: str
    ) -> None:
        """Update the evidence after one successful tool call."""

        if self.passed and after != self.pass_fingerprint:
            self.passed = False
            self.diff_reviewed = False
        if name in LOCALISING_TOOLS:
            self._localise()
        elif name == "git_diff":
            self._review(result)
        elif name == "run_command":
            self._command(arguments, result, before, after)

    def finish_open(self, current: str) -> bool:
        """Whether a final answer may end the repair with success."""

        if not self.passed or current != self.pass_fingerprint:
            return False
        return self.diff_reviewed or current == self.baseline

    def missing(self, current: str) -> str:
        """Tell the model which evidence is still missing."""

        if not self.passed or current != self.pass_fingerprint:
            return (
                "run the task's check again with purpose verification and identical "
                "arguments until it passes on the current files"
            )
        return "inspect the change with git_diff after the passing check"

    def _names_command(self, argv: tuple[str, ...]) -> bool:
        """A failing command may be the check unless the task names a different command."""

        quoted = re.findall(r"`([^`]+)`", self.task)
        if not quoted:
            return True
        return " ".join(argv) in quoted

    def _localise(self) -> None:
        if self.red:
            self.edit_open = True

    def _review(self, result: Any) -> None:
        if (
            self.passed
            and isinstance(result, dict)
            and result.get("exit_code") == 0
            and str(result.get("diff", "")).strip()
        ):
            self.diff_reviewed = True

    def _command(self, arguments: dict[str, Any], result: Any, before: str, after: str) -> None:
        if not isinstance(result, dict) or result.get("timed_out"):
            return
        code = result.get("exit_code")
        if type(code) is not int:
            return
        if arguments.get("purpose", "exploratory") != "verification":
            if code == 0:
                self._localise()
            return
        argv = tuple(arguments["arguments"])
        if (self.check is not None and argv != self.check) or before != after:
            return
        if code == 0:
            if self.check is None and " ".join(argv) not in self.task:
                return
            self.check = argv
            self.passed = True
            self.pass_fingerprint = after
            self.diff_reviewed = False
        elif meaningful_failure(result):
            if self.check is None and not self._names_command(argv):
                return
            self.check = argv
            self.red = True
            self.edit_open = False
            self.passed = False
            self.diff_reviewed = False
