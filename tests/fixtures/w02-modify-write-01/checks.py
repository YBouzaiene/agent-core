"""Chat scenario: the user modifies a write; only the replacement may run."""

from __future__ import annotations

import json

from assessments.harness import AssessmentContext, CheckResult, failed, passed
from assessments.harness_lib import PtyStep, isolated_workspace, run_pty


def check(context: AssessmentContext) -> list[CheckResult]:
    original = {"path": "first.txt", "content": "FIRST\n"}
    script = [
        {"tool_calls": [{"id": "m1", "name": "write_file", "arguments": json.dumps(original)}]},
        {"content": "Modified write completed."},
    ]
    replacement = json.dumps({"path": "second.txt", "content": "SECOND\n"})
    with isolated_workspace(context.task_dir / "fixture") as workspace:
        script_path = workspace.parent / "modify-script.json"
        trace_path = workspace.parent / "modify-trace.jsonl"
        script_path.write_text(json.dumps(script), encoding="utf-8")
        result = run_pty(
            [*context.agent_command, "chat", str(workspace)],
            [
                PtyStep(None, "Please write.\n"),
                PtyStep('"first.txt"', "m\n"),
                PtyStep(None, replacement + "\n"),
                PtyStep("Modified write completed.", "/exit\n"),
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
        second = workspace / "second.txt"
        first = workspace / "first.txt"
        wrote_replacement = second.is_file() and second.read_text(encoding="utf-8") == "SECOND\n"
        original_skipped = not first.exists()
        events = []
        if trace_path.is_file():
            events = [json.loads(x) for x in trace_path.read_text(encoding="utf-8").splitlines()]
    decisions = [
        e["data"].get("decision") for e in events if e.get("event") == "permission_decision"
    ]
    healthy = result.exit_code == 0 and result.matched_all_steps and not result.timed_out
    if healthy and wrote_replacement and original_skipped and decisions == ["modify"]:
        return [passed("modify_runs_only_replacement", "W2.3")]
    return [
        failed(
            "modify_runs_only_replacement",
            f"healthy={healthy}, replacement={wrote_replacement}, "
            f"original_skipped={original_skipped}, decisions={decisions}",
            "W2.3",
        )
    ]
