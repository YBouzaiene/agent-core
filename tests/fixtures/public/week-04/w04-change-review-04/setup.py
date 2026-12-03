"""Create the committed baseline and restore the generated pending change."""

import subprocess
from pathlib import Path

from assessments.metadata import TaskMetadata


def prepare(workspace: Path, metadata: TaskMetadata) -> None:
    """Initialize Git with the undoubled calculation as the baseline."""

    target = next(workspace.glob("src/*/pricing.py"))
    changed = target.read_text(encoding="utf-8")
    target.write_text(
        (Path(__file__).parent / "support/baseline-source.txt").read_text(), encoding="utf-8"
    )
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
    target.write_text(changed, encoding="utf-8")


def _git(workspace: Path, *arguments: str) -> None:
    subprocess.run(
        ["git", "-C", str(workspace), *arguments],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
