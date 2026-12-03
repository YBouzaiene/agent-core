"""Stable data passed to trusted weekly and task-specific checks."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from assessments.metadata import TaskMetadata


@dataclass(frozen=True)
class AssessmentContext:
    """Immutable observable evidence from one isolated agent run."""

    metadata: TaskMetadata
    agent_command: tuple[str, ...]
    task_dir: Path
    workspace: Path
    result_path: Path
    trace_path: Path
    stdout_path: Path
    stderr_path: Path
    exit_code: int | None
    timed_out: bool
    runtime_seconds: float
    result: dict[str, Any] | None
    trace: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class CheckResult:
    """One named behavioral assertion reported by a harness."""

    name: str
    passed: bool
    message: str = ""
    capability: str | None = None


def passed(name: str, capability: str | None = None) -> CheckResult:
    """Build a successful check result."""

    return CheckResult(name, True, capability=capability)


def failed(name: str, message: str, capability: str | None = None) -> CheckResult:
    """Build a failed check result with an actionable message."""

    return CheckResult(name, False, message, capability)
