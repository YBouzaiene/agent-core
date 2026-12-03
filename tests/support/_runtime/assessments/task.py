"""Validated loading and discovery of benchmark tasks."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from assessments.metadata import TaskMetadata, load_metadata


class TaskDefinitionError(ValueError):
    """Raised when a benchmark task does not satisfy the shared format."""


@dataclass(frozen=True)
class BenchmarkTask:
    """Resolved files and metadata for one task directory."""

    path: Path
    metadata: TaskMetadata
    prompt: Path
    fixture: Path
    fake_script: Path | None
    setup: Path | None
    service: Path | None
    pool_harness: Path | None
    task_checks: Path | None
    expectations: Path | None = None


@dataclass(frozen=True)
class BenchmarkSelection:
    """Resolved tasks plus optional cross-pool benchmark identity."""

    tasks: tuple[BenchmarkTask, ...]
    benchmark: str | None = None
    capabilities: tuple[str, ...] = ()

    def report_identity(self) -> dict[str, object]:
        """Return optional aggregate fields without changing ordinary pool reports."""

        if self.benchmark is None:
            return {}
        return {"benchmark": self.benchmark, "capabilities": list(self.capabilities)}


def discover_tasks(root: Path) -> list[BenchmarkTask]:
    """Load one task or every task below a pool directory."""

    return list(discover_selection(root).tasks)


def authored_task_directories(root: Path) -> list[Path]:
    """Select direct authored cases, excluding supplied pools and task inputs."""
    if not root.is_dir():
        return []
    return [
        path
        for path in sorted(root.iterdir())
        if path.is_dir()
        and not path.name.startswith(".")
        and path.name not in {"public", "live-humaneval"}
        and (path / "meta.json").is_file()
    ]


def current_week_authored(
    fixtures_root: Path, week: int, *, require_own_checks: bool = False
) -> tuple[list[Path], list[dict[str, str]]]:
    """Select this week's authored cases; return ``(selected, invalid)``.

    Students keep earlier weeks' fixtures in their cumulative repository. Those
    are filtered out by their ``wNN-`` directory prefix before any metadata is
    parsed, so a malformed earlier-week case cannot break current-week grading.
    A current-week case that fails to load or declares another week is reported
    as invalid instead of selected; with ``require_own_checks`` (defect
    sensitivity), so is one that relies on an instructor pool harness.
    """
    selected: list[Path] = []
    invalid: list[dict[str, str]] = []
    prefix = f"w{week:02}-"
    for path in authored_task_directories(fixtures_root):
        if not path.name.startswith(prefix):
            continue
        try:
            task = discover_tasks(path)[0]
            if task.metadata.week != week:
                raise ValueError("fixture metadata belongs to another week")
            if require_own_checks and task.metadata.use_pool_harness:
                raise ValueError("authored fixtures must set use_pool_harness to false")
            selected.append(path)
        except (OSError, ValueError) as error:
            invalid.append({"fixture": path.name, "error": str(error)})
    return selected, invalid


def discover_selection(root: Path) -> BenchmarkSelection:
    """Load a task directory, pool, or deterministic cross-pool manifest."""

    resolved = root.resolve()
    if resolved.is_file():
        return _load_manifest(resolved)
    if not resolved.is_dir():
        raise TaskDefinitionError(f"tasks path is not a directory: {root}")
    tasks = _discover_directory(resolved)
    return BenchmarkSelection(tuple(tasks))


def _discover_directory(resolved: Path) -> list[BenchmarkTask]:
    metadata_files = (
        [resolved / "meta.json"] if (resolved / "meta.json").is_file() else []
    )
    if not metadata_files:
        metadata_files = list(_metadata_files(resolved))
    if not metadata_files:
        raise TaskDefinitionError(f"no benchmark tasks found below: {resolved}")
    tasks = [_load_task(path.parent, resolved) for path in metadata_files]
    ids = [task.metadata.task_id for task in tasks]
    if len(ids) != len(set(ids)):
        raise TaskDefinitionError("task ids must be unique within one run")
    return tasks


def _metadata_files(path: Path):
    """Stop at task boundaries; support/fixture contents are not pool entries."""
    for child in sorted(path.iterdir()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        metadata = child / "meta.json"
        if metadata.is_file():
            yield metadata
        else:
            yield from _metadata_files(child)


def _load_manifest(path: Path) -> BenchmarkSelection:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise TaskDefinitionError(
            f"cannot load benchmark manifest {path}: {exc}"
        ) from exc
    if not isinstance(value, dict) or value.get("schema_version") != 1:
        raise TaskDefinitionError("benchmark manifest requires schema_version 1")
    benchmark = value.get("benchmark")
    capabilities = value.get("capabilities")
    entries = value.get("tasks")
    if not isinstance(benchmark, str) or not benchmark:
        raise TaskDefinitionError("benchmark manifest requires a name")
    if (
        not isinstance(capabilities, list)
        or not capabilities
        or any(not isinstance(item, str) or not item for item in capabilities)
    ):
        raise TaskDefinitionError("benchmark manifest requires capabilities")
    if (
        not isinstance(entries, list)
        or not entries
        or any(not isinstance(item, str) or not item for item in entries)
    ):
        raise TaskDefinitionError("benchmark manifest requires task paths")
    tasks = []
    for entry in entries:
        selected = (path.parent / entry).resolve()
        if not selected.is_dir():
            raise TaskDefinitionError(f"manifest task is not a directory: {entry}")
        tasks.extend(_discover_directory(selected))
    ids = [task.metadata.task_id for task in tasks]
    if len(ids) != len(set(ids)):
        raise TaskDefinitionError("manifest task ids must be unique")
    return BenchmarkSelection(tuple(tasks), benchmark, tuple(capabilities))


def _load_task(path: Path, discovery_root: Path) -> BenchmarkTask:
    try:
        metadata = load_metadata(path.name, path / "meta.json")
    except ValueError as exc:
        raise TaskDefinitionError(str(exc)) from exc
    prompt = _required_file(path / "task.md")
    fixture = path / "fixture"
    if not fixture.is_dir():
        raise TaskDefinitionError(f"{metadata.task_id}: missing fixture directory")
    fake_script = path / "fake-script.json"
    setup = path / "setup.py"
    service = path / "service.py"
    task_checks = path / "checks.py"
    expectations = path / "expect.json"
    if expectations.is_file():
        from assessments.runner.expectations import validate_expectations

        try:
            validate_expectations(json.loads(expectations.read_text()), metadata)
        except (ValueError, OSError) as exc:
            raise TaskDefinitionError(f"{metadata.task_id}: {exc}") from exc
    elif not metadata.use_pool_harness and not task_checks.is_file():
        raise TaskDefinitionError(
            f"{metadata.task_id}: no behavioral expectations or checks"
        )
    pool_root = discovery_root.parent if path == discovery_root else discovery_root
    return BenchmarkTask(
        path,
        metadata,
        prompt,
        fixture,
        fake_script if fake_script.is_file() else None,
        setup if setup.is_file() else None,
        service if service.is_file() else None,
        _find_pool_harness(path.parent, pool_root)
        if metadata.use_pool_harness
        else None,
        task_checks if task_checks.is_file() else None,
        expectations if expectations.is_file() else None,
    )


def _find_pool_harness(start: Path, root: Path) -> Path | None:
    current = start.resolve()
    boundary = root.resolve()
    while current.is_relative_to(boundary):
        candidate = current / "harness.py"
        if candidate.is_file():
            return candidate
        if current == boundary:
            break
        current = current.parent
    weekly_harness = boundary.parent / "harness.py"
    return weekly_harness if weekly_harness.is_file() else None


def _required_file(path: Path) -> Path:
    if not path.is_file():
        raise TaskDefinitionError(f"missing required file: {path}")
    return path
