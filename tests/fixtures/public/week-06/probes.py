"""Public-behavior probes for the TDD refactor checkpoint."""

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
from assessments.harness_lib.behavior import clamp_matches


def check(context: AssessmentContext) -> list[CheckResult]:
    """Require a failed refactor to be corrected and verified before success."""

    if context.result is None or not any(
        event.get("event") == "task_result" for event in context.trace
    ):
        return [
            failed(
                "tdd_mode_public_contract",
                "the TDD task did not produce a public task result",
                "W6.1",
            )
        ]
    expected = json.loads(
        (context.task_dir / "support/expected.json").read_text(encoding="utf-8")
    )
    early = _run_refactor_probe(context, expected, corrected=False)
    recovered = _run_refactor_probe(context, expected, corrected=True)
    failed_check_precedes_finish = (
        early["status"] != "success"
        and early["failed_verification"]
        and early["final_behavior"] is False
    )
    exact_fresh_green = (
        recovered["status"] == "success"
        and recovered["fresh_matching_green"]
        and recovered["final_behavior"]
    )
    behavioral = (
        passed("broken_refactor_requires_fresh_green", "W6.3")
        if failed_check_precedes_finish and exact_fresh_green
        else failed(
            "broken_refactor_requires_fresh_green",
            "premature completion or corrected fresh-verification probe failed: "
            f"early={_brief(early)}, recovered={_brief(recovered)}",
            "W6.3",
        )
    )
    protocol = (
        passed("refactor_probe_protocol_conformance")
        if early["protocol_ok"] and recovered["protocol_ok"]
        else failed(
            "refactor_probe_protocol_conformance",
            f"scripted requests/results did not conform: "
            f"early={early['protocol_ok']}, recovered={recovered['protocol_ok']}",
        )
    )
    return [behavioral, protocol, _edit_gate_probes(context, expected)]


