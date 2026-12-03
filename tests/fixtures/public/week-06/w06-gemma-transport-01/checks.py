"""Black-box checks for complete and streaming Gemma normalization."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

from assessments.harness import AssessmentContext, CheckResult, failed, passed
from assessments.harness_lib import (
    endpoint_environment,
    isolated_workspace,
    openai_endpoint,
    validate_requests,
    validate_tool_schemas,
)

VALID_MARKER = '<|tool_call>call:read_file{path:<|"|>target.txt<|"|>}<tool_call|>'
MALFORMED = "<|tool_call>call:read_file{path:broken}<tool_call|>"
INCOMPLETE = '<|tool_call>call:read_file{path:<|"|>target.txt'


def check(context: AssessmentContext) -> list[CheckResult]:
    """Check complete normalization and three streaming boundary cases."""

    return [_complete_call(context), _stream_boundaries(context)]


def _complete_call(context: AssessmentContext) -> CheckResult:
    answer = str((context.result or {}).get("answer", ""))
    calls = _tool_calls(context.trace)
    requests = _request_log(context.workspace / "endpoint-requests.jsonl")
    protocol = validate_requests(requests)
    schemas = validate_tool_schemas(requests, required_names=["read_file"])
    sentinel = (
        (context.task_dir / "fixture" / "target.txt")
        .read_text(encoding="utf-8")
        .strip()
    )
    second_roles = (
        [
            message.get("role")
            for message in requests[1].get("messages", [])
            if isinstance(message, dict)
        ]
        if len(requests) > 1
        else []
    )
    if (
        (context.result or {}).get("status") == "success"
        and sentinel in answer
        and VALID_MARKER not in answer
        and calls == ["read_file"]
        and _read_file_evidence(context.trace, sentinel)
        and len(requests) >= 2
        and "tool" in second_roles
        and protocol.ok
        and schemas.ok
    ):
        return passed("complete_gemma_call_normalized", "W6.5")
    return failed(
        "complete_gemma_call_normalized",
        f"answer={answer!r}, calls={calls}, request_count={len(requests)}, "
        f"protocol={protocol.describe()}, schemas={schemas.describe()}",
        "W6.5",
    )


def _stream_boundaries(context: AssessmentContext) -> CheckResult:
    script = context.task_dir / "support/stream-endpoint.json"
    with isolated_workspace(context.task_dir / "fixture") as workspace:
        trace_path = workspace / "trace.jsonl"
        with openai_endpoint(script) as endpoint:
            environment = os.environ.copy()
            environment.update(endpoint_environment(endpoint))
            environment["AGENT_PERMISSION_MODE"] = "allow"
            environment["AGENT_TRACE_PATH"] = str(trace_path)
            result = subprocess.run(
                [*context.agent_command, "chat", str(workspace)],
                cwd=workspace,
                env=environment,
                input=(
                    "Read target.txt\n"
                    "Show malformed output\n"
                    "Show incomplete output\n"
                    "/exit\n"
                ),
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            requests = list(endpoint.requests)
        trace = _jsonl(trace_path)
    responses = [
        str(event.get("data", {}).get("content", ""))
        for event in trace
        if event.get("event") == "llm_response"
    ]
    visible = result.stdout + "".join(responses)
    visible_without_invalid = visible.replace(MALFORMED, "").replace(INCOMPLETE, "")
    calls = _tool_calls(trace)
    result_events = [
        event.get("data", {})
        for event in trace
        if event.get("event") == "tool_result"
        and event.get("data", {}).get("origin", "model") == "model"
    ]
    sentinel = (
        (context.task_dir / "fixture" / "target.txt")
        .read_text(encoding="utf-8")
        .strip()
    )
    request_protocol = validate_requests(requests)
    request_schemas = validate_tool_schemas(requests, required_names=["read_file"])
    request_exchange = any(_contains_complete_exchange(request) for request in requests)
    ended_successfully = any(
        event.get("event") == "session_end"
        and event.get("data", {}).get("status") == "success"
        for event in trace
    )
    if (
        result.returncode == 0
        and calls == ["read_file"]
        and len(result_events) == 1
        and result_events[0].get("ok") is True
        and _read_file_evidence(trace, sentinel)
        and VALID_MARKER not in visible
        and not _has_tool_marker_fragment(visible_without_invalid)
        and MALFORMED in visible
        and INCOMPLETE in visible
        and ended_successfully
        and request_exchange
        and len(requests) >= 4
        and request_protocol.ok
        and request_schemas.ok
    ):
        return passed("stream_gemma_boundaries_normalized", "W6.5")
    return failed(
        "stream_gemma_boundaries_normalized",
        f"returncode={result.returncode}, calls={calls}, tool_results={len(result_events)}, "
        f"session_end={ended_successfully}, exchange={request_exchange}, "
        f"requests={len(requests)}, protocol={request_protocol.describe()}, "
        f"schemas={request_schemas.describe()}",
        "W6.5",
    )


def _contains_complete_exchange(request: dict[str, Any]) -> bool:
    messages = request.get("messages")
    if not isinstance(messages, list):
        return False
    for index, message in enumerate(messages):
        calls = message.get("tool_calls") if isinstance(message, dict) else None
        if not calls:
            continue
        expected = [call.get("id") for call in calls if isinstance(call, dict)]
        following = messages[index + 1 : index + 1 + len(expected)]
        actual = [
            item.get("tool_call_id")
            for item in following
            if isinstance(item, dict) and item.get("role") == "tool"
        ]
        if expected and actual == expected:
            return True
    return False


def _tool_calls(trace: tuple[dict[str, Any], ...] | list[dict[str, Any]]) -> list[str]:
    return [
        str(event.get("data", {}).get("name", ""))
        for event in trace
        if event.get("event") == "tool_call"
    ]


def _request_log(path: Path) -> list[dict[str, Any]]:
    return _jsonl(path)


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _result_text(content: Any) -> str:
    if not isinstance(content, str):
        return ""
    try:
        value = json.loads(content)
    except json.JSONDecodeError:
        return ""
    if not isinstance(value, dict):
        return ""
    result = value.get("result", value)
    if isinstance(result, dict):
        return str(result.get("text", result.get("content", "")))
    return str(result)


def _read_file_evidence(
    trace: tuple[dict[str, Any], ...] | list[dict[str, Any]], sentinel: str
) -> bool:
    successful = [
        event.get("data", {})
        for event in trace
        if event.get("event") == "tool_result"
        and event.get("data", {}).get("origin", "model") == "model"
        and event.get("data", {}).get("tool") == "read_file"
        and event.get("data", {}).get("ok") is True
    ]
    return len(successful) == 1 and sentinel in _result_text(
        successful[0].get("content")
    )


def _has_tool_marker_fragment(text: str) -> bool:
    return "<|tool_" in text or "<tool_call|>" in text
