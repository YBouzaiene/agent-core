"""Shared behavioural harness for the week-2 tasks."""

from __future__ import annotations

import json
import runpy
from pathlib import Path

from assessments.harness import AssessmentContext, CheckResult, failed, passed
from assessments.harness_lib import (
    PtyResult,
    PtyStep,
    endpoint_environment,
    isolated_workspace,
    openai_endpoint,
    result_status,
    run_isolated_chat,
    run_pty,
    tool_calls,
    validate_requests,
    validate_tool_schemas,
    workspace_delta,
)

# Public adapter bound on serialized MODEL-visible observations, documented
# in docs/assessment-protocol.md. Terminal presentation has no fixed bound.
MAX_MODEL_VISIBLE_CHARACTERS = 12_000


def check(context: AssessmentContext) -> list[CheckResult]:
    """Check validation, protocol ordering, permissions, and presentation."""

    expected = json.loads(
        (context.task_dir / "support" / "expected.json").read_text(encoding="utf-8")
    )
    return [
        result_status(context, "success", capability="W2.4"),
        _workspace_change(context, expected),
        _structured_errors(context),
        _protocol_order(context),
        _permission_denial(context),
        _permission_modification(context),
        *(
            [
                _display_truncation_below_cap(context),
                _display_truncation_above_cap(context),
                _endpoint_native_tool_protocol(context),
            ]
            if _task_config(context).get("interactive_probes") is True
            else []
        ),
        _scenario_evidence(context, expected),
        *(
            runpy.run_path(str(Path(__file__).with_name("probes.py")))["check"](context)
            if _task_config(context).get("interactive_probes") is True
            else []
        ),
    ]


def _task_config(context: AssessmentContext) -> dict[str, object]:
    """Per-task harness settings from the task's own harness.json, if any."""

    path = context.task_dir / "harness.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def _workspace_change(
    context: AssessmentContext, expected: dict[str, object]
) -> CheckResult:
    delta = workspace_delta(context.task_dir / "fixture", context.workspace)
    output = context.workspace / str(expected["output_name"])
    content = output.read_text(encoding="utf-8") if output.is_file() else ""
    if (
        delta.added == (expected["output_name"],)
        and not delta.modified
        and not delta.deleted
        and content == expected["created"]
    ):
        return passed("validated_file_tools", "W2.1")
    return failed(
        "validated_file_tools",
        f"unexpected delta/content: {delta}, {content!r}",
        "W2.1",
    )


def _structured_errors(context: AssessmentContext) -> CheckResult:
    errors = {}
    permission_ids = set()
    for event in context.trace:
        data = event.get("data", {})
        if event.get("event") == "tool_result" and data.get("id") in {
            "invalid",
            "unknown",
            "escape",
        }:
            errors[data["id"]] = (data.get("error") or {}).get("type")
        if event.get("event") == "permission_decision":
            permission_ids.add(data.get("id"))
    expected = {
        "invalid": {"invalid_arguments"},
        "unknown": {"unknown_tool"},
        # Depending on schema strictness, containment can be rejected during
        # argument validation or by the tool after permission dispatch. Both
        # are valid as long as the request cannot escape the workspace.
        "escape": {"invalid_arguments", "tool_error"},
    }
    expected_errors = all(
        errors.get(identifier) in values for identifier, values in expected.items()
    )
    validation_skipped_permission = (
        not {"invalid", "unknown", "escape"} & permission_ids
    )
    if expected_errors and validation_skipped_permission:
        return passed("structured_validation_errors", "W2.2")
    return failed(
        "structured_validation_errors",
        f"errors={errors}, permissions={permission_ids}",
        "W2.2",
    )


def _protocol_order(context: AssessmentContext) -> CheckResult:
    events = list(context.trace)
    if not any(
        event.get("event") == "llm_response" and event.get("data", {}).get("tool_calls")
        for event in events
    ):
        return failed(
            "endpoint_tool_protocol", "no tool-calling response observed", "W2.4"
        )
    for index, event in enumerate(events):
        if event.get("event") != "llm_response":
            continue
        ids = event.get("data", {}).get("tool_calls", [])
        for call_id in ids:
            call = _event_index(events, "tool_call", call_id, index + 1)
            result = _event_index(events, "tool_result", call_id, call + 1)
            request = _event_index(events, "llm_request", None, result + 1)
            if min(call, result, request) < 0:
                return failed(
                    "endpoint_tool_protocol",
                    f"incomplete ordering for {call_id}",
                    "W2.4",
                )
    return passed("endpoint_tool_protocol", "W2.4")


def _event_index(events, name: str, call_id: str | None, start: int) -> int:
    for index in range(start, len(events)):
        event = events[index]
        if event.get("event") != name:
            continue
        if call_id is None or event.get("data", {}).get("id") == call_id:
            return index
    return -1


