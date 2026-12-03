"""Validate v1 public evidence; graded checks reject unversioned results."""

from datetime import datetime
from math import isfinite
from typing import Any

from assessments.harness import AssessmentContext, CheckResult, failed, passed

STATUSES = {"success", "failure", "max_iterations", "budget_exceeded", "error"}


def public_evidence(context: AssessmentContext, *, strict: bool = False) -> CheckResult:
    """Grade complete v1 evidence; strict rejects unversioned envelopes too."""
    result = context.result
    if result is None:
        return failed("public_evidence_schema", "result.json is missing or invalid")
    versioned = result is not None and result.get("schema_version") is not None
    if not strict and not versioned:
        return passed("public_evidence_schema")
    issues = result_issues(result)
    issues.extend(trace_issues(context.trace, result))
    if result and result.get("status") in STATUSES:
        wanted_exit = 0 if result["status"] == "success" else 1
        if context.exit_code != wanted_exit:
            issues.append("result status disagrees with process exit code")
    return (
        failed("public_evidence_schema", "; ".join(issues))
        if issues
        else passed("public_evidence_schema")
    )


def result_issues(result: Any) -> list[str]:
    if not isinstance(result, dict):
        return ["result must be an object"]
    issues = []
    if type(result.get("schema_version")) is not int or result["schema_version"] != 1:
        issues.append("result schema_version must be 1")
    for field in ("task", "answer", "trace_path"):
        if not isinstance(result.get(field), str):
            issues.append(f"result {field} must be text")
    if result.get("status") not in STATUSES:
        issues.append("invalid result status")
    artifacts = result.get("artifacts")
    if not isinstance(artifacts, list) or any(
        not isinstance(path, str) for path in artifacts
    ):
        issues.append("result artifacts must be a list of paths")
    if not _count(result.get("iterations")):
        issues.append("iterations must be a nonnegative integer")
    usage = result.get("usage")
    if not isinstance(usage, dict) or not all(
        _count(usage.get(key)) for key in ("prompt_tokens", "completion_tokens")
    ):
        issues.append("usage must contain nonnegative integer prompt/completion counts")
    duration = result.get("duration_seconds")
    if type(duration) not in (float, int) or not isfinite(duration) or duration < 0:
        issues.append("duration_seconds must be finite and nonnegative")
    return issues


def trace_issues(trace: Any, result: Any) -> list[str]:
    if not trace:
        return ["trace is empty"]
    issues = []
    sessions = set()
    timestamps = []
    for index, event in enumerate(trace):
        if not isinstance(event, dict):
            issues.append(f"trace {index} must be an object")
            continue
        if type(event.get("schema_version")) is not int or event["schema_version"] != 1:
            issues.append(f"trace {index} schema_version must be 1")
        session = event.get("session_id")
        if not isinstance(session, str) or not session:
            issues.append(f"trace {index} has no session identity")
        else:
            sessions.add(session)
        try:
            timestamp = datetime.fromisoformat(
                event.get("ts", "").replace("Z", "+00:00")
            )
            if timestamp.utcoffset() is None:
                raise ValueError("timestamp has no timezone")
            timestamps.append(timestamp)
        except (ValueError, TypeError, AttributeError):
            issues.append(f"trace {index} timestamp must be timezone-aware ISO text")
        if (
            not isinstance(event.get("event"), str)
            or not event.get("event")
            or not isinstance(event.get("data"), dict)
        ):
            issues.append(f"trace {index} has an invalid event/data envelope")
    if len(sessions) != 1:
        issues.append("run must have one session identity")
    if timestamps != sorted(timestamps):
        issues.append("trace timestamps must be chronological")
    names = [event.get("event") for event in trace]
    started = names.index("session_start") if "session_start" in names else len(names)
    active = [
        i
        for i, name in enumerate(names)
        if name
        in {
            "user_turn",
            "context_assembled",
            "llm_request",
            "llm_response",
            "task_result",
        }
    ]
    if (
        names[-1] != "session_end"
        or names.count("session_start") != 1
        or names.count("session_end") != 1
        or any(index < started for index in active)
    ):
        issues.append(
            "run must start its session before task/model activity and end exactly once"
        )
    results = [
        event.get("data") for event in trace if event.get("event") == "task_result"
    ]
    if (
        len(results) != 1
        or not isinstance(results[0], dict)
        or not isinstance(result, dict)
        or any(results[0].get(key) != result.get(key) for key in ("status", "answer"))
        or any(
            value != result.get(key)
            for key, value in results[0].items()
            if key in result
        )
    ):
        issues.append(
            "trace must contain one task_result with consistent status/answer and reported fields"
        )
    if isinstance(result, dict) and trace[-1].get("data", {}).get(
        "status"
    ) != result.get("status"):
        issues.append("session_end status differs from result")
    return issues


def _count(value: Any) -> bool:
    return type(value) is int and value >= 0
