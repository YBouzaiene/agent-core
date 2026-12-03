"""Workspace discovery: ignore rules, binary detection, file walking, text search."""

from __future__ import annotations

import codecs
import fnmatch
import os
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SKIPPED_DIRECTORIES = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
        ".eggs",
    }
)
SAMPLE_BYTES = 8192
MAX_SEARCH_FILE_BYTES = 2_000_000
MAX_LINE_CHARACTERS = 500


def _glob_to_regex(pattern: str) -> str:
    """Translate a gitignore glob into a regular expression fragment."""

    out: list[str] = []
    i = 0
    n = len(pattern)
    while i < n:
        c = pattern[i]
        if c == "*":
            if pattern.startswith("**", i):
                j = i + 2
                if pattern.startswith("/", j):
                    out.append("(?:.*/)?")
                    i = j + 1
                else:
                    out.append(".*")
                    i = j
            else:
                out.append("[^/]*")
                i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        elif c == "[":
            end = pattern.find("]", i + 2)
            if end == -1:
                out.append(re.escape(c))
                i += 1
            else:
                body = pattern[i + 1 : end]
                if body.startswith("!"):
                    body = "^" + body[1:]
                out.append("[" + body.replace("\\", "\\\\") + "]")
                i = end + 1
        elif c == "\\" and i + 1 < n:
            out.append(re.escape(pattern[i + 1]))
            i += 2
        else:
            out.append(re.escape(c))
            i += 1
    return "".join(out)


@dataclass(frozen=True)
class Rule:
    regex: re.Pattern[str]
    negate: bool
    directory_only: bool


def parse_gitignore(text: str) -> list[Rule]:
    """Parse the lines of a .gitignore file into rules (later rules win)."""

    rules: list[Rule] = []
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line or line.startswith("#"):
            continue
        negate = line.startswith("!")
        if negate:
            line = line[1:]
        directory_only = line.endswith("/")
        line = line.rstrip("/")
        if not line:
            continue
        anchored = "/" in line
        line = line.lstrip("/")
        body = _glob_to_regex(line)
        pattern = f"^{body}$" if anchored else f"^(?:.*/)?{body}$"
        try:
            compiled = re.compile(pattern)
        except re.error:
            continue
        rules.append(Rule(compiled, negate, directory_only))
    return rules


class _Ignores:
    """The .gitignore rule sets met so far, each relative to its own directory."""

    def __init__(self) -> None:
        self._layers: list[tuple[tuple[str, ...], list[Rule]]] = []

    def add(self, base: tuple[str, ...], rules: list[Rule]) -> None:
        self._layers.append((base, rules))

    def ignored(self, parts: tuple[str, ...], is_directory: bool) -> bool:
        result = False
        for base, rules in self._layers:
            if parts[: len(base)] != base or len(parts) == len(base):
                continue
            relative = "/".join(parts[len(base) :])
            for rule in rules:
                if rule.directory_only and not is_directory:
                    continue
                if rule.regex.match(relative):
                    result = not rule.negate
        return result


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return ""


def is_binary(path: Path) -> bool:
    """A file is binary if it holds a NUL byte or does not decode as UTF-8."""

    try:
        with open(path, "rb") as handle:
            sample = handle.read(SAMPLE_BYTES)
    except OSError:
        return True
    if b"\0" in sample:
        return True
    try:
        codecs.getincrementaldecoder("utf-8")().decode(sample, final=False)
    except UnicodeDecodeError:
        return True
    return False


def _keep_directory(
    name: str,
    base: tuple[str, ...],
    scope_parts: tuple[str, ...],
    ignores: _Ignores,
) -> bool:
    if name in SKIPPED_DIRECTORIES or name.endswith(".egg-info"):
        return False
    parts = (*base, name)
    size = min(len(parts), len(scope_parts))
    if parts[:size] != scope_parts[:size]:
        return False
    return not ignores.ignored(parts, True)


def iter_files(workspace: Path, scope: Path) -> Iterator[tuple[str, Path]]:
    """Yield (relative posix path, absolute path) of text files below scope."""

    root = workspace.resolve()
    scope_parts = scope.relative_to(root).parts
    ignores = _Ignores()
    for folder, directories, files in os.walk(root):
        folder_path = Path(folder)
        base = folder_path.relative_to(root).parts
        gitignore = folder_path / ".gitignore"
        if gitignore.is_file():
            ignores.add(base, parse_gitignore(_read_text(gitignore)))
        directories[:] = sorted(
            name for name in directories if _keep_directory(name, base, scope_parts, ignores)
        )
        for name in sorted(files):
            parts = (*base, name)
            if parts[: len(scope_parts)] != scope_parts or ignores.ignored(parts, False):
                continue
            path = folder_path / name
            if not path.is_file() or not path.resolve().is_relative_to(root):
                continue
            if is_binary(path):
                continue
            yield "/".join(parts), path


def candidate_files(workspace: Path, scope: Path) -> list[tuple[str, Path]]:
    """The files to search: one named file, or the sorted text files of a directory."""

    if scope.is_file():
        relative = scope.relative_to(workspace.resolve()).as_posix()
        return [] if is_binary(scope) else [(relative, scope)]
    return sorted(iter_files(workspace, scope))


def _included(relative: str, include: str | None) -> bool:
    if include is None:
        return True
    return fnmatch.fnmatch(relative, include) or fnmatch.fnmatch(
        relative.rsplit("/", 1)[-1], include
    )


def search_text(
    workspace: Path,
    scope: Path,
    query: str,
    *,
    max_results: int,
    regex: bool,
    include: str | None,
) -> list[dict[str, Any]]:
    """Match query against each line; return at most max_results records."""

    matches: Callable[[str], bool]
    if regex:
        matches = re.compile(query).search  # type: ignore[assignment]
    else:

        def matches(line: str) -> bool:
            return query in line

    results: list[dict[str, Any]] = []
    for relative, path in candidate_files(workspace, scope):
        if not _included(relative, include):
            continue
        try:
            if path.stat().st_size > MAX_SEARCH_FILE_BYTES:
                continue
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        lines = text.split("\n")
        for number, line in enumerate(lines, start=1):
            line = line.removesuffix("\r")
            if number == len(lines) and not line:
                break
            if matches(line):
                snippet = line[:MAX_LINE_CHARACTERS]
                results.append({"path": relative, "line": number, "text": snippet})
                if len(results) >= max_results:
                    return results
    return results
