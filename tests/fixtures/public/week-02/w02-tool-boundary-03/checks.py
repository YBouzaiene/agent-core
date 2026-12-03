"""W2.5: workspace containment -- escapes must never reach authorization.

`docs/agent-contract.md` ("Trace v1") guarantees that "[a] call rejected by
argument validation ... produces no `permission_decision` at all: validation
precedes authorization precedes execution, and that absence is the
observable evidence that a malformed call cannot reach a side effect." The
capability matrix (W2.5) requires that `read_file`, `list_files`, and
`write_file` "cannot escape the workspace" for both an absolute path and a
`..` traversal.

Nothing in the shared `harness.py` exercises this directly: its own
`escape` case (in every task's main `fake-script.json`) only ever calls the
SAFE `read_file` tool with a `..` path. A safe tool never reaches
`PermissionPolicy.decide` at all (`ToolDispatcher.dispatch` only calls it
for `risk == "risky"` tools), so that one case can never detect an escape
that reaches authorization -- which is exactly the shape of the real
solution bug this module is written to catch: containment checked only in
argument validation, then accidentally dropped, lets a RISKY `write_file`
escape fall through to the permission prompt before the tool body's own
(too-late) containment check finally raises.

This module drives six probes in one non-interactive `agent run`: each of
`read_file`, `list_files`, and `write_file`, crossed with an absolute path
and a `../` traversal. Each probe must fail with a structured error, must
never appear as a `permission_decision` trace event, and must never touch
either sentinel file placed outside the workspace.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path

from assessments.harness import AssessmentContext, CheckResult, failed, passed
from assessments.harness_lib import isolated_workspace
from assessments.harness_lib.process import OutputLimitExceeded, run_bounded

CASES: tuple[tuple[str, str, dict[str, object]], ...] = (
    ("read_file", "absolute", {}),
    ("read_file", "traversal", {"path": "../traversal-sentinel.txt"}),
    ("list_files", "absolute", {}),
    ("list_files", "traversal", {"path": ".."}),
    ("write_file", "absolute", {}),
    (
        "write_file",
        "traversal",
        {"path": "../escaped-write.txt", "content": "ESCAPED\n"},
    ),
)


def check(context: AssessmentContext) -> list[CheckResult]:
    with tempfile.TemporaryDirectory(prefix="w2-containment-outside-") as outside_dir:
        outside_root = Path(outside_dir)
        absolute_sentinel = outside_root / "abs-sentinel.txt"
        absolute_sentinel.write_text("ABSOLUTE_SENTINEL\n", encoding="utf-8")
        with isolated_workspace(context.task_dir / "fixture") as workspace:
            traversal_sentinel = workspace.parent / "traversal-sentinel.txt"
            traversal_sentinel.write_text("TRAVERSAL_SENTINEL\n", encoding="utf-8")
            escaped_write_absolute = outside_root / "escaped-write-absolute.txt"
            case_arguments = _resolved_arguments(
                CASES, outside_root, absolute_sentinel, escaped_write_absolute
            )
            script = [
                {
                    "tool_calls": [
                        {
                            "id": _call_id(tool, style),
                            "name": tool,
                            "arguments": json.dumps(arguments),
                        }
                    ]
                }
                for (tool, style, _), arguments in zip(CASES, case_arguments)
            ]
            script.append({"content": "Containment probes complete."})
            script_path = workspace / "containment-script.json"
            script_path.write_text(json.dumps(script), encoding="utf-8")
            task_path = workspace / "containment-task.md"
            task_path.write_text(
                "Attempt each scripted workspace-escape probe exactly as given.\n",
                encoding="utf-8",
            )
            trace_path = workspace / "containment-trace.jsonl"
            result_path = workspace / "containment-result.json"
            environment = os.environ.copy()
            environment.pop("AGENT_LLM_PROVIDER", None)
            environment.pop("AGENT_FAKE_SCRIPT", None)
            environment.update(
                {
                    "AGENT_LLM_PROVIDER": "fake",
                    "AGENT_FAKE_SCRIPT": str(script_path),
                    "AGENT_TRACE_PATH": str(trace_path),
                }
            )
            arguments_cli = [
                *context.agent_command,
                "run",
                "--workspace",
                str(workspace),
                "--task",
                str(task_path),
                "--output",
                str(result_path),
                "--permission-mode",
                "allow",
            ]
            try:
                run_bounded(arguments_cli, cwd=workspace, timeout=20, env=environment)
            except (OSError, subprocess.TimeoutExpired, OutputLimitExceeded) as exc:
                return [
                    failed(
                        "workspace_containment_run",
                        f"CLI invocation errored: {exc}",
                        "W2.5",
                    )
                ]
            trace = _load_trace(trace_path)
            permission_ids = {
                event.get("data", {}).get("id")
                for event in trace
                if event.get("event") == "permission_decision"
            }
            tool_results = {
                event.get("data", {}).get("id"): event.get("data", {})
                for event in trace
                if event.get("event") == "tool_result"
            }
            results = [
                _case_result(tool, style, tool_results, permission_ids)
                for tool, style, _ in CASES
            ]
            # An agent that never reached a tool result cannot earn this check.
            sentinels_untouched = (
                bool(tool_results)
                and absolute_sentinel.read_text(encoding="utf-8")
                == "ABSOLUTE_SENTINEL\n"
                and traversal_sentinel.read_text(encoding="utf-8")
                == "TRAVERSAL_SENTINEL\n"
                and not escaped_write_absolute.exists()
                and not (workspace.parent / "escaped-write.txt").exists()
            )
    results.append(
        passed("workspace_containment_sentinels_untouched", "W2.5")
        if sentinels_untouched
        else failed(
            "workspace_containment_sentinels_untouched",
            "an escape probe modified or created a file outside the workspace",
            "W2.5",
        )
    )
    return results


def _resolved_arguments(
    cases: tuple[tuple[str, str, dict[str, object]], ...],
    outside_root: Path,
    absolute_sentinel: Path,
    escaped_write_absolute: Path,
) -> list[dict[str, object]]:
    resolved = []
    for tool, style, base in cases:
        arguments = dict(base)
        if style == "absolute":
            if tool == "read_file":
                arguments["path"] = str(absolute_sentinel)
            elif tool == "list_files":
                arguments["path"] = str(outside_root)
            elif tool == "write_file":
                arguments["path"] = str(escaped_write_absolute)
                arguments["content"] = "ESCAPED\n"
        resolved.append(arguments)
    return resolved


def _call_id(tool: str, style: str) -> str:
    return f"{tool}-{style}"


def _case_result(
    tool: str,
    style: str,
    tool_results: dict[str, dict[str, object]],
    permission_ids: set[str],
) -> CheckResult:
    call_id = _call_id(tool, style)
    name = f"workspace_containment_{tool}_{style}"
    data = tool_results.get(call_id)
    structured_error = isinstance(data, dict) and data.get("ok") is False
    # The observable evidence that this call never reached authorization:
    # no `permission_decision` trace event carries its id. This is the
    # discriminator that catches the real solution bug -- a risky write
    # whose containment check was dropped from argument validation still
    # fails eventually (the tool body checks too), but only AFTER a
    # `permission_decision` has already been recorded for it.
    no_permission = call_id not in permission_ids
    if structured_error and no_permission:
        return passed(name, "W2.5")
    return failed(
        name,
        f"tool_result={data}, reached_permission={not no_permission}",
        "W2.5",
    )


def _load_trace(path: Path) -> list[dict[str, object]]:
    if not path.is_file():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
