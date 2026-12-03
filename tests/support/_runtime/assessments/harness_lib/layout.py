"""Resolve shared task helpers in course pools and prepared student copies."""

from pathlib import Path


def weekly_file(task_file: str, name: str) -> Path:
    """Find a weekly helper beside a flat task collection or its parent pool."""
    path = Path(task_file).resolve()
    for owner in (path.parents[1], path.parents[2]):
        candidate = owner / name
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"missing weekly helper {name} for {path.parent}")
