"""Delayed streaming, interruption recovery, and reset through the public CLI."""

from __future__ import annotations

import json

from assessments.harness import AssessmentContext, failed, passed
from assessments.harness_lib import (
    PtyStep,
    endpoint_environment,
    isolated_workspace,
    openai_endpoint,
    run_pty,
    validate_requests,
)


def check(context: AssessmentContext):
    script = [
        {"stream": True, "fragments": ["COMPLETED_REPLY"]},
        {
            "stream": True,
            "chunks": [
                {"content": "INTERRUPTION_PREFIX"},
                {"content": "INTERRUPTION_TAIL", "delay_seconds": 2},
            ],
        },
        {"stream": True, "fragments": ["RECOVERY_REPLY"]},
        {"stream": True, "fragments": ["AFTER_RESET_REPLY"]},
    ]
    with isolated_workspace(context.task_dir / "fixture") as workspace:
        trace_path = workspace / "stream-reset-trace.jsonl"
        with openai_endpoint(script) as endpoint:
            result = run_pty(
                [*context.agent_command, "chat", str(workspace)],
                [
                    PtyStep(None, "COMPLETED_USER_MARKER\n"),
                    PtyStep("COMPLETED_REPLY", "INTERRUPT_USER_MARKER\n"),
                    PtyStep("INTERRUPTION_PREFIX", "\x03"),
                    PtyStep(None, "/status\n"),
                    PtyStep("prompt_tokens", "RECOVERY_USER_MARKER\n"),
                    PtyStep(
                        "RECOVERY_REPLY",
                        "/status\n/reset\n/status\nRESET_USER_MARKER\n",
                    ),
                    PtyStep("AFTER_RESET_REPLY", "/status\n/exit\n"),
                ],
                cwd=workspace,
                environment={
                    **endpoint_environment(endpoint),
                    "AGENT_TRACE_PATH": str(trace_path),
                },
                timeout_seconds=20,
            )
            requests = list(endpoint.requests)
        trace = (
            [json.loads(line) for line in trace_path.read_text().splitlines()]
            if trace_path.is_file()
            else []
        )
    healthy = (
        result.exit_code == 0 and result.matched_all_steps and not result.timed_out
    )
    interrupted = any(
        event.get("event") == "llm_response"
        and event.get("data", {}).get("interrupted") is True
        for event in trace
    )
    recovery_text = _conversation_text(requests[2]) if len(requests) == 4 else ""
    reset_text = _conversation_text(requests[3]) if len(requests) == 4 else ""
    from assessments.runner.expectations import json_objects as reader

    totals = [
        {key: row[key] for key in ("prompt_tokens", "completion_tokens")}
        for row in reader(result.output)
    ]
    usage_ok = totals == [
        {"prompt_tokens": 1, "completion_tokens": 1},
        {"prompt_tokens": 2, "completion_tokens": 2},
        {"prompt_tokens": 0, "completion_tokens": 0},
        {"prompt_tokens": 1, "completion_tokens": 1},
    ]
    interruption_ok = (
        healthy
        and interrupted
        and "INTERRUPTION_PREFIX" in result.output
        and "INTERRUPTION_TAIL" not in result.output
        and "RECOVERY_USER_MARKER" in recovery_text
        and all(
            marker in recovery_text
            for marker in ("COMPLETED_USER_MARKER", "COMPLETED_REPLY")
        )
        and all(
            marker not in recovery_text
            for marker in (
                "INTERRUPT_USER_MARKER",
                "INTERRUPTION_PREFIX",
                "INTERRUPTION_TAIL",
            )
        )
        and usage_ok
        and validate_requests(requests, require_history=False).ok
    )
    reset_ok = (
        healthy
        and "RESET_USER_MARKER" in reset_text
        and all(
            marker not in reset_text
            for marker in (
                "COMPLETED_USER_MARKER",
                "COMPLETED_REPLY",
                "INTERRUPT_USER_MARKER",
                "INTERRUPTION_PREFIX",
                "RECOVERY_USER_MARKER",
                "RECOVERY_REPLY",
            )
        )
        and usage_ok
        and validate_requests(requests, require_history=False).ok
    )
    return [
        passed("stream_interruption_and_recovery", "W1.3")
        if interruption_ok
        else failed(
            "stream_interruption_and_recovery",
            f"trace={interrupted}, requests={len(requests)}, pty={result}",
            "W1.3",
        ),
        passed("reset_clears_next_request", "W1.2")
        if reset_ok
        else failed(
            "reset_clears_next_request",
            f"reset request={reset_text!r}, pty={result}",
            "W1.2",
        ),
    ]


def _conversation_text(request):
    return " ".join(
        str(message.get("content", ""))
        for message in request.get("messages", [])
        if message.get("role") in {"user", "assistant", "tool"}
    )
