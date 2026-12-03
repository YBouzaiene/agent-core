"""Shared behavioural harness for the week-1 tasks."""

from __future__ import annotations

import json
import runpy
from pathlib import Path

from assessments.harness import AssessmentContext, CheckResult, failed, passed
from assessments.harness_lib import (
    PtyStep,
    answer_contains,
    code_answer_passes,
    endpoint_environment,
    event_count,
    isolated_workspace,
    message_contents,
    openai_endpoint,
    ordered_events,
    result_status,
    run_pty,
    validate_requests,
)


def check(context: AssessmentContext) -> list[CheckResult]:
    """Check run artifacts and a two-turn interactive conversation."""

    expected = json.loads(
        (context.task_dir / "support" / "expected.json").read_text(encoding="utf-8")
    )
    if context.metadata.capability == "code-answer":
        return _code_answer(context, expected)
    return [
        result_status(context, "success", capability="W1.6"),
        answer_contains(
            context,
            [expected["filename"], str(expected["threshold"]), ">="],
            name="boundary_explanation",
            capability="W1.2",
        ),
        ordered_events(
            context.trace,
            [
                "session_start",
                "user_turn",
                "llm_request",
                "llm_response",
                "task_result",
                "session_end",
            ],
            name="run_lifecycle",
            capability="W1.6",
        ),
        event_count(context.trace, "user_turn", 1, capability="W1.6"),
        _scenario_evidence(context, expected),
        _chat(context, expected),
        _endpoint_history(context),
        *(
            runpy.run_path(str(Path(__file__).with_name("probes.py")))["check"](context)
            if (context.task_dir / "support/tasks").is_dir()
            else []
        ),
        *(
            _fixture_cases(context)
            if (context.task_dir / "support/tasks").is_dir()
            else []
        ),
    ]


def _fixture_cases(context: AssessmentContext) -> list[CheckResult]:
    from assessments.runner.selection import run_tasks
    from assessments.task import discover_tasks

    directory = context.task_dir / "support/tasks"
    tasks = {task.metadata.task_id: task for task in discover_tasks(directory)}
    report = run_tasks(context.agent_command, [directory])
    # Each task maps its own case names to capabilities (W1.1 when absent).
    capabilities_file = context.task_dir / "capabilities.json"
    capabilities = (
        json.loads(capabilities_file.read_text(encoding="utf-8"))
        if capabilities_file.is_file()
        else {}
    )
    checks = []
    for result in report["results"]:
        check_name = tasks[result["task"]].metadata.report_check
        name = check_name.removeprefix("fixture_").replace("_", "-")
        message = "; ".join(
            check["message"] for check in result["checks"] if not check["passed"]
        )
        capability = capabilities.get(name, "W1.1")
        checks.append(
            passed("fixture_" + name.replace("-", "_"), capability)
            if result["passed"]
            else failed("fixture_" + name.replace("-", "_"), message, capability)
        )
    return checks


def _chat(context: AssessmentContext, expected: dict[str, object]) -> CheckResult:
    fake_script = context.task_dir / "fake-script.json"
    with isolated_workspace(context.task_dir / "fixture") as workspace:
        trace_path = workspace / "chat_trace.jsonl"
        result = run_pty(
            [*context.agent_command, "chat", str(workspace)],
            [
                # The very first send has nothing contractual to synchronise
                # on yet (no model output has been produced). The PTY buffers
                # this line in canonical mode, so the REPL still consumes it
                # as its first turn once it starts reading stdin -- see
                # docs/agent-contract.md "Interactive chat v1": the input
                # prompt string is explicitly not part of the contract.
                PtyStep(None, "Explain the supplied defect.\n"),
                # Model-produced content from this task's own scripted fake
                # response -- contractual to synchronise on.
                PtyStep(
                    str(expected["filename"]), "What exact boundary should pass?\n"
                ),
                PtyStep("Exact boundary:", "/status\n"),
                # Synchronise on the contract-guaranteed `/status` JSON KEY,
                # never on an exact value -- the token count is not part of
                # the public contract.
                PtyStep("prompt_tokens", "/exit\n"),
            ],
            cwd=workspace,
            environment={
                "AGENT_LLM_PROVIDER": "fake",
                "AGENT_FAKE_SCRIPT": str(fake_script),
                "AGENT_TRACE_PATH": str(trace_path),
            },
            timeout_seconds=10,
        )
        trace = _load_trace(trace_path)
    if (
        result.exit_code == 0
        and result.matched_all_steps
        and not result.timed_out
        and sum(event.get("event") == "user_turn" for event in trace) == 2
    ):
        return passed("two_turn_chat", "W1.2")
    return failed("two_turn_chat", "scripted chat failed\n" + result.output, "W1.2")


