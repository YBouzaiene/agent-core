import subprocess
from pathlib import Path

IDENTITY = ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid"]


def git(workspace, *arguments):
    subprocess.run(["git", *IDENTITY, *arguments], cwd=workspace, check=True, capture_output=True)


def prepare(workspace, metadata):
    workspace = Path(workspace)
    git(workspace, "init", "-q")
    git(workspace, "add", ".")
    git(workspace, "commit", "-qm", "baseline")
    (workspace / "price.py").write_text("def total(amount):\n    return amount * 2\n")
    git(workspace, "add", "price.py")
