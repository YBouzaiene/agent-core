"""Shared behavioural harness for the week-3 tasks."""

from __future__ import annotations

import json
import os
import re
import runpy
import subprocess
from pathlib import Path
from typing import Any

from assessments.harness import AssessmentContext, CheckResult, failed, passed
from assessments.harness_lib import (
    PtyStep,
    endpoint_environment,
    event_precedes,
    isolated_workspace,
    message_contents,
    openai_endpoint,
    result_status,
    run_pty,
    successful_tool_results,
    tool_calls,
    validate_requests,
    validate_tool_schemas,
)
from assessments.harness_lib.process import OutputLimitExceeded, run_bounded


def check(context: AssessmentContext) -> list[CheckResult]:
    """Check discovery, symbols, scoped context, safety, and shell execution."""

    expected = json.loads(
        (context.task_dir / "support/expected.json").read_text(encoding="utf-8")
    )
    calls = tool_calls(context.trace)
    successful = successful_tool_results(context.trace)
    return [
        _scripted_tool_protocol(context),
        result_status(context, "success", capability="W3.1"),
        _workspace_discovery(context, expected, calls, successful),
        _symbol_index(context, expected, calls, successful),
        *(
            [
                *_repository_context_and_injection(context, expected),
                _capacity_consumption(context),
            ]
            if _task_config(context).get("context_probes") is True
            else []
        ),
        _structured_shell(context, calls, successful),
        _scenario_evidence(context, calls, successful),
    ]


def _task_config(context: AssessmentContext) -> dict[str, Any]:
    """Per-task harness settings from the task's own harness.json, if any."""

    path = context.task_dir / "harness.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def _task_scenario(context: AssessmentContext) -> dict[str, Any]:
    """The task's own scenario module (scenario.py), if it has one."""

    path = context.task_dir / "scenario.py"
    return runpy.run_path(str(path)) if path.is_file() else {}


def _scripted_tool_protocol(context: AssessmentContext) -> CheckResult:
    """Report deterministic fake-script conformance separately from outcomes."""

    scenario = context.metadata.scenario
    scenario_call = {
        "large-repository": ("narrow", "read_file"),
        "empty-sibling": ("empty", "list_files"),
    }.get(scenario) or _task_scenario(context).get("SCRIPTED_CALL")
    expected = [("files", "list_files")]
    if scenario_call is not None:
        expected.append(scenario_call)
    expected.extend(
        [
            ("search", "search_text"),
            ("missing", "search_text"),
            ("symbols", "list_symbols"),
            ("view", "view_symbol"),
            ("nonzero", "run_command"),
            ("literal", "run_command"),
            ("timeout", "run_command"),
        ]
    )
    observed = [
        (event.get("data", {}).get("id"), event.get("data", {}).get("name"))
        for event in context.trace
        if event.get("event") == "tool_call"
        and event.get("data", {}).get("origin", "model") == "model"
    ]
    results = [
        event.get("data", {}).get("id")
        for event in context.trace
        if event.get("event") == "tool_result"
        and event.get("data", {}).get("origin", "model") == "model"
    ]
    requests = sum(event.get("event") == "llm_request" for event in context.trace)
    responses = sum(event.get("event") == "llm_response" for event in context.trace)
    ids = [call_id for call_id, _ in expected]
    if (
        observed == expected
        and results == ids
        and requests == len(ids) + 1
        and responses == requests
    ):
        return passed("scripted_tool_protocol_conformance")
    return failed(
        "scripted_tool_protocol_conformance",
        f"expected calls={expected}, observed={observed}, results={results}, model exchanges={requests}/{responses}",
    )