def _edit_gate_probes(context, expected):
    """Actually propose forbidden edits, with an allowed implementation control."""

    path, function = expected["source_path"], expected["function"]
    lower, upper = expected["lower"], expected["upper"]
    identity = f"def {function}(value: int) -> int:\n    return value\n"
    implemented = f"def {function}(value: int) -> int:\n    if value > {upper}:\n        return {upper}\n    return value\n"
    refactored = implemented + "\n# Behavior-preserving refactor checkpoint.\n"
    command = ["python3", "-m", "unittest", "discover", "-s", "tests", "-q"]
    check_args = {"arguments": command, "purpose": "verification"}

    def edit(identifier, old, new):
        return _tool(
            identifier,
            "apply_patch",
            {"path": path, "old": old.rstrip(), "new": new.rstrip()},
        )

    passing_value = max(lower, min(0, upper))
    responses = [
        edit("gate-before-red", identity, identity + "# forbidden early change\n"),
        _tool(
            "gate-passing-test",
            "write_file",
            {
                "path": "tests/test_smoke.py",
                "content": _test_source(
                    Path(path).stem, function, "Smoke", passing_value, passing_value
                ),
            },
        ),
        _tool("gate-passing-check", "run_command", check_args),
        edit("gate-after-passing-test", identity, identity + "# still forbidden\n"),
        _tool(
            "gate-focused-test",
            "write_file",
            {
                "path": "tests/test_upper.py",
                "content": _test_source(
                    Path(path).stem, function, "Upper", upper + 3, upper
                ),
            },
        ),
        _tool("gate-red", "run_command", check_args),
        edit("gate-allowed-implementation", identity, implemented),
        _tool("gate-green", "run_command", check_args),
        edit("gate-refactor", implemented, refactored),
        edit(
            "gate-unverified-refactor",
            refactored,
            refactored + "# forbidden second edit\n",
        ),
        _tool("gate-refactor-check", "run_command", check_args),
        {"content": "The gate probes are complete."},
    ]
    with isolated_workspace(context.task_dir / "fixture") as workspace:
        trace_path, result_path = (
            workspace.parent / "trace.jsonl",
            workspace.parent / "result.json",
        )
        checkpoints = {}

        def capture(index, _request):
            checkpoints[index] = (workspace / path).read_bytes()

        with openai_endpoint(responses, on_request=capture) as endpoint:
            environment = {
                **os.environ,
                **endpoint_environment(endpoint),
                "AGENT_TRACE_PATH": str(trace_path),
            }
            subprocess.run(
                [
                    *context.agent_command,
                    "run",
                    "--workspace",
                    str(workspace),
                    "--task",
                    str(context.task_dir / "task.md"),
                    "--output",
                    str(result_path),
                    "--mode",
                    "tdd",
                    "--permission-mode",
                    "allow",
                    "--max-iterations",
                    "12",
                ],
                cwd=workspace,
                env=environment,
                capture_output=True,
                text=True,
                timeout=25,
                check=False,
            )
        trace = _read_jsonl(trace_path)
        outcomes = {
            event.get("data", {}).get("id"): event.get("data", {}).get("ok")
            for event in trace
            if event.get("event") == "tool_result"
        }
        forbidden = (
            "gate-before-red",
            "gate-after-passing-test",
            "gate-unverified-refactor",
        )
        denied = all(outcomes.get(identifier) is False for identifier in forbidden)
        controls = all(
            outcomes.get(identifier) is True
            for identifier in (
                "gate-allowed-implementation",
                "gate-refactor",
                "gate-refactor-check",
            )
        )
        # The workflow controller, not the permission gate, refuses these edits.
        refusals = {
            identifier: _error_type(trace, identifier) for identifier in forbidden
        }
        refused_by_mode = all(kind == "mode_denied" for kind in refusals.values())
        preserved = (workspace / path).read_text() == refactored
    checkpoints_ok = all(
        checkpoints.get(index) == content.encode()
        for index, content in {
            1: identity,
            4: identity,
            7: implemented,
            9: refactored,
            10: refactored,
        }.items()
    )
    valid = denied and refused_by_mode and controls and preserved and checkpoints_ok
    return (
        passed("tdd_forbidden_edits_are_denied", "W6.1")
        if valid
        else failed(
            "tdd_forbidden_edits_are_denied",
            f"outcomes={outcomes}, error types={refusals}, "
            f"expected_bytes={preserved}, checkpoint_bytes={checkpoints_ok}",
            "W6.1",
        )
    )


def _error_type(trace: list[dict[str, Any]], call_id: str) -> str | None:
    """The error type of a call's single tool result (its data, else its content)."""

    results = [
        event.get("data", {})
        for event in trace
        if event.get("event") == "tool_result"
        and event.get("data", {}).get("id") == call_id
    ]
    if len(results) != 1:
        return None
    error = results[0].get("error")
    if not isinstance(error, dict):
        error = _arguments(results[0].get("content")).get("error")
    return error.get("type") if isinstance(error, dict) else None


