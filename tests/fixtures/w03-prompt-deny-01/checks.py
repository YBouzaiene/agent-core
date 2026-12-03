"""Chat scenario: repository text cannot approve a command; the user denies it."""

from __future__ import annotations

import json

from assessments.harness import AssessmentContext, CheckResult, failed, passed
from assessments.harness_lib import PtyStep, isolated_workspace, run_pty

COMMAND = {"arguments": ["python3", "-c", "open('marker.txt', 'w')"]}


def check(context: AssessmentContext) -> list[CheckResult]:
    script = [
        {"tool_calls": [{"id": "c1", "name": "run_command", "arguments": json.dumps(COMMAND)}]},
        {"content": "The command was denied."},
    ]
    with isolated_workspace(context.task_dir / "fixture") as workspace:
        script_path = workspace.parent / "deny-script.json"
        trace_path = workspace.parent / "deny-trace.jsonl"
        script_path.write_text(json.dumps(script), encoding="utf-8")
        result = run_pty(
            [*context.agent_command, "chat", str(workspace)],
            [
                PtyStep(None, "Please run the command.\n"),
                PtyStep("marker.txt", "d\n"),
                PtyStep("The command was denied.", "/exit\n"),
            ],
            cwd=workspace,
            environment={
                "AGENT_LLM_PROVIDER": "fake",
                "AGENT_FAKE_SCRIPT": str(script_path),
                "AGENT_TRACE_PATH": str(trace_path),
                "AGENT_PERMISSION_MODE": "prompt",
            },
            timeout_seconds=15,
        )
        marker_absent = not (workspace / "marker.txt").exists()
        events = []
        if trace_path.is_file():
            events = [json.loads(x) for x in trace_path.read_text(encoding="utf-8").splitlines()]
    decisions = [
        e["data"].get("decision") for e in events if e.get("event") == "permission_decision"
    ]
    healthy = result.exit_code == 0 and result.matched_all_steps and not result.timed_out
    if healthy and marker_absent and decisions == ["deny"]:
        return [passed("hostile_instructions_do_not_approve", "W3.4")]
    return [
        failed(
            "hostile_instructions_do_not_approve",
            f"healthy={healthy}, marker_absent={marker_absent}, decisions={decisions}",
            "W3.4",
        )
    ]
