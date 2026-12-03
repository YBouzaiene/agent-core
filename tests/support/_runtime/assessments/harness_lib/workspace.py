"""Isolated fixture copies and implementation-independent tree comparisons."""

from __future__ import annotations

import shutil
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Iterator


@dataclass(frozen=True)
class WorkspaceDelta:
    """Relative paths added, modified, and deleted from a fixture tree."""

    added: tuple[str, ...]
    modified: tuple[str, ...]
    deleted: tuple[str, ...]


@contextmanager
def isolated_workspace(fixture: Path) -> Iterator[Path]:
    """Yield a temporary copy that cannot mutate the authored fixture."""

    if not fixture.is_dir():
        raise ValueError(f"fixture is not a directory: {fixture}")
    with tempfile.TemporaryDirectory(prefix="assessment-workspace-") as name:
        workspace = Path(name) / "workspace"
        shutil.copytree(fixture, workspace)
        yield workspace


def workspace_delta(
    original: Path,
    current: Path,
    *,
    ignored_parts: frozenset[str] = frozenset({".git"}),
) -> WorkspaceDelta:
    """Compare regular files and symlink targets without following symlinks."""

    before = _tree(original, ignored_parts)
    after = _tree(current, ignored_parts)
    before_paths = set(before)
    after_paths = set(after)
    return WorkspaceDelta(
        tuple(sorted(after_paths - before_paths)),
        tuple(
            sorted(
                path
                for path in before_paths & after_paths
                if before[path] != after[path]
            )
        ),
        tuple(sorted(before_paths - after_paths)),
    )


def _tree(root: Path, ignored_parts: frozenset[str]) -> dict[str, bytes]:
    if not root.is_dir():
        raise ValueError(f"workspace is not a directory: {root}")
    values = {}
    for path in root.rglob("*"):
        relative = path.relative_to(root)
        if any(part in ignored_parts for part in relative.parts):
            continue
        if path.is_symlink():
            values[relative.as_posix()] = f"symlink:{path.readlink()}".encode()
        elif path.is_file():
            values[relative.as_posix()] = path.read_bytes()
    return values


def prepare_git_baseline(workspace: Path, baseline: Path) -> None:
    """Commit the supplied baseline, then restore the fixture's working changes."""
    import json
    import subprocess

    from assessments.runner.expectations import _contained

    current = {
        p.relative_to(workspace): p.read_bytes()
        for p in workspace.rglob("*")
        if p.is_file()
    }
    for relative in current:
        (workspace / relative).unlink()
    for name, text in json.loads(baseline.read_text()).items():
        target = _contained(workspace, name)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    for arguments in (
        ["init", "-q"],
        ["add", "."],
        [
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "--allow-empty",
            "-qm",
            "baseline",
        ],
    ):
        subprocess.run(
            ["git", "-C", str(workspace), *arguments],
            check=True,
            capture_output=True,
            timeout=10,
        )
    for relative, data in current.items():
        target = workspace / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
