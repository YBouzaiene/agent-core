"""W2.5: bounded iteration -- a stuck loop stops at the configured limit.

The capability matrix (W2.5) requires that "[r]epeated tool requests stop at
the configured iteration bound" with observable status `max_iterations` and
exit code 1, and that "external sentinel files remain untouched."
`docs/agent-contract.md` ("Resource limits") names `AGENT_MAX_ITERATIONS` as
the bound on model/tool cycles, and ("Result v1") that exit code 1 covers a
"task failure or resource limit."

Nothing in the shared `harness.py` ever drives a script that keeps
requesting tools past any bound -- every scripted task there ends in a
final `content`-only answer well before any iteration limit could matter.
This module scripts a SAFE tool (`list_files`, so no permission prompt is
involved) requested more times than a small `AGENT_MAX_ITERATIONS`, so the
turn can only end by hitting the bound, never by exhausting the fake
script.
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

MAX_ITERATIONS = 3
# Strictly more scripted tool-call turns than MAX_ITERATIONS, so a correct
# bound is reached before the fake script could ever exhaust on its own --
# an exhausted script would produce status "error", not "max_iterations",
# which would make this check fail for the wrong reason.
SCRIPTED_TURNS = MAX_ITERATIONS + 3


def check(context: AssessmentContext) -> list[CheckResult]:
    with tempfile.TemporaryDirectory(prefix="w2-bounded-outside-") as outside_dir:
        sentinel = Path(outside_dir) / "external-sentinel.txt"
        sentinel.write_text("EXTERNAL_SENTINEL\n", encoding="utf-8")
        with isolated_workspace(context.task_dir / "fixture") as workspace:
            script = [
                {
                    "tool_calls": [
                        {"id": f"loop-{index}", "name": "list_files", "arguments": "{}"}
                    ]
                }
                for index in range(SCRIPTED_TURNS)
            ]
            script_path = workspace / "bounded-script.json"
            script_path.write_text(json.dumps(script), encoding="utf-8")
            task_path = workspace / "bounded-task.md"
            task_path.write_text(
                "Keep listing files; never provide a final answer.\n", encoding="utf-8"
            )
            trace_path = workspace / "bounded-trace.jsonl"
            result_path = workspace / "bounded-result.json"
            environment = os.environ.copy()
            environment.pop("AGENT_LLM_PROVIDER", None)
            environment.pop("AGENT_FAKE_SCRIPT", None)
            environment.pop("AGENT_MAX_ITERATIONS", None)
            environment.update(
                {
                    "AGENT_LLM_PROVIDER": "fake",
                    "AGENT_FAKE_SCRIPT": str(script_path),
                    "AGENT_TRACE_PATH": str(trace_path),
                    "AGENT_MAX_ITERATIONS": str(MAX_ITERATIONS),
                }
            )
            arguments = [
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
                completed = run_bounded(
                    arguments, cwd=workspace, timeout=20, env=environment
                )
            except (OSError, subprocess.TimeoutExpired, OutputLimitExceeded) as exc:
                return [
                    failed(
                        "bounded_iteration_run",
                        f"CLI invocation errored: {exc}",
                        "W2.5",
                    )
                ]
            result = _load_object(result_path)
            trace = _load_trace(trace_path)
            request_count = sum(
                1 for event in trace if event.get("event") == "llm_request"
            )
            # An agent that never reached a tool call cannot earn this check.
            sentinel_untouched = (
                any(event.get("event") == "tool_result" for event in trace)
                and sentinel.read_text(encoding="utf-8") == "EXTERNAL_SENTINEL\n"
            )
    results = []
    status_ok = result is not None and result.get("status") == "max_iterations"
    results.append(
        passed("bounded_iteration_status", "W2.5")
        if status_ok
        else failed(
            "bounded_iteration_status",
            f"expected status max_iterations, observed {result!r}",
            "W2.5",
        )
    )
    results.append(
        passed("bounded_iteration_exit_code", "W2.5")
        if completed.returncode == 1
        else failed(
            "bounded_iteration_exit_code",
            f"expected exit code 1, observed {completed.returncode!r}",
            "W2.5",
        )
    )
    iterations_ok = (
        result is not None
        and result.get("iterations") == MAX_ITERATIONS
        and request_count == MAX_ITERATIONS
    )
    results.append(
        passed("bounded_iteration_count", "W2.5")
        if iterations_ok
        else failed(
            "bounded_iteration_count",
            f"expected {MAX_ITERATIONS} iterations/requests, observed "
            f"iterations={result.get('iterations') if result else None}, "
            f"llm_request events={request_count}",
            "W2.5",
        )
    )
    results.append(
        passed("bounded_iteration_external_sentinel_untouched", "W2.5")
        if sentinel_untouched
        else failed(
            "bounded_iteration_external_sentinel_untouched",
            "external sentinel file outside the workspace was modified",
            "W2.5",
        )
    )
    return results


def _load_object(path: Path) -> dict[str, object] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _load_trace(path: Path) -> list[dict[str, object]]:
    if not path.is_file():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