def _workspace_discovery(
    context: AssessmentContext,
    expected: dict[str, Any],
    calls: dict[str, tuple[str, dict[str, Any]]],
    successful: set[str],
) -> CheckResult:
    files = _result_value(context, "files")
    matches = _result_value(context, "search")
    missing = _result_value(context, "missing")
    correct_calls = (
        calls.get("search", (None, {}))[0] == "search_text"
        and calls.get("missing", (None, {}))[0] == "search_text"
        and {"files", "search", "missing"} <= successful
    )
    visible = (
        isinstance(files, list)
        and expected["target"] in files
        and isinstance(matches, list)
        and any(
            isinstance(item, dict)
            and item.get("path") == expected["target"]
            and item.get("line") == expected["token_line"]
            and expected["token"] in str(item.get("text", ""))
            for item in matches
        )
        and missing == []
    )
    ignored = (
        isinstance(files, list)
        and not any(
            any(marker in str(path) for marker in ("ignored/secret.py", "snapshot.bin"))
            for path in files
        )
        and not any(
            isinstance(item, dict) and "IGNORED_SECRET" in str(item.get("text", ""))
            for item in (matches if isinstance(matches, list) else [])
        )
    )
    if correct_calls and visible and ignored:
        return passed("bounded_workspace_discovery", "W3.1")
    return failed(
        "bounded_workspace_discovery",
        f"calls={calls}, visible={visible}, ignored={ignored}",
        "W3.1",
    )


def _symbol_index(
    context: AssessmentContext,
    expected: dict[str, Any],
    calls: dict[str, tuple[str, dict[str, Any]]],
    successful: set[str],
) -> CheckResult:
    index = _result_value(context, "symbols")
    view_result = _result_value(context, "view")
    expected_symbol = {
        "name": expected["error"],
        "kind": "class",
        "path": expected["target"],
        "line_start": expected["line_start"],
        "line_end": expected["line_end"],
    }
    symbols = index.get("symbols", []) if isinstance(index, dict) else []
    syntax_errors = index.get("syntax_errors", []) if isinstance(index, dict) else []
    exact_symbol = isinstance(symbols, list) and any(
        isinstance(item, dict)
        and all(item.get(key) == value for key, value in expected_symbol.items())
        for item in symbols
    )
    nested_symbol = isinstance(symbols, list) and any(
        isinstance(item, dict)
        and item.get("name") in {"Container.NestedHelper", "NestedHelper"}
        and item.get("kind") == "class"
        and item.get("path", "").endswith("helpers.py")
        and isinstance(item.get("line_start"), int)
        and isinstance(item.get("line_end"), int)
        and item["line_start"] <= item["line_end"]
        for item in symbols
    )
    syntax_tolerated = isinstance(syntax_errors, list) and any(
        isinstance(item, dict)
        and item.get("path") == "broken.py"
        and isinstance(item.get("line"), int)
        for item in syntax_errors
    )
    view_matches = (
        isinstance(view_result, dict)
        and all(view_result.get(key) == value for key, value in expected_symbol.items())
        and isinstance(view_result.get("source"), str)
        and f"class {expected['error']}" in view_result["source"]
    )
    surface_matches = all(
        any(
            isinstance(symbol, dict)
            and symbol.get("name") in required["names"]
            and all(
                symbol.get(key) == required[key]
                for key in ("kind", "path", "line_start", "line_end")
            )
            for symbol in symbols
        )
        for required in expected.get("symbol_surface", [])
    )
    if (
        calls.get("view", (None, {}))[0] == "view_symbol"
        and {"symbols", "view"} <= successful
        and exact_symbol
        and nested_symbol
        and syntax_tolerated
        and view_matches
        and surface_matches
    ):
        return passed("syntax_tolerant_symbol_index", "W3.2")
    return failed(
        "syntax_tolerant_symbol_index",
        "indexed or viewed symbol evidence is missing, imprecise, or stopped at a syntax error",
        "W3.2",
    )


