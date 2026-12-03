"""Session undo journal: conflict-aware restoration of the agent's own changes."""

from __future__ import annotations

import os
import stat
import tempfile
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Snapshot:
    """State of one path: whether it exists, its bytes and its permission bits."""

    exists: bool
    data: bytes = b""
    mode: int = 0


def snapshot(path: Path) -> Snapshot:
    """Capture the current state of a path (a non-file counts as a distinct state)."""

    if path.is_symlink() or not path.exists():
        return Snapshot(False)
    if not path.is_file():
        return Snapshot(True, b"<not a regular file>", -1)
    return Snapshot(True, path.read_bytes(), stat.S_IMODE(path.stat().st_mode))


@dataclass(frozen=True)
class PathChange:
    path: Path
    before: Snapshot
    after: Snapshot


@dataclass(frozen=True)
class Change:
    """One successful agent operation, possibly affecting several paths."""

    tool: str
    paths: tuple[PathChange, ...]


@dataclass(frozen=True)
class UndoOutcome:
    restored: bool
    message: str


@dataclass
class UndoJournal:
    changes: list[Change] = field(default_factory=list)

    def record(self, change: Change) -> None:
        self.changes.append(change)

    def clear(self) -> None:
        self.changes.clear()

    def undo(self) -> UndoOutcome:
        """Undo the most recent change, or report a conflict and touch nothing."""

        if not self.changes:
            return UndoOutcome(False, "Nothing to undo.")
        change = self.changes[-1]
        for item in change.paths:
            if snapshot(item.path) != item.after:
                return UndoOutcome(
                    False,
                    f"Undo conflict: {item.path.name} no longer matches the state "
                    "the agent left; nothing was changed.",
                )
        for item in change.paths:
            _restore(item)
        self.changes.pop()
        return UndoOutcome(True, f"Undid {change.tool}.")


def _restore(item: PathChange) -> None:
    if not item.before.exists:
        item.path.unlink(missing_ok=True)
        return
    item.path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=item.path.parent, prefix=".undo-")
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(item.before.data)
            out.flush()
            os.fsync(out.fileno())
        os.chmod(temporary, item.before.mode)
        os.replace(temporary, item.path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
