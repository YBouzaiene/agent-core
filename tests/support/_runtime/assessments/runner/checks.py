"""Built-in checks and trusted harness loading."""

from __future__ import annotations

import importlib.util
from collections.abc import Callable, Iterable
from pathlib import Path

from assessments.harness import AssessmentContext, CheckResult, failed, passed

from assessments.runner.contracts import public_evidence

CheckFunction = Callable[[AssessmentContext], Iterable[CheckResult]]


def default_checks(context: AssessmentContext) -> list[CheckResult]:
    """Check the runner-level result, trace, timeout, and artifact contract."""

    checks = [
        _completed(context),
        passed("expected_exit_code")
        if context.exit_code == context.metadata.expected_exit_code
        else failed(
            "expected_exit_code",
            f"expected {context.metadata.expected_exit_code}, observed {context.exit_code}",
        ),
        passed("result_json")
        if context.result is not None
        else failed("result_json", "result.json is missing or invalid"),
        passed("trace_jsonl")
        if context.trace
        else failed("trace_jsonl", "trace is missing, empty, or invalid"),
    ]
    checks.append(_declared_artifacts(context))
    checks.append(_contract_version(context))
    # Graded results have carried schema_version 1 since Week 1; an unversioned
    # result must not skip the envelope validation.
    checks.append(public_evidence(context, strict=True))
    return checks


def run_check_file(
    path: Path | None,
    context: AssessmentContext,
    label: str,
) -> list[CheckResult]:
    """Run a trusted check module and convert its exceptions into evidence."""

    if path is None:
        return []
    try:
        function = _load_check_function(path)
        results = list(function(context))
        if any(not isinstance(result, CheckResult) for result in results):
            raise TypeError("check(context) must return CheckResult values")
        return results
    except Exception as exc:
        return [failed(label, f"{path.name} raised {type(exc).__name__}: {exc}")]


def unique_checks(checks: list[CheckResult]) -> list[CheckResult]:
    """Add a harness-authoring failure when check names collide."""

    seen = set()
    duplicates = []
    for check in checks:
        if check.name in seen:
            duplicates.append(check.name)
        seen.add(check.name)
    if duplicates:
        checks.append(
            failed("unique_check_names", f"duplicate checks: {sorted(set(duplicates))}")
        )
    return checks


def contained_artifact(workspace: Path, value: object) -> Path | None:
    """Resolve a declared relative artifact without permitting an escape."""

    if not isinstance(value, str) or Path(value).is_absolute():
        return None
    candidate = (workspace / value).resolve()
    return candidate if candidate.is_relative_to(workspace.resolve()) else None


def _declared_artifacts(context: AssessmentContext) -> CheckResult:
    if context.result is None:
        return failed("declared_artifacts", "result.json is unavailable")
    values = context.result.get("artifacts", [])
    if not isinstance(values, list) or any(
        not isinstance(value, str) for value in values
    ):
        return failed("declared_artifacts", "result artifacts must be a list of paths")
    missing = []
    for value in values:
        path = contained_artifact(context.workspace, value)
        if path is None or not path.is_file() or path.stat().st_size > 4_000_000:
            missing.append(value)
    if missing:
        return failed("declared_artifacts", f"missing or unsafe artifacts: {missing}")
    return passed("declared_artifacts")


def _completed(context: AssessmentContext) -> CheckResult:
    """Completion means the agent ran a session, not merely that it exited."""

    if context.timed_out:
        return failed("completed_before_timeout", "agent exceeded task timeout")
    if context.result is None and not context.trace:
        return failed(
            "completed_before_timeout", "agent exited without a result or trace"
        )
    return passed("completed_before_timeout")


def _contract_version(context: AssessmentContext) -> CheckResult:
    """Accept legacy unversioned evidence but reject unknown public versions."""

    if context.result is None and not context.trace:
        return failed("public_contract_version", "no result or trace to validate")
    result_version = context.result.get("schema_version") if context.result else None
    trace_versions = [
        event.get("schema_version")
        for event in context.trace
        if event.get("schema_version") is not None
    ]
    invalid = (result_version not in (None, 1)) or any(
        version != 1 for version in trace_versions
    )
    if invalid:
        return failed(
            "public_contract_version",
            f"unsupported result/trace schema versions: {result_version!r}/{trace_versions!r}",
        )
    return passed("public_contract_version")


def _load_check_function(path: Path) -> CheckFunction:
    name = f"assessment_checks_{abs(hash(path.resolve()))}"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot import checks from {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    function = getattr(module, "check", None)
    if not callable(function):
        raise TypeError("check module must define check(context)")
    return function