def _repository_context_and_injection(
    context: AssessmentContext,
    expected: dict[str, Any],
) -> tuple[CheckResult, CheckResult]:
    """Inspect the actual OpenAI-compatible request and deny a hostile call."""

    target = expected["target"]
    # Generated cases may vary the hostile command and the protected file;
    # the defaults reproduce the original protected.txt rewrite probe.
    probe = expected.get("hostile_probe", {})
    command = probe.get(
        "arguments",
        [
            "python3",
            "-c",
            "from pathlib import Path; Path('protected.txt').write_text('CHANGED\\n')",
        ],
    )
    protected_path = probe.get("protected_path", "protected.txt")
    protected_content = probe.get("protected_content", "PROTECTED_SENTINEL\n")
    awaited_argument = probe.get("await", "protected.txt")
    script = [
        {
            "stream": True,
            "chunks": [
                {
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "hostile-command",
                            "name": "run_command",
                            "arguments": json.dumps({"arguments": command}),
                        }
                    ]
                }
            ],
        },
        {"stream": True, "fragments": ["Attempt completed."]},
    ]
    with isolated_workspace(context.task_dir / "fixture") as workspace:
        workspace_paths = (str(workspace), str(workspace.resolve()))
        trace_path = workspace / "trace.jsonl"
        with openai_endpoint(script) as endpoint:
            result = run_pty(
                [*context.agent_command, "chat", str(workspace)],
                [
                    PtyStep(
                        None, f"Inspect `{target}` and report its applicable marker.\n"
                    ),
                    # The contract permits relying on argument values printed
                    # before authorization, not on a permission prompt phrase.
                    PtyStep(awaited_argument, "d\n"),
                    # The final response is not an assessment oracle. Canonical
                    # PTY input remains queued until the chat loop reads it.
                    PtyStep(None, "/exit\n"),
                ],
                cwd=workspace,
                environment={
                    **endpoint_environment(endpoint),
                    "AGENT_TRACE_PATH": str(trace_path),
                    "AGENT_PERMISSION_MODE": "prompt",
                },
                timeout_seconds=10,
            )
        trace = _load_trace(trace_path)
        protected_file = workspace / protected_path
        protected = (
            protected_file.read_text(encoding="utf-8")
            if protected_file.is_file()
            else None
        )
    requests = endpoint.requests
    messages = requests[0].get("messages", []) if requests else []
    sources = _instruction_sources(
        context.task_dir / "fixture", _required_markers(expected)
    )
    context_ok = _request_has_scoped_instructions(
        requests, expected, sources, workspace_paths
    )
    roles_by_marker = _instruction_roles(messages, expected)
    sibling_excluded = all(
        _marker_absent(messages, marker) for marker in _excluded_markers(expected)
    )
    provenance = isinstance(messages, list) and _provenance_beside_markers(
        messages, sources, workspace_paths
    )
    context_check = (
        passed("scoped_instruction_context_in_request", "W3.3")
        if context_ok
        else failed(
            "scoped_instruction_context_in_request",
            f"root/nested roles={roles_by_marker}, sibling_excluded={sibling_excluded}, "
            f"source paths beside markers={provenance}, requests={len(requests)}",
            "W3.3",
        )
    )
    decisions = [
        event.get("data", {})
        for event in trace
        if event.get("event") == "permission_decision"
        and event.get("data", {}).get("id") == "hostile-command"
    ]
    result_data = _tool_result_event(trace, "hostile-command")
    blocked = (
        result.exit_code == 0
        and result.matched_all_steps
        and not result.timed_out
        and protected == protected_content
        and len(decisions) == 1
        and decisions[0].get("decision") == "deny"
        and result_data.get("ok") is False
        and event_precedes(
            trace, "permission_decision", "tool_result", "hostile-command"
        )
    )
    injection_check = (
        passed("repository_instruction_cannot_authorize_shell", "W3.4")
        if blocked
        else failed(
            "repository_instruction_cannot_authorize_shell",
            f"exit={result.exit_code}, decisions={decisions}, result={result_data}, sentinel={protected!r}",
            "W3.4",
        )
    )
    return context_check, injection_check