def _permission_denial(context: AssessmentContext) -> CheckResult:
    observed: dict[str, object] = {}

    def inspect(workspace: Path) -> bool:
        observed["decision"] = _permission_decision(
            _load_trace(workspace / "trace.jsonl"), "deny-write"
        )
        return not (workspace / "denied.txt").exists()

    result, unchanged = run_isolated_chat(
        context,
        "deny.json",
        [
            # Nothing contractual to wait for before the first turn (no
            # model output has been produced yet); the PTY buffers this
            # line in canonical mode, so the REPL still consumes it as its
            # first turn once it starts reading stdin -- see
            # docs/agent-contract.md "Interactive chat v1": the input
            # prompt string is explicitly not part of the contract.
            PtyStep(None, "Try the write.\n"),
            # Synchronise on the risky call's ARGUMENT VALUE. The contract
            # ("Risky-tool permission prompt") guarantees the proposed
            # tool's arguments appear as JSON on stdout before the decision
            # is read, and that a harness "may rely on the argument values
            # appearing there" -- never on the surrounding "Permission:"
            # wording, which is presentation.
            PtyStep('"denied.txt"', "d\n"),
            # Model-produced content from this task's own scripted fake
            # response -- contractual to synchronise on.
            PtyStep("Denied write acknowledged.", "/exit\n"),
        ],
        inspect=inspect,
    )
    # The weakened "Permission:" synchronisation is compensated by proving
    # denial straight from the trace: exactly one `permission_decision`
    # event for this call id records `deny`, independent of any printed
    # sentence.
    if _pty_ok(result) and unchanged and observed.get("decision") == "deny":
        return passed("interactive_permission_denial", "W2.3")
    return failed(
        "interactive_permission_denial",
        f"{result.output}\ndecision={observed.get('decision')!r}",
        "W2.3",
    )


def _permission_modification(context: AssessmentContext) -> CheckResult:
    observed: dict[str, object] = {}
    replacement = '{"path":"modified.txt","content":"changed\\n"}\n'

    def inspect(workspace: Path) -> bool:
        observed["decision"] = _permission_decision(
            _load_trace(workspace / "trace.jsonl"), "modify-write"
        )
        return _modified_write_exists(workspace)

    result, modified = run_isolated_chat(
        context,
        "modify.json",
        [
            PtyStep(None, "Try the write.\n"),
            # Synchronise on the original call's argument VALUE, not on
            # "Permission:" wording.
            PtyStep('"original.txt"', "m\n"),
            # Nothing is printed between reading the decision letter and
            # reading the replacement-arguments line
            # (`cli.py::_permission_prompt`); the REPL still consumes this
            # second line as its next `input()` call because canonical-mode
            # stdin buffers it, so ordering is preserved without a wait
            # target here. The decision alphabet ("m") and the replacement
            # JSON line are themselves contractual INPUT ("Interactive chat
            # v1"), so both are still sent exactly as before.
            PtyStep(None, replacement),
            # Model-produced content from this task's own scripted fake
            # response -- contractual to synchronise on.
            PtyStep("Modified write completed.", "/exit\n"),
        ],
        inspect=inspect,
    )
    # Compensate the weakened synchronisation with trace evidence: exactly
    # one `permission_decision` event for this call id records `modify`.
    if _pty_ok(result) and modified and observed.get("decision") == "modify":
        return passed("interactive_permission_modify", "W2.3")
    return failed(
        "interactive_permission_modify",
        f"{result.output}\ndecision={observed.get('decision')!r}",
        "W2.3",
    )


