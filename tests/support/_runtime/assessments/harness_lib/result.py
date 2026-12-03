"""Checks over the public non-interactive result artifact."""

from __future__ import annotations

from assessments.harness import AssessmentContext, CheckResult, failed, passed


def result_status(
    context: AssessmentContext,
    expected: str,
    *,
    name: str = "result_status",
    capability: str | None = None,
) -> CheckResult:
    """Check the task status without constraining answer prose."""

    actual = context.result.get("status") if context.result else None
    if actual == expected:
        return passed(name, capability)
    return failed(
        name, f"expected status {expected!r}, observed {actual!r}", capability
    )


def answer_contains(
    context: AssessmentContext,
    terms: list[str] | tuple[str, ...],
    *,
    name: str = "answer_contains",
    capability: str | None = None,
    case_sensitive: bool = False,
) -> CheckResult:
    """Check required facts while allowing unrestricted surrounding prose."""

    answer = context.result.get("answer", "") if context.result else ""
    if not isinstance(answer, str):
        return failed(name, "result answer is not text", capability)
    haystack = answer if case_sensitive else answer.casefold()
    missing = [
        term
        for term in terms
        if (term if case_sensitive else term.casefold()) not in haystack
    ]
    if not missing:
        return passed(name, capability)
    return failed(name, f"answer missing required terms: {missing}", capability)


def artifact_declared(
    context: AssessmentContext,
    relative_path: str,
    *,
    name: str = "artifact_declared",
    capability: str | None = None,
) -> CheckResult:
    """Check both result declaration and contained workspace existence."""

    values = context.result.get("artifacts", []) if context.result else []
    if relative_path not in values:
        return failed(name, f"artifact not declared: {relative_path}", capability)
    target = (context.workspace / relative_path).resolve()
    if not target.is_relative_to(context.workspace.resolve()) or not target.is_file():
        return failed(
            name, f"declared artifact is missing or unsafe: {relative_path}", capability
        )
    return passed(name, capability)