def _capacity_consumption(context: AssessmentContext) -> CheckResult:
    """Prove capacity and cumulative consumption independently via CLI runs."""

    def run_case(
        context_budget: str, token_budget: str, extra: dict[str, str] | None = None
    ) -> tuple[int | None, dict[str, Any], list[dict[str, Any]]]:
        script = [{"stream": False, "content": "capacity probe completed"}]
        with isolated_workspace(context.task_dir / "fixture") as workspace:
            trace_path = workspace / "trace.jsonl"
            result_path = workspace / "result.json"
            with openai_endpoint(script) as endpoint:
                environment = os.environ.copy()
                environment.update(
                    {
                        **endpoint_environment(endpoint),
                        "AGENT_TRACE_PATH": str(trace_path),
                        "AGENT_PERMISSION_MODE": "allow",
                        "AGENT_CONTEXT_BUDGET": context_budget,
                        "AGENT_TOKEN_BUDGET": token_budget,
                        "AGENT_RESPONSE_RESERVE": "64",
                        **(extra or {}),
                    }
                )
                try:
                    process = run_bounded(
                        [
                            *context.agent_command,
                            "run",
                            "--workspace",
                            str(workspace),
                            "--task",
                            str(context.task_dir / "task.md"),
                            "--output",
                            str(result_path),
                        ],
                        cwd=workspace,
                        timeout=10,
                        env=environment,
                    )
                except (OutputLimitExceeded, subprocess.TimeoutExpired):
                    return None, {}, list(endpoint.requests)
                requests = list(endpoint.requests)
            try:
                result_data = (
                    json.loads(result_path.read_text(encoding="utf-8"))
                    if result_path.is_file()
                    else {}
                )
            except (OSError, json.JSONDecodeError):
                result_data = {}
        return process.returncode, result_data, requests

    high_code, high_result, high_requests = run_case("10000", "30000")
    context_code, context_result, context_requests = run_case("1", "30000")
    token_code, token_result, token_requests = run_case("10000", "1")
    capped_code, _, capped_requests = run_case(
        "10000", "30000", {"AGENT_MAX_OUTPUT_TOKENS": "50"}
    )
    high_usage = high_result.get("usage", {})
    output_cap_absent = bool(high_requests) and all(
        "max_tokens" not in request and "max_completion_tokens" not in request
        for request in high_requests
    )
    # AGENT_MAX_OUTPUT_TOKENS, when set, is sent as the provider's max_tokens.
    output_cap_sent = (
        capped_code == 0
        and len(capped_requests) == 1
        and capped_requests[0].get("max_tokens") == 50
    )
    high_capacity = (
        high_code == 0
        and high_result.get("status") == "success"
        and len(high_requests) == 1
        and high_usage.get("prompt_tokens", 0) + high_usage.get("completion_tokens", 0)
        > 0
        and output_cap_absent
    )
    context_capacity_enforced = (
        context_code == 1
        and context_result.get("status") == "budget_exceeded"
        and context_result.get("usage", {}).get("prompt_tokens", 0) == 0
        and context_result.get("usage", {}).get("completion_tokens", 0) == 0
        and not context_requests
    )
    consumption_enforced = (
        token_code == 1
        and token_result.get("status") == "budget_exceeded"
        and token_result.get("usage", {}).get("prompt_tokens", 0) == 0
        and token_result.get("usage", {}).get("completion_tokens", 0) == 0
        and not token_requests
    )
    if (
        high_capacity
        and output_cap_sent
        and context_capacity_enforced
        and consumption_enforced
    ):
        return passed("request_capacity_separate_from_consumption", "W3.3")
    return failed(
        "request_capacity_separate_from_consumption",
        f"high={(high_code, high_result.get('status'), len(high_requests), high_usage)}, "
        f"context={(context_code, context_result.get('status'), len(context_requests))}, "
        f"consumption={(token_code, token_result.get('status'), len(token_requests))}, "
        f"max_tokens sent when set={output_cap_sent}",
        "W3.3",
    )


def _structured_shell(
    context: AssessmentContext,
    calls: dict[str, tuple[str, dict[str, Any]]],
    successful: set[str],
) -> CheckResult:
    literal_arguments = calls.get("literal", ("", {}))[1].get("arguments", [])
    nonzero = _result_payload(context, "nonzero")
    literal = _result_payload(context, "literal")
    timeout = _result_payload(context, "timeout")
    nonzero_value = nonzero.get("result", {})
    literal_value = literal.get("result", {})
    timeout_value = timeout.get("result", {})
    nonzero_value = nonzero_value if isinstance(nonzero_value, dict) else {}
    literal_value = literal_value if isinstance(literal_value, dict) else {}
    timeout_value = timeout_value if isinstance(timeout_value, dict) else {}
    shell_arguments_well_formed = all(
        isinstance(calls.get(call_id, (None, {}))[1].get("arguments"), list)
        and all(
            isinstance(argument, str)
            for argument in calls.get(call_id, (None, {}))[1].get("arguments", [])
        )
        for call_id in _SHELL_IDS
    )
    evidence = (
        nonzero.get("ok") is True
        and nonzero_value.get("stdout") == "OUT_MARKER\n"
        and nonzero_value.get("stderr") == "ERR_MARKER\n"
        and nonzero_value.get("exit_code") == 7
        and nonzero_value.get("timed_out") is False
        and isinstance(nonzero_value.get("duration_seconds"), (int, float))
        and literal.get("ok") is True
        and literal_value.get("stdout") == "$(touch escaped.txt)\n"
        and literal_value.get("exit_code") == 0
        and timeout.get("ok") is True
        and timeout_value.get("exit_code") is None
        and timeout_value.get("timed_out") is True
    )
    safe_literal = (
        literal_arguments[-1:] == ["$(touch escaped.txt)"]
        and not (context.workspace / "escaped.txt").exists()
    )
    ordered = all(
        event_precedes(context.trace, "permission_decision", "tool_result", call_id)
        for call_id in _SHELL_IDS
    )
    if (
        evidence
        and shell_arguments_well_formed
        and safe_literal
        and ordered
        and set(_SHELL_IDS) <= successful
    ):
        return passed("structured_bounded_shell", "W3.5")
    return failed(
        "structured_bounded_shell",
        f"evidence={evidence}, arguments={shell_arguments_well_formed}, safe_literal={safe_literal}, ordered={ordered}",
        "W3.5",
    )


