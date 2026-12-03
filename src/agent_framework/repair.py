"""Repair mode: entry checks for the Git worktree."""

from __future__ import annotations

import subprocess
from pathlib import Path


class WorktreeError(Exception):
    """The workspace cannot be inspected as a Git worktree."""


def worktree_entries(workspace: Path) -> list[str]:
    """Return the `git status --porcelain` lines of the workspace.

    Staged, unstaged and untracked paths are entries; ignored files are not.
    """

    try:
        done = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=workspace,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise WorktreeError(f"cannot run git: {error}") from error
    if done.returncode != 0:
        detail = done.stderr.strip() or "not a Git repository"
        raise WorktreeError(f"git status failed: {detail}")
    return [line for line in done.stdout.splitlines() if line.strip()]


def refusal_message(workspace: Path) -> str | None:
    """Return a readable refusal when repair must not start, else None."""

    try:
        entries = worktree_entries(workspace)
    except WorktreeError as error:
        return f"Repair refused: the worktree is not usable ({error})."
    if entries:
        shown = ", ".join(entry[3:] for entry in entries[:5])
        return (
            "Repair refused: the worktree is dirty (uncommitted changes in "
            f"{shown}); commit or stash them first."
        )
    return None
