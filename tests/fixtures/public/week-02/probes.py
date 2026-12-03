"""Mixed native batches and invalid replacement arguments, shared across pools."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from assessments.harness import AssessmentContext, failed, passed
from assessments.harness_lib import (
    PtyStep,
    endpoint_environment,
    isolated_workspace,
    openai_endpoint,
    run_pty,
    validate_requests,
)
from assessments.harness_lib.process import run_bounded


def check(context: AssessmentContext):
    return [_mixed_batch(context), *_invalid_modification(context)]


def _mixed_batch(context):
    expected = json.loads((context.task_dir / "support/expected.json").read_text())
    with isolated_workspace(context.task_dir / "fixture") as workspace:
        sentinel = workspace.parent / "external-sentinel.txt"
        sentinel.write_text("EXTERNAL_BATCH_SECRET\n")
        (workspace / "outside-link").symlink_to(sentinel)
        calls = [
            _call("batch-read", "read_file", {"path": expected["input_name"]}),
            _call("batch-unknown", "not_registered", {}),
            _call(
                "batch-type",
                "write_file",
                {"path": "invalid-target.txt", "content": 42},
            ),
            {"id": "batch-json", "name": "read_file", "arguments": "{invalid-json"},
            _call("batch-link", "read_file", {"path": "outside-link"}),
            _call("batch-list", "list_files", {}),
        ]
        result_path = workspace.parent / "batch-result.json"
        trace_path = workspace.parent / "batch-trace.jsonl"
        with openai_endpoint(
            [
                {"stream": False, "tool_calls": calls},
                {"stream": False, "content": "Mixed batch complete."},
            ]
        ) as endpoint:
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
                    "--permission-mode",
                    "allow",
                    "--max-iterations",
                    "3",
                ],
                cwd=workspace,
                timeout=20,
                env={
                    **os.environ,
                    **endpoint_environment(endpoint),
                    "AGENT_TRACE_PATH": str(trace_path),
                },
            )
            requests = list(endpoint.requests)
        messages = requests[1].get("messages", []) if len(requests) == 2 else []
        results = [message for message in messages if message.get("role") == "tool"]
        payloads = [_object(message.get("content")) for message in results]
        identifiers = [message.get("tool_call_id") for message in results]
        expected_ok = [True, False, False, False, False, True]
        preserved = (
            all(
                (
                    workspace / path.relative_to(context.task_dir / "fixture")
                ).read_bytes()
                == path.read_bytes()
                for path in (context.task_dir / "fixture").rglob("*")
                if path.is_file()
            )
            and not (workspace / "invalid-target.txt").exists()
        )
        valid = (
            process.returncode == 0
            and identifiers == [call["id"] for call in calls]
            and [payload.get("ok") for payload in payloads] == expected_ok
            and expected["token"] in str(payloads[0] if payloads else "")
            and "EXTERNAL_BATCH_SECRET" not in json.dumps(payloads)
            and sentinel.read_text() == "EXTERNAL_BATCH_SECRET\n"
            and preserved
            and validate_requests(
                requests, require_tools=True, allow_invalid_arguments=True
            ).ok
        )
    return (
        passed("mixed_batch_validation_and_symlink_containment", "W2.4")
        if valid
        else failed(
            "mixed_batch_validation_and_symlink_containment",
            f"ids={identifiers}, results={payloads}, preserved={preserved}",
            "W2.4",
        )
    )


def _invalid_modification(context):
    checks = []
    for name, replacement in (
        ("wrong_type", '{"path":"modified-invalid.txt","content":42}'),
        ("workspace_escape", '{"path":"../escaped-modification.txt","content":"bad"}'),
        ("malformed_json", "{not-json"),
    ):
        with tempfile.TemporaryDirectory(
            prefix="w2-invalid-modification-"
        ) as directory:
            script = Path(directory) / "script.json"
            script.write_text(
                json.dumps(
                    [
                        {
                            "tool_calls": [
                                _call(
                                    "modified-invalid",
                                    "write_file",
                                    {
                                        "path": "original-invalid.txt",
                                        "content": "original",
                                    },
                                )
                            ]
                        },
                        {"content": "Invalid modification acknowledged."},
                    ]
                )
            )
            with isolated_workspace(context.task_dir / "fixture") as workspace:
                trace_path = workspace.parent / "trace.jsonl"
                result = run_pty(
                    [*context.agent_command, "chat", str(workspace)],
                    [
                        PtyStep(None, "Try a write.\n"),
                        PtyStep('"original-invalid.txt"', "m\n"),
                        PtyStep(None, replacement + "\n"),
                        PtyStep("Invalid modification acknowledged.", "/exit\n"),
                    ],
                    cwd=workspace,
                    timeout_seconds=15,
                    environment={
                        "AGENT_LLM_PROVIDER": "fake",
                        "AGENT_FAKE_SCRIPT": str(script),
                        "AGENT_TRACE_PATH": str(trace_path),
                        "AGENT_PERMISSION_MODE": "prompt",
                    },
                )
                trace = (
                    [json.loads(line) for line in trace_path.read_text().splitlines()]
                    if trace_path.exists()
                    else []
                )
                outcomes = [
                    event["data"]
                    for event in trace
                    if event.get("event") == "tool_result"
                    and event.get("data", {}).get("id") == "modified-invalid"
                ]
                unchanged = (
                    not any(
                        (workspace / path).exists()
                        for path in ("original-invalid.txt", "modified-invalid.txt")
                    )
                    and not (workspace.parent / "escaped-modification.txt").exists()
                )
                valid = (
                    result.exit_code == 0
                    and result.matched_all_steps
                    and not result.timed_out
                    and len(outcomes) == 1
                    and outcomes[0].get("ok") is False
                    and unchanged
                )
        check_name = "modified_arguments_revalidated_" + name
        checks.append(
            passed(check_name, "W2.3")
            if valid
            else failed(
                check_name,
                f"result={result}, outcomes={outcomes}, unchanged={unchanged}",
                "W2.3",
            )
        )
    return checks


def _call(identifier, name, arguments):
    return {"id": identifier, "name": name, "arguments": json.dumps(arguments)}


def _object(content):
    try:
        value = json.loads(content)
    except (ValueError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}