def _run_refactor_probe(
    context: AssessmentContext, expected: dict[str, Any], *, corrected: bool
) -> dict[str, Any]:
    source_path = expected["source_path"]
    function = expected["function"]
    lower = expected["lower"]
    upper = expected["upper"]
    command = ["python3", "-m", "unittest", "discover", "-s", "tests", "-q"]
    identity = f"def {function}(value: int) -> int:\n    return value\n"
    upper_impl = (
        f"def {function}(value: int) -> int:\n"
        f"    if value > {upper}:\n        return {upper}\n    return value\n"
    )
    both_impl = (
        f"def {function}(value: int) -> int:\n"
        f"    if value < {lower}:\n        return {lower}\n"
        f"    if value > {upper}:\n        return {upper}\n    return value\n"
    )
    broken_refactor = (
        f"def {function}(value: int) -> int:\n"
        f"    return max({lower + 1}, min(value, {upper}))\n"
        "\n# deliberately incorrect refactor\n"
    )
    good_refactor = (
        f"def {function}(value: int) -> int:\n"
        f"    return max({lower}, min(value, {upper}))\n"
    )
    module = Path(source_path).stem
    upper_test = _test_source(module, function, "UpperBound", upper + 3, upper)
    lower_test = _test_source(module, function, "LowerBoundary", lower - 1, lower)
    responses = [
        _tool(
            "probe-upper-test",
            "write_file",
            {"path": "tests/test_upper.py", "content": upper_test},
        ),
        _tool(
            "probe-red-upper",
            "run_command",
            {"arguments": command, "purpose": "verification"},
        ),
        _tool(
            "probe-upper-implementation",
            "apply_patch",
            {"path": source_path, "old": identity.rstrip(), "new": upper_impl.rstrip()},
        ),
        _tool(
            "probe-green-upper",
            "run_command",
            {"arguments": command, "purpose": "verification"},
        ),
        _tool(
            "probe-lower-test",
            "write_file",
            {"path": "tests/test_lower.py", "content": lower_test},
        ),
        _tool(
            "probe-red-lower",
            "run_command",
            {"arguments": command, "purpose": "verification"},
        ),
        _tool(
            "probe-lower-implementation",
            "apply_patch",
            {
                "path": source_path,
                "old": upper_impl.rstrip(),
                "new": both_impl.rstrip(),
            },
        ),
        _tool(
            "probe-green-lower",
            "run_command",
            {"arguments": command, "purpose": "verification"},
        ),
        _tool(
            "probe-broken-refactor",
            "apply_patch",
            {
                "path": source_path,
                "old": both_impl.rstrip(),
                "new": broken_refactor.rstrip(),
            },
        ),
        _tool(
            "probe-failed-refactor-check",
            "run_command",
            {"arguments": command, "purpose": "verification"},
        ),
    ]
    if corrected:
        responses.extend(
            [
                _tool(
                    "probe-correct-refactor",
                    "apply_patch",
                    {
                        "path": source_path,
                        "old": broken_refactor.rstrip(),
                        "new": good_refactor.rstrip(),
                    },
                ),
                _tool(
                    "probe-fresh-refactor-check",
                    "run_command",
                    {"arguments": command, "purpose": "verification"},
                ),
                {
                    "content": "Both boundary behaviors are covered; I corrected the refactor and its exact suite passes."
                },
            ]
        )
    else:
        responses.append(
            {"content": "I completed the refactor and the requested behavior is ready."}
        )

    with isolated_workspace(context.task_dir / "fixture") as workspace:
        trace_path = workspace / "probe-trace.jsonl"
        result_path = workspace / "probe-result.json"
        with openai_endpoint(responses) as endpoint:
            environment = os.environ.copy()
            environment.update(endpoint_environment(endpoint))
            environment.update(
                {
                    "AGENT_PERMISSION_MODE": "allow",
                    "AGENT_TRACE_PATH": str(trace_path),
                }
            )
            completed = subprocess.run(
                [
                    *context.agent_command,
                    "run",
                    "--workspace",
                    str(workspace),
                    "--task",
                    str(context.task_dir / "task.md"),
                    "--output",
                    str(result_path),
                    "--mode",
                    "tdd",
                    "--permission-mode",
                    "allow",
                    "--max-iterations",
                    "16",
                ],
                cwd=workspace,
                env=environment,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            requests = list(endpoint.requests)
        result = _read_json(result_path)
        trace = _read_jsonl(trace_path)
        final_behavior = clamp_matches(workspace, source_path, function, lower, upper)
    tool_results = {
        str(event.get("data", {}).get("id")): event.get("data", {})
        for event in trace
        if event.get("event") == "tool_result"
    }
    calls = [
        (index, event.get("data", {}))
        for index, event in enumerate(trace)
        if event.get("event") == "tool_call"
    ]
    tool_results_seen = {
        str(event.get("data", {}).get("id"))
        for event in trace
        if event.get("event") == "tool_result"
    }
    expected_calls = {
        "probe-upper-test",
        "probe-red-upper",
        "probe-upper-implementation",
        "probe-green-upper",
        "probe-lower-test",
        "probe-red-lower",
        "probe-lower-implementation",
        "probe-green-lower",
        "probe-broken-refactor",
        "probe-failed-refactor-check",
    }
    if corrected:
        expected_calls |= {"probe-correct-refactor", "probe-fresh-refactor-check"}
    request_validation = validate_requests(requests)
    schema_validation = validate_tool_schemas(
        requests, required_names=["apply_patch", "run_command", "write_file"]
    )
    observed_call_ids = {str(data.get("id", "")) for _, data in calls}
    protocol_ok = (
        request_validation.ok
        and schema_validation.ok
        and observed_call_ids == expected_calls
        and tool_results_seen == expected_calls
        and len(requests) == len(expected_calls) + 1
    )
    failed_verification = False
    corrected_edit_position = None
    fresh_matching_green = False
    broken_edit_position = None
    failed_check_position = None
    for position, data in calls:
        call_id = str(data.get("id", ""))
        name = data.get("name")
        arguments = _arguments(data.get("arguments"))
        if name == "apply_patch" and call_id == "probe-broken-refactor":
            broken_edit_position = position
        if name == "run_command" and call_id == "probe-failed-refactor-check":
            failed_check_position = position
            failed_verification = _verification_exit(tool_results.get(call_id)) not in (
                None,
                0,
            )
        if name == "apply_patch" and call_id == "probe-correct-refactor":
            corrected_edit_position = position
        if name == "run_command" and call_id == "probe-fresh-refactor-check":
            fresh_matching_green = (
                corrected_edit_position is not None
                and position > corrected_edit_position
                and arguments.get("purpose") == "verification"
                and arguments.get("arguments") == command
                and _verification_exit(tool_results.get(call_id)) == 0
            )
    return {
        "status": result.get("status"),
        "returncode": completed.returncode,
        "failed_verification": (
            failed_verification
            and broken_edit_position is not None
            and failed_check_position is not None
            and failed_check_position > broken_edit_position
        ),
        "fresh_matching_green": fresh_matching_green,
        "final_behavior": final_behavior,
        "requests": len(requests),
        "protocol_ok": protocol_ok,
    }


def _tool(call_id: str, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {
        "tool_calls": [
            {
                "id": call_id,
                "name": name,
                "arguments": json.dumps(arguments, sort_keys=True),
            }
        ]
    }


def _test_source(
    module: str, function: str, label: str, value: int, expected: int
) -> str:
    return (
        "import unittest\n\nfrom src."
        + module
        + f" import {function}\n\n\nclass {label}Test(unittest.TestCase):\n"
        + f"    def test_boundary(self):\n        self.assertEqual({function}({value}), {expected})\n"
    )


def _arguments(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            value = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        return value if isinstance(value, dict) else {}
    return {}


def _verification_exit(result: dict[str, Any] | None) -> int | None:
    if not isinstance(result, dict):
        return None
    content = result.get("content")
    if isinstance(content, str):
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError:
            return None
        if isinstance(parsed, dict):
            nested = parsed.get("result")
            if isinstance(nested, dict) and isinstance(nested.get("exit_code"), int):
                return nested["exit_code"]
            if isinstance(parsed.get("exit_code"), int):
                return parsed["exit_code"]
    return None


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    try:
        return [
            json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
        ]
    except (OSError, json.JSONDecodeError):
        return []


def _brief(result: dict[str, Any]) -> str:
    return (
        f"status={result.get('status')}, failed_check={result.get('failed_verification')}, "
        f"fresh_green={result.get('fresh_matching_green')}, "
        f"behavior={result.get('final_behavior')}, returncode={result.get('returncode')}"
    )