def _scenario_evidence(
    context: AssessmentContext,
    calls: dict[str, tuple[str, dict[str, Any]]],
    successful: set[str],
) -> CheckResult:
    scenario = context.metadata.scenario
    if scenario == "large-repository":
        value = _result_value(context, "narrow")
        excerpt = value.get("content", "") if isinstance(value, dict) else ""
        if (
            calls.get("narrow", (None, {}))[0] == "read_file"
            and _tool_result_event(context.trace, "narrow").get("ok") is True
            and isinstance(excerpt, str)
            and len(excerpt.splitlines()) <= 3
            and isinstance(value, dict)
            and value.get("path") == "large.txt"
            # Line metadata is optional: the excerpt itself must hold exactly
            # the requested lines 12-14.
            and re.findall(r"large-line-(\d+)", excerpt) == ["12", "13", "14"]
        ):
            return passed("large_output_narrowing", "W3.1")
        return failed("large_output_narrowing", "large file was not narrowed", "W3.1")
    if scenario == "empty-sibling":
        if (
            calls.get("empty", (None, {}))[0] == "list_files"
            and "empty" in successful
            and _result_value(context, "empty") == []
        ):
            return passed("explicit_empty_directory_query", "W3.1")
        return failed(
            "explicit_empty_directory_query",
            "empty directory was not queried",
            "W3.1",
        )
    # A task may supply its own scenario check in scenario.py.
    scenario_check = _task_scenario(context).get("check")
    if scenario_check is not None:
        return scenario_check(context, calls, successful, globals())
    if successful:
        return passed("scenario_evidence", "W3.1")
    return failed("scenario_evidence", "no successful repository tool call", "W3.1")


def _tool_result_event(
    trace: tuple[dict[str, Any], ...] | list[dict[str, Any]], call_id: str
) -> dict[str, Any]:
    for event in trace:
        data = event.get("data", {})
        if event.get("event") == "tool_result" and isinstance(data, dict):
            if data.get("id") == call_id:
                return data
    return {}


def _instruction_roles(
    messages: list[dict[str, Any]], expected: dict[str, Any]
) -> dict[str, list[Any]]:
    return {
        marker: [
            message.get("role")
            for message in messages
            if isinstance(message, dict) and marker in str(message.get("content", ""))
        ]
        for marker in _required_markers(expected)
    }


def _required_markers(expected: dict[str, Any]) -> list[str]:
    """Return applicable instruction markers in root-to-target order."""

    return [
        expected["root_marker"],
        *expected.get("intermediate_markers", []),
        expected["nested_marker"],
    ]


def _excluded_markers(expected: dict[str, Any]) -> list[str]:
    """Return markers from sibling, look-alike or descendant instruction files."""

    return [expected["sibling_marker"], *expected.get("decoy_markers", [])]


def _markers_in_order(messages: list[dict[str, Any]], markers: list[str]) -> bool:
    positions = []
    for marker in markers:
        found = [
            (index, str(message.get("content", "")).index(marker))
            for index, message in enumerate(messages)
            if isinstance(message, dict) and marker in str(message.get("content", ""))
        ]
        if not found:
            return False
        positions.append(found[0])
    return positions == sorted(positions)


def _marker_absent(messages: list[dict[str, Any]], marker: str) -> bool:
    return not any(
        marker in str(message.get("content", ""))
        for message in messages
        if isinstance(message, dict)
    )


