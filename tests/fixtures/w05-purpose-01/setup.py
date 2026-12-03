"""Create the clean Git worktree required by repair mode."""

import subprocess
from pathlib import Path

from assessments.metadata import TaskMetadata


def prepare(workspace: Path, metadata: TaskMetadata) -> None:
    """Commit the generated fixture without relying on global Git identity."""

    _git(workspace, "init", "-q")
    _git(workspace, "add", ".")
    _git(
        workspace,
        "-c",
        "user.name=Assessment",
        "-c",
        "user.email=assessment@example.invalid",
        "commit",
        "-qm",
        f"fixture {metadata.task_id}",
    )


def _git(workspace: Path, *arguments: str) -> None:
    subprocess.run(
        ["git", "-C", str(workspace), *arguments],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