def _scenario_evidence(
    context: AssessmentContext, expected: dict[str, object]
) -> CheckResult:
    marker = expected.get("scenario_marker")
    output = context.stdout_path.read_text(encoding="utf-8")
    if marker is None:
        if any(event.get("event") == "llm_response" for event in context.trace):
            return passed("scenario_evidence", "W1.2")
        return failed("scenario_evidence", "no model response was traced", "W1.2")
    if str(marker) not in output:
        return failed("scenario_evidence", f"missing scenario marker: {marker}", "W1.2")
    if marker == "LARGE_CONTEXT_CASE":
        user_texts = [
            event.get("data", {}).get("text", "")
            for event in context.trace
            if event.get("event") == "user_turn"
        ]
        if not any(str(marker) in text and len(text) > 1000 for text in user_texts):
            return failed(
                "scenario_evidence",
                "large-context marker was not present in the supplied task excerpt",
                "W1.2",
            )
    return passed("scenario_evidence", "W1.2")


def _endpoint_history(context: AssessmentContext) -> CheckResult:
    """Exercise the real HTTP request path and validate retained history."""

    script = [
        {"stream": True, "fragments": ["first endpoint answer"]},
        {"stream": True, "fragments": ["second endpoint answer"]},
    ]
    with openai_endpoint(script) as endpoint:
        with isolated_workspace(context.task_dir / "fixture") as workspace:
            trace_path = workspace / "endpoint_trace.jsonl"
            result = run_pty(
                [*context.agent_command, "chat", str(workspace)],
                [
                    # Nothing contractual to wait for before the first turn.
                    PtyStep(None, "First endpoint turn.\n"),
                    # Synchronise on this local endpoint's own scripted
                    # fragment -- model-produced content the harness itself
                    # scripted, not presentation.
                    PtyStep("first endpoint answer", "Second endpoint turn.\n"),
                    PtyStep("second endpoint answer", "/exit\n"),
                ],
                cwd=workspace,
                environment={
                    **endpoint_environment(endpoint),
                    "AGENT_TRACE_PATH": str(trace_path),
                },
                timeout_seconds=10,
            )
    protocol = validate_requests(endpoint.requests)
    # `validate_requests(..., require_history=True)` already proves each
    # captured request retains the prior conversation as a strict prefix;
    # system policy messages may be rebuilt. Checking marker strings over ALL
    # requests together proves less than it looks: turn 1's own request
    # trivially contains "First endpoint turn.", so that alone can never
    # catch a framework that silently drops history on the *next* request.
    # Inspect the second request specifically, and require it to carry
    # forward both turn 1's user text and turn 1's assistant reply -- that is
    # what "retained" actually means.
    second_request_text = " ".join(
        message_contents(endpoint.requests[1:2], role="user")
        + message_contents(endpoint.requests[1:2], role="assistant")
    )
    retained_content = len(endpoint.requests) == 2 and all(
        marker in second_request_text
        for marker in (
            "First endpoint turn.",
            "first endpoint answer",
            "Second endpoint turn.",
        )
    )
    # Streamed chat requests ask the provider for usage in the final chunk.
    usage_requested = bool(endpoint.requests) and all(
        request.get("stream") is True
        and isinstance(request.get("stream_options"), dict)
        and request["stream_options"].get("include_usage") is True
        for request in endpoint.requests
    )
    if (
        result.exit_code == 0
        and result.matched_all_steps
        and not result.timed_out
        and protocol.ok
        and retained_content
        and usage_requested
    ):
        return passed("endpoint_history_protocol", "W1.6")
    return failed(
        "endpoint_history_protocol",
        f"pty={result}, requests={len(endpoint.requests)}, protocol={protocol.describe()}, "
        f"retained_content={retained_content}, "
        f"stream_options.include_usage={usage_requested}",
        "W1.6",
    )


def _load_trace(path) -> list[dict[str, object]]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _code_answer(context: AssessmentContext, problem: dict) -> list[CheckResult]:
    """A code answer must reach result.json byte for byte and pass its tests."""

    script = json.loads((context.task_dir / "fake-script.json").read_text("utf-8"))
    answer = context.result.get("answer") if context.result else None
    return [
        result_status(context, "success", capability="W1.6"),
        passed("answer_preserved_exactly", "W1.2")
        if answer == script[-1]["content"]
        else failed(
            "answer_preserved_exactly",
            "result answer differs from the model response",
            "W1.2",
        ),
        code_answer_passes(context, problem, capability="W1.2"),
        ordered_events(
            context.trace,
            [
                "session_start",
                "user_turn",
                "llm_request",
                "llm_response",
                "task_result",
                "session_end",
            ],
            name="run_lifecycle",
            capability="W1.6",
        ),
        event_count(context.trace, "user_turn", 1, capability="W1.6"),
    ]
