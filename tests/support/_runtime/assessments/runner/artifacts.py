"""Persistent copying of evidence from an isolated task workspace."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from assessments.harness import AssessmentContext
from assessments.runner.checks import contained_artifact


def persist_artifacts(
    artifacts_root: Path,
    task_id: str,
    context: AssessmentContext,
    requests: list[dict] | None = None,
) -> list[str]:
    """Copy standard and agent-declared artifacts out of temporary storage."""

    destination = artifacts_root / task_id
    destination.mkdir(parents=True, exist_ok=True)
    runner_sources = [
        context.stdout_path,
        context.stderr_path,
        context.result_path,
        context.trace_path,
    ]
    persisted = []
    if requests is not None:
        target = destination / "runner" / "requests.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(requests, indent=2) + "\n", encoding="utf-8")
        persisted.append(str(target))
    for source in runner_sources:
        if source.is_file() and source.stat().st_size <= 16_000_000:
            target = destination / "runner" / source.name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            persisted.append(str(target))
    declared = context.result.get("artifacts", []) if context.result else []
    for value in declared if isinstance(declared, list) else []:
        source = contained_artifact(context.workspace, value)
        if (
            source is not None
            and source.is_file()
            and source.stat().st_size <= 4_000_000
        ):
            relative = source.relative_to(context.workspace.resolve())
            target = destination / "workspace" / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            persisted.append(str(target))
    return persisted