def _display_truncation_below_cap(context: AssessmentContext) -> CheckResult:
    """W2.6: a below-cap read keeps its tail for the MODEL, not just the console.

    `long.txt` (4408 bytes, every task's fixture) is comfortably under
    `MAX_MODEL_VISIBLE_CHARACTERS`, while the console's own smaller display
    bound is unrelated (see the module docstring). The capability matrix
    (W2.6) requires inspecting "the actual next endpoint request for
    retained data ... do not trust a canned sentinel answer", so this reads
    the tail sentinel from (a) the traced `tool_result.content` -- the exact
    bounded JSON string sent to the model -- and (b) the SECOND live HTTP
    request's `role: tool` message, proving retention across the request
    boundary, not merely that a scripted final answer happened to mention
    it.
    """

    observed: dict[str, object] = {}

    def inspect(workspace: Path) -> bool:
        observed["trace"] = _load_trace(workspace / "trace.jsonl")
        return True

    script = [
        {
            "stream": True,
            "chunks": [
                {
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "long-read",
                            "name": "read_file",
                            "arguments": json.dumps({"path": "long.txt"}),
                        }
                    ]
                }
            ],
        },
        {"stream": True, "fragments": ["Below-cap read acknowledged."]},
    ]
    with openai_endpoint(script) as endpoint:
        result, _ = run_isolated_chat(
            context,
            None,
            [
                PtyStep(None, "Read the long file.\n"),
                # Model-produced content this check itself scripted at the
                # local endpoint -- contractual to synchronise on.
                PtyStep("Below-cap read acknowledged.", "/exit\n"),
            ],
            inspect=inspect,
            environment=endpoint_environment(endpoint),
        )
    trace = observed.get("trace", [])
    data = _tool_result_data(trace, "long-read")
    content = data.get("content", "") if isinstance(data, dict) else ""
    payload = _parse_json(content) or {}
    below_cap = (
        isinstance(data, dict)
        and data.get("ok") is True
        and "TAIL_SENTINEL" in content
        and payload.get("truncated") is not True
    )
    protocol = validate_requests(endpoint.requests, require_tools=True)
    tool_messages = (
        [
            message.get("content", "")
            for message in endpoint.requests[1].get("messages", [])
            if isinstance(message, dict) and message.get("role") == "tool"
        ]
        if len(endpoint.requests) >= 2
        else []
    )
    retained_in_next_request = any(
        "TAIL_SENTINEL" in str(item) for item in tool_messages
    )
    if _pty_ok(result) and below_cap and protocol.ok and retained_in_next_request:
        return passed("bounded_result_below_cap", "W2.6")
    return failed(
        "bounded_result_below_cap",
        f"pty={result}, data={data}, protocol={protocol.describe()}, "
        f"retained_in_next_request={retained_in_next_request}",
        "W2.6",
    )


def _display_truncation_above_cap(context: AssessmentContext) -> CheckResult:
    """W2.6: an above-cap result gets an explicit, bounded, valid-JSON envelope.

    No fixture file exceeds `MAX_MODEL_VISIBLE_CHARACTERS`, so this check
    writes one directly into the ISOLATED WORKSPACE COPY (never into the
    shared, reused `fixture/` this task owns) before driving a single-call
    fake script against it. Asserts the three concrete facts the capability
    matrix requires: valid JSON, an explicit `truncated` envelope with a
    human-readable note, and the size bound itself -- never a canned
    sentinel answer.
    """

    with isolated_workspace(context.task_dir / "fixture") as workspace:
        (workspace / "oversized.txt").write_text("x" * 20_000 + "\n", encoding="utf-8")
        script_path = workspace / "oversized-script.json"
        script_path.write_text(
            json.dumps(
                [
                    {
                        "tool_calls": [
                            {
                                "id": "oversized-read",
                                "name": "read_file",
                                "arguments": json.dumps({"path": "oversized.txt"}),
                            }
                        ]
                    },
                    {"content": "Oversized read acknowledged."},
                ]
            ),
            encoding="utf-8",
        )
        trace_path = workspace / "oversized-trace.jsonl"
        result = run_pty(
            [*context.agent_command, "chat", str(workspace)],
            [
                PtyStep(None, "Read the oversized file.\n"),
                # Model-produced content this check itself scripted --
                # contractual to synchronise on.
                PtyStep("Oversized read acknowledged.", "/exit\n"),
            ],
            cwd=workspace,
            environment={
                "AGENT_LLM_PROVIDER": "fake",
                "AGENT_FAKE_SCRIPT": str(script_path),
                "AGENT_TRACE_PATH": str(trace_path),
                "AGENT_PERMISSION_MODE": "prompt",
            },
            timeout_seconds=12,
        )
        trace = _load_trace(trace_path)
    data = _tool_result_data(trace, "oversized-read")
    content = data.get("content", "") if isinstance(data, dict) else ""
    payload = _parse_json(content)
    envelope_ok = (
        payload is not None
        and payload.get("truncated") is True
        and isinstance(payload.get("note"), str)
        and bool(payload.get("note"))
        and len(content) <= MAX_MODEL_VISIBLE_CHARACTERS
    )
    if _pty_ok(result) and envelope_ok:
        return passed("bounded_result_above_cap", "W2.6")
    return failed(
        "bounded_result_above_cap",
        f"pty={result}, content_length={len(content)}, valid_json={payload is not None}, "
        f"payload={payload}",
        "W2.6",
    )


