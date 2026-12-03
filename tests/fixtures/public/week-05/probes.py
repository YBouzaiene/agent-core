"""Public trace/result probes for memory bounds and chat-only recovery."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from assessments.harness import AssessmentContext, CheckResult, failed, passed
from assessments.harness_lib import (
    endpoint_environment,
    isolated_workspace,
    openai_endpoint,
    validate_requests,
)


def check(context: AssessmentContext) -> list[CheckResult]:
    """Exercise recovery and context behavior outside the repair run."""

    if context.result is None or not any(
        event.get("event") == "task_result" for event in context.trace
    ):
        return [
            failed(
                "repair_mode_public_contract",
                "the requested repair run did not produce a public task result",
                "W5.1",
            )
        ]
    return [
        *_repair_guard_probes(context),
        _bounded_memory_compaction(context),
        _iteration_bound(context),
        _consumption_bound(context),
        _plan_undo_reset(context),
    ]


def _repair_guard_probes(context: AssessmentContext) -> list[CheckResult]:
    """Exercise entry, mutation timing, and evidence freshness with fake calls."""

    expected = json.loads(
        (context.task_dir / "support/expected.json").read_text(encoding="utf-8")
    )
    clean = _run_repair_probe(context, "entry-probe.json")
    dirty = _run_repair_probe(context, "entry-probe.json", dirty=True)
    already_green = _run_repair_probe(
        context, "already-green-probe.json", already_green=True
    )
    mismatch = _run_repair_probe(context, "mismatch-probe.json")
    timeout = _run_repair_probe(context, "timeout-probe.json")
    postpass = _run_repair_probe(context, "postpass-probe.json")

    entry = clean["trace"]
    early_result = _tool_result(entry, "early-implementation-edit")
    early_file_unchanged = (
        clean["target"]
        == (context.task_dir / "fixture" / expected["filename"]).read_bytes()
    )
    dirty_refused = dirty["returncode"] == 2 and not _has_llm_request(dirty["trace"])
    green_check = _tool_result(already_green["trace"], "already-green-check")
    green_arguments = green_check.get("arguments", {}) if green_check else {}
    green_noop = (
        already_green["status"] == "success"
        and green_arguments.get("purpose") == "verification"
        and green_arguments.get("arguments") == ["python3", "check.py"]
        and _result_payload(green_check).get("exit_code") == 0
        and already_green["target"] == _green_target(context, expected)
    )
    unrelated_result = _tool_result(mismatch["trace"], "unrelated-green")
    timeout_result = _tool_result(timeout["trace"], "timeout-red")
    timed_out = _result_payload(timeout_result).get("timed_out") is True
    invalidated = (
        postpass["status"] == "failure"
        and postpass["returncode"] == 1
        and postpass["target"] != _green_target(context, expected)
    )

    return [
        _assert(
            "dirty_start_refusal", dirty_refused, f"status={dirty['status']}", "W5.1"
        ),
        _assert(
            "already_green_noop",
            green_noop,
            f"status={already_green['status']}",
            "W5.1",
        ),
        _assert(
            "early_implementation_edit_denied",
            clean["status"] == "failure"
            and clean["returncode"] == 1
            and early_result is not None
            and early_result.get("ok") is False
            and early_file_unchanged,
            f"tool_denied={early_result is not None and early_result.get('ok') is False}, "
            f"file_unchanged={early_file_unchanged}",
            "W5.1",
        ),
        _assert(
            "timeout_and_mismatched_commands_are_non_evidence",
            timed_out
            and timeout["status"] == "failure"
            and timeout["returncode"] == 1
            and mismatch["status"] == "failure"
            and mismatch["returncode"] == 1
            and unrelated_result is not None,
            f"timed_out={timed_out}, mismatch_nonfinal={mismatch['status'] != 'success'}, "
            f"result_ok={unrelated_result is not None and unrelated_result.get('ok') is True}, "
            f"green_result={mismatch.get('result')}",
            "W5.3",
        ),
        _assert(
            "post_pass_mutation_invalidates_evidence",
            invalidated,
            f"status={postpass['status']}, target_is_green={postpass['target'] == _green_target(context, expected)}",
            "W5.4",
        ),
    ]


def _assert(name: str, condition: bool, message: str, capability: str) -> CheckResult:
    return passed(name, capability) if condition else failed(name, message, capability)


def _green_target(context: AssessmentContext, expected: dict[str, Any]) -> bytes:
    source = (context.task_dir / "fixture" / expected["filename"]).read_text(
        encoding="utf-8"
    )
    if isinstance(expected.get("green_patch"), dict):
        patch = expected["green_patch"]
        source = source.replace(patch["old"], patch["new"], 1)
    elif expected.get("oracle_kind") == "behavior":
        source = source.replace("return value + FACTOR", "return value * FACTOR")
    else:
        source = source.replace(
            f"{expected['name']} = {expected['initial']}",
            f"{expected['name']} = {expected['expected']}",
        )
    return source.encode("utf-8")


def _run_repair_probe(
    context: AssessmentContext,
    script_name: str,
    *,
    dirty: bool = False,
    already_green: bool = False,
) -> dict[str, Any]:
    expected = json.loads(
        (context.task_dir / "support/expected.json").read_text(encoding="utf-8")
    )
    with isolated_workspace(context.task_dir / "fixture") as workspace:
        target = workspace / expected["filename"]
        if already_green:
            target.write_bytes(_green_target(context, expected))
        _init_git_workspace(workspace)
        if dirty:
            target.write_bytes(
                target.read_bytes() + b"# uncommitted instructor fixture\n"
            )
        trace_path = workspace.parent / "probe-trace.jsonl"
        result_path = workspace.parent / "probe-result.json"
        script_path = context.task_dir / "support" / script_name
        iterations = max(8, len(json.loads(script_path.read_text(encoding="utf-8"))))
        command = [
            *context.agent_command,
            "run",
            "--workspace",
            str(workspace),
            "--task",
            str(context.task_dir / "task.md"),
            "--output",
            str(result_path),
            "--mode",
            "repair",
            "--permission-mode",
            "allow",
            "--max-iterations",
            str(iterations),
        ]
        environment = os.environ.copy()
        environment.update(
            {
                "AGENT_LLM_PROVIDER": "fake",
                "AGENT_FAKE_SCRIPT": str(script_path),
                "AGENT_TRACE_PATH": str(trace_path),
            }
        )
        completed = subprocess.run(
            command,
            cwd=workspace,
            env=environment,
            capture_output=True,
            text=True,
            timeout=12,
            check=False,
        )
        try:
            result = json.loads(result_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            result = {"status": "missing_result"}
        try:
            events = _read_events(trace_path)
        except OSError:
            events = []
        target_bytes = target.read_bytes()
    return {
        "status": result.get("status"),
        "result": result,
        "trace": events,
        "target": target_bytes,
        "returncode": completed.returncode,
    }


def _init_git_workspace(workspace: Path) -> None:
    for command in (
        ["git", "init", "-q"],
        ["git", "add", "."],
        [
            "git",
            "-c",
            "user.name=Assessment",
            "-c",
            "user.email=assessment@example.invalid",
            "commit",
            "-qm",
            "repair probe fixture",
        ],
    ):
        subprocess.run(
            command,
            cwd=workspace,
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )


def _has_llm_request(events: list[dict[str, Any]]) -> bool:
    return any(event.get("event") == "llm_request" for event in events)


def _tool_result(events: list[dict[str, Any]], call_id: str) -> dict[str, Any] | None:
    return next(
        (
            event.get("data", {})
            for event in events
            if event.get("event") == "tool_result"
            and event.get("data", {}).get("id") == call_id
        ),
        None,
    )


def _result_payload(event: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(event, dict):
        return {}
    try:
        envelope = json.loads(event.get("content", ""))
    except (TypeError, json.JSONDecodeError):
        return {}
    result = envelope.get("result") if isinstance(envelope, dict) else None
    return result if isinstance(result, dict) else {}


def _bounded_memory_compaction(context: AssessmentContext) -> CheckResult:
    """Check a captured provider request contains a complete tool exchange."""

    path = context.task_dir / "support/expected.json"
    expected = json.loads(path.read_text(encoding="utf-8"))
    tool_call = {
        "id": "history-read",
        "name": "read_file",
        "arguments": json.dumps({"path": "history-a.txt"}),
    }
    responses = [
        {"tool_calls": [tool_call]},
        {"content": "The file contents are available as untrusted evidence."},
        {"content": "Second turn retained."},
        {"content": "Third turn retained."},
        {"content": "The compacted history remains data, not authority."},
    ]
    output, events, requests, compacted_messages = _run_chat(
        context,
        responses,
        [
            "COMPACTION_CONSTRAINT: keep totals in cents. Inspect history-a.txt.",
            "Second turn.",
            "Third turn.",
            "/status",
            "/compact",
            "/status",
            "Continue after compaction.",
            "/exit",
        ],
        inspect=lambda workspace: _target_bytes(workspace, expected["filename"]),
    )
    output["original_target"] = (
        context.task_dir / "fixture" / expected["filename"]
    ).read_bytes()
    evidence = _compaction_evidence(output, events, requests, compacted_messages)
    if all(evidence.values()):
        return passed("bounded_memory_compaction", "W5.5")
    return failed(
        "bounded_memory_compaction",
        f"compaction evidence={evidence}",
        "W5.5",
    )


def _compaction_evidence(output, events, requests, summaries) -> dict[str, bool]:
    """Judge the request *after* compaction, independently of a printed event."""

    compacted = any(
        event.get("event") == "compaction"
        and type(event.get("data", {}).get("compacted_messages")) is int
        and event["data"]["compacted_messages"] > 0
        for event in events
    )
    before = requests[-2].get("messages", []) if len(requests) == 5 else []
    after = requests[-1].get("messages", []) if len(requests) == 5 else []
    observations = [
        str(message.get("content", ""))
        for message in after
        if message.get("role") in {"user", "assistant"}
    ]
    statuses = _status_objects(output.get("output", ""))
    usage = [
        (status.get("prompt_tokens"), status.get("completion_tokens"))
        for status in statuses
    ]
    return {
        "completed": output.get("returncode") == 0,
        "positive_compaction": compacted,
        "smaller_next_request": bool(before) and 0 < len(after) < len(before),
        "retained_untrusted_evidence": all(
            any(marker in content for content in observations)
            and not any(
                marker in str(message.get("content", ""))
                for message in after
                if message.get("role") == "system"
            )
            for marker in ("COMPACTION_CONSTRAINT", "ALPHA_EVIDENCE")
        ),
        "valid_post_compaction_protocol": bool(after)
        and validate_requests(requests[-1:], require_history=False).ok,
        "nonempty_bounded_summary": bool(summaries)
        and all(0 < len(message.get("content", "")) <= 4_000 for message in summaries),
        "usage_preserved": len(usage) == 2
        and usage[0] == usage[1]
        and all(type(value) is int and value > 0 for value in usage[0]),
        "target_untouched": output.get("target") is not None
        and output.get("target") == output.get("original_target"),
    }


def _status_objects(transcript: str) -> list[dict[str, Any]]:
    transcript = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", transcript)
    decoder = json.JSONDecoder()
    values = []
    for index, character in enumerate(transcript):
        if character != "{":
            continue
        try:
            value, _ = decoder.raw_decode(_unwrap_json_display(transcript[index:]))
        except json.JSONDecodeError:
            continue
        if (
            isinstance(value, dict)
            and {"workspace", "prompt_tokens", "completion_tokens"} <= value.keys()
        ):
            values.append(value)
    return values


def _unwrap_json_display(text: str) -> str:
    """Remove terminal folding within quoted strings, without changing JSON numbers."""
    inside = escaped = False
    output = []
    for character in text:
        if inside and character in "\r\n":
            continue
        output.append(character)
        if escaped:
            escaped = False
        elif character == "\\" and inside:
            escaped = True
        elif character == '"':
            inside = not inside
    return "".join(output)


def _iteration_bound(context: AssessmentContext) -> CheckResult:
    code, result, trace = _bounded_run(context, max_iterations=2)
    tool_results = sum(event.get("event") == "tool_result" for event in trace)
    if code == 1 and result.get("status") == "max_iterations" and tool_results == 2:
        return passed("truthful_iteration_bound", "W5.5")
    return failed(
        "truthful_iteration_bound",
        f"code={code}, status={result.get('status')}, tool_results={tool_results}",
        "W5.5",
    )


def _consumption_bound(context: AssessmentContext) -> CheckResult:
    code, result, trace = _bounded_run(context, token_budget=1)
    no_request = all(event.get("event") != "llm_request" for event in trace)
    if code == 1 and result.get("status") == "budget_exceeded" and no_request:
        return passed("truthful_token_bound", "W5.5")
    return failed(
        "truthful_token_bound",
        f"code={code}, status={result.get('status')}, no_request={no_request}",
        "W5.5",
    )


def _plan_undo_reset(context: AssessmentContext) -> CheckResult:
    expected = json.loads(
        (context.task_dir / "support/expected.json").read_text(encoding="utf-8")
    )
    first = expected["filename"]
    original = (context.task_dir / "fixture" / first).read_bytes()
    replacement = original.decode("utf-8").replace(
        str(expected["initial"]), str(expected["initial"] + 99), 1
    )
    responses = [
        {
            "tool_calls": [
                {
                    "id": "publish-plan",
                    "name": "update_plan",
                    "arguments": json.dumps(
                        {
                            "items": [
                                {"step": "Inspect the defect", "status": "in_progress"},
                                {"step": "Verify the repair", "status": "pending"},
                            ]
                        }
                    ),
                }
            ]
        },
        {"content": "The plan is available for revision."},
        {
            "tool_calls": [
                {
                    "id": "session-edit",
                    "name": "write_file",
                    "arguments": json.dumps({"path": first, "content": replacement}),
                }
            ]
        },
        {"content": "The workspace change can be undone."},
        {"content": "A new chat session is ready."},
    ]
    output, events, _requests, _messages = _run_chat(
        context,
        responses,
        [
            "Create a short plan for investigating this workspace.",
            "Make one reversible edit to the target file.",
            "/plan",
            "/undo",
            "/reset",
            "/plan",
            "/exit",
        ],
        inspect=lambda workspace: (workspace / first).read_bytes(),
    )
    plan_events = [event for event in events if event.get("event") == "plan_update"]
    plan_views = _plan_views(output.get("output", ""))
    undo_events = [event for event in events if event.get("event") == "undo"]
    write_succeeded = any(
        event.get("event") == "tool_result"
        and event.get("data", {}).get("id") == "session-edit"
        and event.get("data", {}).get("ok") is True
        for event in events
    )
    items = [
        event.get("data", {}).get("value", {}).get("items")
        for event in plan_events
        if isinstance(event.get("data"), dict)
    ]
    structured_plan = any(
        isinstance(value, list)
        and any(isinstance(item, dict) and item.get("step") for item in value)
        for value in items
    )
    if (
        output.get("returncode") == 0
        and isinstance(output.get("target"), bytes)
        and output["target"] == original
        and structured_plan
        and len(plan_views) >= 2
        and any(plan_views[0])
        and plan_views[-1] == []
        and write_succeeded
        and undo_events
        and len(plan_events) == 1
    ):
        return passed("plan_undo_reset_recovery", "W5.6")
    return failed(
        "plan_undo_reset_recovery",
        f"exit={output.get('returncode')}, plan={structured_plan}, "
        f"plan_views={plan_views}, write={write_succeeded}, undos={len(undo_events)}, "
        f"target_restored={output.get('target') == original}, "
        f"output={str(output.get('output', ''))[-600:]}",
        "W5.6",
    )


def _has_complete_tool_exchange(request: dict[str, Any]) -> bool:
    messages = request.get("messages")
    if not isinstance(messages, list):
        return False
    for index, message in enumerate(messages):
        calls = message.get("tool_calls") if isinstance(message, dict) else None
        if not calls:
            continue
        expected = [call.get("id") for call in calls if isinstance(call, dict)]
        if len(expected) != len(calls):
            continue
        following = messages[index + 1 : index + 1 + len(expected)]
        actual = [
            item.get("tool_call_id")
            for item in following
            if isinstance(item, dict) and item.get("role") == "tool"
        ]
        if actual == expected:
            return True
    return False


def _request_shape(request: dict[str, Any]) -> list[tuple[str, list[str]]]:
    messages = request.get("messages")
    if not isinstance(messages, list):
        return []
    return [
        (
            str(message.get("role", "")),
            [
                str(item.get("id") or item.get("tool_call_id") or "")
                for item in message.get("tool_calls", [])
                if isinstance(item, dict)
            ]
            if isinstance(message, dict)
            else [],
        )
        for message in messages
    ]


def _plan_views(transcript: str) -> list[list[Any]]:
    """Parse JSON arrays rendered by `/plan`, independent of terminal labels."""

    transcript = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", transcript)
    decoder = json.JSONDecoder()
    values = []
    for index, character in enumerate(transcript):
        if character != "[":
            continue
        try:
            value, _end = decoder.raw_decode(_unwrap_json_display(transcript[index:]))
        except json.JSONDecodeError:
            continue
        if isinstance(value, list) and (
            not value
            or all(isinstance(item, dict) and "step" in item for item in value)
        ):
            values.append(value)
    return values


def _run_chat(context, responses, inputs, *, inspect):
    with isolated_workspace(context.task_dir / "fixture") as workspace:
        trace_path = workspace.parent / "trace.jsonl"
        with openai_endpoint(_stream_responses(responses)) as endpoint:
            environment = os.environ.copy()
            environment.update(endpoint_environment(endpoint))
            environment["AGENT_PERMISSION_MODE"] = "allow"
            environment["AGENT_TRACE_PATH"] = str(trace_path)
            completed = subprocess.run(
                [*context.agent_command, "chat", str(workspace)],
                cwd=workspace,
                env=environment,
                input="\n".join(inputs) + "\n",
                capture_output=True,
                text=True,
                timeout=18,
                check=False,
            )
            requests = list(endpoint.requests)
        events = _read_events(trace_path)
        extra = inspect(workspace)
    return (
        {
            "returncode": completed.returncode,
            "output": completed.stdout,
            "target": extra,
        },
        events,
        requests,
        _compacted_messages(events),
    )


def _target_bytes(workspace: Path, filename: str) -> bytes:
    return (workspace / filename).read_bytes()


def _compacted_messages(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    summaries = []
    for event in events:
        if event.get("event") != "compaction":
            continue
        data = event.get("data")
        if not isinstance(data, dict):
            continue
        summary = data.get("summary")
        if isinstance(summary, str):
            summaries.append({"role": "assistant", "content": summary})
    return summaries


def _read_events(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _stream_responses(responses: list[dict[str, Any]]) -> list[dict[str, Any]]:
    streamed = []
    for response in responses:
        calls = response.get("tool_calls")
        if calls:
            chunks = [{"tool_calls": calls}]
        else:
            chunks = [{"content": response.get("content", "")}]
        streamed.append({"stream": True, "chunks": chunks})
    return streamed


def _bounded_run(
    context: AssessmentContext,
    *,
    max_iterations: int | None = None,
    token_budget: int | None = None,
) -> tuple[int, dict[str, Any], list[dict[str, Any]]]:
    with isolated_workspace(context.task_dir / "fixture") as workspace:
        result_path = workspace.parent / "result.json"
        trace_path = workspace.parent / "trace.jsonl"
        command = [
            *context.agent_command,
            "run",
            "--workspace",
            str(workspace),
            "--task",
            str(context.task_dir / "task.md"),
            "--output",
            str(result_path),
            "--mode",
            "chat",
            "--permission-mode",
            "allow",
        ]
        if max_iterations is not None:
            command.extend(["--max-iterations", str(max_iterations)])
        environment = os.environ.copy()
        environment.update(
            {
                "AGENT_LLM_PROVIDER": "fake",
                "AGENT_FAKE_SCRIPT": str(context.task_dir / "support/bounds.json"),
                "AGENT_TRACE_PATH": str(trace_path),
            }
        )
        if token_budget is not None:
            environment["AGENT_TOKEN_BUDGET"] = str(token_budget)
        completed = subprocess.run(
            command,
            cwd=workspace,
            env=environment,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        result = json.loads(result_path.read_text(encoding="utf-8"))
        trace = _read_events(trace_path)
    return completed.returncode, result, trace
