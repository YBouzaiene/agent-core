"""Trusted preparation hook for generated or initialized fixtures."""

from __future__ import annotations

import importlib.util
from collections.abc import Callable
from pathlib import Path

from assessments.metadata import TaskMetadata

SetupFunction = Callable[[Path, TaskMetadata], None]


def prepare_fixture(
    path: Path | None, workspace: Path, metadata: TaskMetadata
) -> str | None:
    """Run an optional setup hook and return an actionable error message."""

    if path is None:
        return None
    try:
        function = _load_setup_function(path)
        function(workspace, metadata)
    except Exception as exc:
        return f"{path.name} raised {type(exc).__name__}: {exc}"
    return None


def _load_setup_function(path: Path) -> SetupFunction:
    name = f"assessment_setup_{abs(hash(path.resolve()))}"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot import setup from {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    function = getattr(module, "prepare", None)
    if not callable(function):
        raise TypeError("setup module must define prepare(workspace, metadata)")
    return function
