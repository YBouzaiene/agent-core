"""Shared ownership rules for weekly repositories (standard library only).

Students receive this module as ``tests/support/ownership_lib.py`` beside
``carry_over.py``; the grader imports it as
``assessments.student_tools.ownership_lib``. It therefore must not import
anything outside the standard library or use relative imports.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

POLICY_PATH = "tests/support/ownership.json"
MANIFEST_PATH = ".course-materials.json"
WEEK_PATH = "tests/fixtures/current-week.json"
GITIGNORE = ".gitignore"
MODES = ("100644", "100755")
CATEGORIES = ("course", "shared", "excluded", "student")

_POLICY_KEYS = {
    "schema_version",
    "course_owned",
    "shared",
    "gitignore_markers",
    "excluded",
}
_SHA256 = re.compile(r"[0-9a-f]{64}")
_TEMPLATE_VERSION = re.compile(r"week-(\d{2})\+[0-9a-f]{12}")


class OwnershipError(ValueError):
    """An ownership policy, manifest, path or .gitignore is malformed."""


@dataclass(frozen=True)
class Policy:
    course_owned: tuple[str, ...]
    shared: tuple[str, ...]
    excluded: tuple[str, ...]
    markers: tuple[str, str]

    def classify(self, path: str) -> str:
        """Return "course", "shared", "excluded" or "student" for a path.

        Excluded patterns win (caches never travel, even below course-owned
        directories), then shared, then course-owned; the rest is student-owned.
        """
        check_relative_path(path)
        if any(matches(pattern, path) for pattern in self.excluded):
            return "excluded"
        if any(matches(pattern, path) for pattern in self.shared):
            return "shared"
        if any(matches(pattern, path) for pattern in self.course_owned):
            return "course"
        return "student"


@dataclass(frozen=True)
class FileEntry:
    sha256: str
    mode: str


@dataclass(frozen=True)
class Manifest:
    week: int
    template_version: str
    files: dict[str, FileEntry]


def classify(policy: Policy, path: str) -> str:
    return policy.classify(path)


def check_relative_path(path: str) -> str:
    """Return ``path`` if it is a safe, normalised, relative POSIX path."""
    if not isinstance(path, str) or not path:
        raise OwnershipError("empty path")
    if "\0" in path:
        raise OwnershipError(f"path contains NUL: {path!r}")
    if "\\" in path:
        raise OwnershipError(f"path contains a backslash: {path!r}")
    if path.startswith("/"):
        raise OwnershipError(f"absolute path: {path!r}")
    if any(part in ("", ".", "..") for part in path.split("/")):
        raise OwnershipError(f"path is not normalised or escapes: {path!r}")
    try:
        path.encode("utf-8")
    except UnicodeEncodeError:
        raise OwnershipError(f"path is not valid UTF-8: {path!r}") from None
    return path


def check_pattern(pattern: str) -> str:
    check_relative_path(pattern)
    for part in pattern.split("/"):
        if "**" in part and part != "**":
            raise OwnershipError(f"'**' must be a whole path segment: {pattern!r}")
    return pattern


def matches(pattern: str, path: str) -> bool:
    """Match a POSIX path against a pattern.

    Segments use shell wildcards that never cross ``/``; a ``**`` segment
    matches zero or more whole segments, so ``.venv/**`` also matches the
    ``.venv`` directory itself. A pattern without wildcards matches only itself.
    """
    return _match(tuple(pattern.split("/")), tuple(path.split("/")))


def _match(pattern: tuple[str, ...], parts: tuple[str, ...]) -> bool:
    if not pattern:
        return not parts
    if pattern[0] == "**":
        return any(_match(pattern[1:], parts[i:]) for i in range(len(parts) + 1))
    return (
        bool(parts)
        and fnmatchcase(parts[0], pattern[0])
        and _match(pattern[1:], parts[1:])
    )


def _string_list(data: dict, key: str, source: str) -> tuple[str, ...]:
    value = data.get(key)
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise OwnershipError(f"{source}: {key!r} must be a list of strings")
    try:
        return tuple(check_pattern(pattern) for pattern in value)
    except OwnershipError as error:
        raise OwnershipError(f"{source}: {key!r}: {error}") from None


def parse_policy(data: object, source: str = POLICY_PATH) -> Policy:
    if not isinstance(data, dict):
        raise OwnershipError(f"{source}: expected a JSON object")
    if set(data) != _POLICY_KEYS:
        raise OwnershipError(
            f"{source}: expected keys {sorted(_POLICY_KEYS)}, got {sorted(data)}"
        )
    if data["schema_version"] != 1:
        raise OwnershipError(f"{source}: unsupported schema_version")
    shared = _string_list(data, "shared", source)
    if set(shared) - {GITIGNORE}:
        raise OwnershipError(f"{source}: only {GITIGNORE} can be shared")
    markers = data["gitignore_markers"]
    if (
        not isinstance(markers, list)
        or len(markers) != 2
        or not all(isinstance(m, str) and m.strip() == m and m for m in markers)
        or any("\n" in m or "\r" in m for m in markers)
        or markers[0] == markers[1]
    ):
        raise OwnershipError(
            f"{source}: 'gitignore_markers' must be two distinct one-line strings"
        )
    return Policy(
        course_owned=_string_list(data, "course_owned", source),
        shared=shared,
        excluded=_string_list(data, "excluded", source),
        markers=(markers[0], markers[1]),
    )


def _read_json(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise OwnershipError(f"missing {path}") from None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise OwnershipError(f"cannot read {path}: {error}") from None


def load_policy(path: Path) -> Policy:
    return parse_policy(_read_json(path), str(path))


def is_v2_manifest(data: object) -> bool:
    """Tell a schema v2 manifest from the flat v1 ``{path: sha256}`` mapping."""
    return isinstance(data, dict) and "schema_version" in data


def parse_manifest(data: object, source: str = MANIFEST_PATH) -> Manifest:
    if not isinstance(data, dict):
        raise OwnershipError(f"{source}: expected a JSON object")
    if set(data) != {"schema_version", "week", "template_version", "files"}:
        raise OwnershipError(f"{source}: unexpected keys {sorted(data)}")
    if data["schema_version"] != 2:
        raise OwnershipError(f"{source}: unsupported schema_version")
    week = data["week"]
    if isinstance(week, bool) or not isinstance(week, int) or week < 1:
        raise OwnershipError(f"{source}: 'week' must be a positive integer")
    version = data["template_version"]
    match = _TEMPLATE_VERSION.fullmatch(version) if isinstance(version, str) else None
    if match is None or int(match[1]) != week:
        raise OwnershipError(
            f"{source}: 'template_version' must look like week-{week:02d}+<12 hex>"
        )
    files = data["files"]
    if not isinstance(files, dict) or not files:
        raise OwnershipError(f"{source}: 'files' must be a non-empty object")
    entries = {}
    for path, entry in files.items():
        try:
            check_relative_path(path)
        except OwnershipError as error:
            raise OwnershipError(f"{source}: {error}") from None
        if path == MANIFEST_PATH:
            raise OwnershipError(f"{source}: the manifest must not list itself")
        if (
            not isinstance(entry, dict)
            or set(entry) != {"sha256", "mode"}
            or not isinstance(entry["sha256"], str)
            or not _SHA256.fullmatch(entry["sha256"])
            or entry["mode"] not in MODES
        ):
            raise OwnershipError(
                f"{source}: {path}: expected {{'sha256': <64 hex>, 'mode': "
                "'100644' | '100755'}"
            )
        entries[path] = FileEntry(entry["sha256"], entry["mode"])
    return Manifest(week, version, entries)


def load_manifest(path: Path) -> Manifest:
    return parse_manifest(_read_json(path), str(path))


def parse_week(data: object, source: str = WEEK_PATH) -> int:
    week = data.get("week") if isinstance(data, dict) else None
    if isinstance(week, bool) or not isinstance(week, int) or week < 1:
        raise OwnershipError(f'{source}: expected {{"week": <positive integer>}}')
    return week


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def git_mode(executable: bool) -> str:
    return "100755" if executable else "100644"


# .gitignore files are handled as text but must round-trip byte for byte.
def decode_text(data: bytes) -> str:
    return data.decode("utf-8", errors="surrogateescape")


def encode_text(text: str) -> bytes:
    return text.encode("utf-8", errors="surrogateescape")


def _lines(text: str) -> list[str]:
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    return lines


def split_gitignore(
    text: str, markers: tuple[str, str]
) -> tuple[list[str] | None, list[str]]:
    """Split into (managed lines between the markers, student lines).

    The managed part is ``None`` when the file has no markers. Student lines are
    every line outside the block, verbatim and in their original order.
    """
    lines = _lines(text)
    start, end = markers
    found = [
        (index, line.strip())
        for index, line in enumerate(lines)
        if line.strip() in markers
    ]
    if not found:
        return None, lines
    if [marker for _, marker in found] != [start, end]:
        raise OwnershipError(
            f"{GITIGNORE}: expected exactly one course-managed block "
            f"('{start}' ... '{end}')"
        )
    first, last = found[0][0], found[1][0]
    return lines[first + 1 : last], lines[:first] + lines[last + 1 :]


def student_gitignore_lines(
    text: str, markers: tuple[str, str], managed: list[str]
) -> list[str]:
    """Return the student's own lines of a source .gitignore.

    Without markers (a repository from before managed blocks existed), every
    line identical to a non-blank managed line is dropped; the blank lines left
    behind are trimmed at both ends and collapsed to single separators.
    """
    block, rest = split_gitignore(text, markers)
    if block is not None:
        return rest
    known = {line.strip() for line in managed if line.strip()}
    kept: list[str] = []
    for line in rest:
        if line.strip() and line.strip() in known:
            continue
        if not line.strip() and (not kept or not kept[-1].strip()):
            continue
        kept.append(line)
    while kept and not kept[-1].strip():
        kept.pop()
    return kept


def merge_gitignore(
    managed: list[str], student: list[str], markers: tuple[str, str]
) -> str:
    """Render the managed block first, then the student's lines unchanged."""
    return "\n".join([markers[0], *managed, markers[1], *student]) + "\n"