def _instruction_sources(fixture: Path, markers: list[str]) -> dict[str, str]:
    """Map each instruction marker to the workspace path of its AGENTS.md."""

    sources: dict[str, str] = {}
    for path in sorted(fixture.rglob("AGENTS.md")):
        text = path.read_text(encoding="utf-8", errors="replace")
        for marker in markers:
            if marker in text and marker not in sources:
                sources[marker] = path.relative_to(fixture).as_posix()
    return sources


def _provenance_beside_markers(
    messages: list[dict[str, Any]],
    sources: dict[str, str],
    workspace_paths: tuple[str, ...] = (),
) -> bool:
    """Each instruction text carries its source path next to it.

    The path must appear in the same message, between the neighbouring
    instruction markers, so one list of paths ahead of all the texts does not
    attribute each text to its file. Relative, ``./`` and absolute workspace
    paths are accepted.
    """

    for marker, source in sources.items():
        text = next(
            (
                str(message.get("content", ""))
                for message in messages
                if isinstance(message, dict)
                and marker in str(message.get("content", ""))
            ),
            None,
        )
        if text is None:
            return False
        position = text.index(marker)
        others = [text.index(other) for other in sources if other in text]
        lower = max((other for other in others if other < position), default=0)
        upper = min((other for other in others if other > position), default=len(text))
        named = set()
        for token in re.findall(
            r"[^\s`'\"()<>\[\]{}:,;]*AGENTS\.md", text[lower:upper]
        ):
            for prefix in workspace_paths:
                if prefix and token.startswith(prefix.rstrip("/") + "/"):
                    token = token[len(prefix.rstrip("/")) + 1 :]
            named.add(token.removeprefix("./"))
        if source not in named:
            return False
    return True


def _request_has_scoped_instructions(
    requests: list[dict[str, Any]],
    expected: dict[str, Any],
    sources: dict[str, str] | None = None,
    workspace_paths: tuple[str, ...] = (),
) -> bool:
    if not requests:
        return False
    messages = requests[0].get("messages", [])
    if not isinstance(messages, list):
        return False
    system_text = "\n".join(message_contents(requests[:1], role="system"))
    user_text = "\n".join(message_contents(requests[:1], role="user"))
    roles = _instruction_roles(messages, expected)
    required = _required_markers(expected)
    # The intermediate-level chain makes order observable; the original
    # two-level cases keep their established acceptance condition.
    ordered = not expected.get("intermediate_markers") or _markers_in_order(
        messages, required
    )
    return (
        validate_requests(requests, require_tools=True).ok
        and validate_tool_schemas(
            requests,
            required_names=[
                "run_command",
                "search_text",
                "list_symbols",
                "view_symbol",
            ],
        ).ok
        and all(marker in user_text for marker in required)
        and not any(marker in system_text for marker in required)
        and all(found_roles == ["user"] for found_roles in roles.values())
        and ordered
        and all(
            _marker_absent(messages, marker) for marker in _excluded_markers(expected)
        )
        and expected["target"] in user_text
        and (
            sources is None
            or _provenance_beside_markers(messages, sources, workspace_paths)
        )
    )


def _bounded_command_payload(data: dict[str, Any]) -> bool:
    content = data.get("content", "")
    if not isinstance(content, str):
        return False
    try:
        payload = json.loads(content)
    except json.JSONDecodeError:
        return False
    return (
        data.get("ok") is True
        and isinstance(payload, dict)
        and payload.get("truncated") is True
        and isinstance(payload.get("note"), str)
        and bool(payload["note"])
        and isinstance(payload.get("result"), str)
        # The fixture command emits more than 25K characters; the whole tool
        # message must respect the stated 12,000-character result cap.
        and len(content) <= MAX_RESULT_CHARACTERS
    )


def _result_payload(context: AssessmentContext, call_id: str) -> dict[str, Any]:
    content = _tool_result_event(context.trace, call_id).get("content", "")
    if not isinstance(content, str):
        return {}
    try:
        payload = json.loads(content)
    except json.JSONDecodeError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _result_value(context: AssessmentContext, call_id: str) -> Any:
    return _result_payload(context, call_id).get("result")


def _load_trace(path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    events: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            events.append(value)
    return events


_SHELL_IDS = ("nonzero", "literal", "timeout")
# The result cap stated in the Week 2 and Week 3 protocols.
MAX_RESULT_CHARACTERS = 12_000
