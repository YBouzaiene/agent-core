"""Shared task selection for student checks and trusted instructor assessment."""

from pathlib import Path
import tempfile

from assessments.runner.core import BenchmarkRunner, RunnerConfiguration
from assessments.task import (
    BenchmarkSelection,
    authored_task_directories,
    current_week_authored,
    discover_tasks,
)


def run_tasks(command, directories, week=None, output=None, *, evaluation="offline"):
    """Resolve all selected directory tasks and return the common report."""
    tasks = []
    for directory in directories:
        directory = Path(directory)
        # A fixtures root selects authored cases only. Supplied pools can be
        # selected explicitly and are included separately by the default CLI.
        if directory.name == "fixtures" and not (directory / "meta.json").is_file():
            if week is None:
                authored = authored_task_directories(directory)
            else:
                # Earlier weeks' cases are skipped unparsed; a broken one must
                # not stop this week's run.
                authored, invalid = current_week_authored(directory, week)
                if invalid:
                    raise ValueError(
                        "invalid current-week fixtures: "
                        + "; ".join(f"{i['fixture']}: {i['error']}" for i in invalid)
                    )
            for path in authored:
                tasks.extend(discover_tasks(path))
            continue
        if not directory.exists():
            continue
        if not (directory / "meta.json").exists() and not any(
            directory.rglob("meta.json")
        ):
            continue
        tasks.extend(discover_tasks(directory))
    if week is not None:
        tasks = [task for task in tasks if task.metadata.week == week]
    if not tasks:
        raise ValueError("no task directories found for the current week")
    ids = [task.metadata.task_id for task in tasks]
    if len(ids) != len(set(ids)):
        raise ValueError("task ids must be unique within one run")
    with tempfile.TemporaryDirectory(prefix="agent-checks-") as name:
        destination = Path(output).resolve() if output else Path(name)
        return BenchmarkRunner(
            RunnerConfiguration(
                tuple(command),
                tasks[0].path,
                destination / "report.json",
                destination / "artifacts",
                evaluation=evaluation,
            )
        ).run(BenchmarkSelection(tuple(tasks)))