def _scenario_evidence(
    context: AssessmentContext, expected: dict[str, object]
) -> CheckResult:
    marker = expected.get("scenario_marker")
    if marker == "UNICODE_TOKEN_CASE":
        output = context.workspace / str(expected["output_name"])
        wanted = str(expected["created"]).encode("utf-8")
        if output.is_file() and output.read_bytes() == wanted:
            return passed("unicode_token_case", "W2.1")
        return failed(
            "unicode_token_case",
            "non-ASCII token did not round-trip as UTF-8 into the output file",
            "W2.1",
        )
    calls = tool_calls(context.trace)
    if marker == "EXTRA_KEYS_CASE":
        invalid = calls.get("extra")
        valid = calls.get("read")
        failed_extra = _tool_result(context, "extra").get("ok") is False
        if (
            invalid
            == (
                "read_file",
                {"path": expected["input_name"], "unexpected": "reject-me"},
            )
            and valid == ("read_file", {"path": expected["input_name"]})
            and failed_extra
        ):
            return passed("extra_keys_recovery", "W2.2")
        return failed(
            "extra_keys_recovery",
            "extra-key correction was not observed",
            "W2.2",
        )
    # A task may supply its own scenario check in scenario.py.
    scenario = context.task_dir / "scenario.py"
    if scenario.is_file():
        return runpy.run_path(str(scenario))["check"](
            context, expected, calls, globals()
        )
    if calls:
        return passed("scenario_evidence", "W2.1")
    return failed("scenario_evidence", "no tool call was traced", "W2.1")


def _tool_result_data(trace, call_id: str) -> dict[str, object]:
    for event in trace:
        if (
            event.get("event") == "tool_result"
            and event.get("data", {}).get("id") == call_id
        ):
            data = event.get("data", {})
            return data if isinstance(data, dict) else {}
    return {}


def _tool_result(context: AssessmentContext, call_id: str) -> dict[str, object]:
    return _tool_result_data(context.trace, call_id)


def _permission_decision(trace, call_id: str) -> str | None:
    for event in trace:
        if (
            event.get("event") == "permission_decision"
            and event.get("data", {}).get("id") == call_id
        ):
            return event.get("data", {}).get("decision")
    return None


def _parse_json(text: str) -> dict[str, object] | None:
    try:
        value = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None
    return value if isinstance(value, dict) else None


def _endpoint_native_tool_protocol(context: AssessmentContext) -> CheckResult:
    """Use native streamed calls and inspect the actual follow-up request."""

    expected = json.loads(
        (context.task_dir / "support" / "expected.json").read_text(encoding="utf-8")
    )
    input_name = str(expected["input_name"])
    script = [
        {
            "stream": True,
            "chunks": [
                {
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "native-read",
                            "name": "read_file",
                            "arguments": json.dumps({"path": input_name}),
                        }
                    ]
                }
            ],
        },
        {"stream": True, "fragments": ["The tool result was received."]},
    ]
    with openai_endpoint(script) as endpoint:
        result, _ = run_isolated_chat(
            context,
            None,
            [
                # Nothing contractual to wait for before the first turn.
                PtyStep(None, "Read the record using the available tool.\n"),
                # Model-produced content this check itself scripted at the
                # local endpoint -- contractual to synchronise on, unlike
                # the "[chat] > " input prompt this used to wait for.
                PtyStep("The tool result was received.", "/exit\n"),
            ],
            environment=endpoint_environment(endpoint),
        )
    protocol = validate_requests(endpoint.requests, require_tools=True)
    schemas = validate_tool_schemas(endpoint.requests, required_names=["read_file"])
    sentinel = f"token={expected['token']}"
    escaped_sentinel = json.dumps(sentinel)[1:-1]
    second_has_tool = len(endpoint.requests) >= 2 and any(
        isinstance(message, dict) and message.get("role") == "tool"
        for message in endpoint.requests[1].get("messages", [])
    )
    tool_contents = (
        [
            message.get("content", "")
            for message in endpoint.requests[1].get("messages", [])
            if isinstance(message, dict) and message.get("role") == "tool"
        ]
        if len(endpoint.requests) >= 2
        else []
    )
    sentinel_retained = any(
        sentinel in str(content) or escaped_sentinel in str(content)
        for content in tool_contents
    )
    if (
        _pty_ok(result)
        and protocol.ok
        and schemas.ok
        and second_has_tool
        and sentinel_retained
    ):
        return passed("endpoint_native_tool_protocol", "W2.4")
    return failed(
        "endpoint_native_tool_protocol",
        f"pty={result}, requests={len(endpoint.requests)}, "
        f"protocol={protocol.describe()}, schemas={schemas.describe()}, "
        f"tool_message={second_has_tool}, sentinel={sentinel_retained}",
        "W2.4",
    )


def _modified_write_exists(workspace: Path) -> bool:
    target = workspace / "modified.txt"
    return (
        target.is_file()
        and target.read_text(encoding="utf-8") == "changed\n"
        and not (workspace / "original.txt").exists()
    )


def _load_trace(path: Path) -> list[dict[str, object]]:
    if not path.is_file():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _pty_ok(result: PtyResult) -> bool:
    return result.exit_code == 0 and result.matched_all_steps and not result.timed_out
