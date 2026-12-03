"""Lifecycle for an optional task-owned local service."""

from __future__ import annotations

import importlib.util
from collections.abc import Mapping
from contextlib import nullcontext
from pathlib import Path
from typing import ContextManager

from assessments.metadata import TaskMetadata


def task_service(
    path: Path | None,
    workspace: Path,
    metadata: TaskMetadata,
) -> ContextManager[Mapping[str, str]]:
    """Return a context manager yielding child-process environment overrides."""

    if path is None:
        return nullcontext({})
    name = f"assessment_service_{abs(hash(path.resolve()))}"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load service hook: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    start = getattr(module, "start", None)
    if not callable(start):
        raise TypeError("service.py must define start(workspace, metadata)")
    manager = start(workspace, metadata)
    if not hasattr(manager, "__enter__") or not hasattr(manager, "__exit__"):
        raise TypeError("service start must return a context manager")
    return manager


def validated_environment(values: Mapping[str, str]) -> dict[str, str]:
    """Copy service environment values after validating their public shape."""

    if not isinstance(values, Mapping):
        raise TypeError("service must yield a mapping of environment strings")
    if any(
        not isinstance(key, str) or not isinstance(value, str)
        for key, value in values.items()
    ):
        raise TypeError("service environment keys and values must be strings")
    return dict(values)
