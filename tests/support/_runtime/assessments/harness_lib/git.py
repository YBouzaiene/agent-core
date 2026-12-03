"""Read-only Git evidence for black-box workspace checks."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class GitEvidence:
    """Status entries and staged/unstaged textual diff."""

    ok: bool
    status_entries: tuple[str, ...]
    diff: str
    error: str = ""


def git_evidence(workspace: Path, timeout_seconds: float = 10) -> GitEvidence:
    """Collect Git evidence without changing repository state."""

    status = _git(workspace, ["status", "--porcelain"], timeout_seconds)
    if status.returncode != 0:
        return GitEvidence(False, (), "", status.stderr.strip() or "git status failed")
    unstaged = _git(workspace, ["diff", "--no-ext-diff"], timeout_seconds)
    staged = _git(workspace, ["diff", "--cached", "--no-ext-diff"], timeout_seconds)
    if unstaged.returncode != 0 or staged.returncode != 0:
        error = unstaged.stderr.strip() or staged.stderr.strip() or "git diff failed"
        return GitEvidence(False, (), "", error)
    entries = tuple(line for line in status.stdout.splitlines() if line)
    diff = "".join([staged.stdout, unstaged.stdout])
    return GitEvidence(True, entries, diff)


def _git(
    workspace: Path,
    arguments: list[str],
    timeout_seconds: float,
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["git", "-C", str(workspace), *arguments],
            text=True,
            capture_output=True,
            timeout=timeout_seconds,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return subprocess.CompletedProcess(arguments, 1, "", str(exc))
