"""W1.1: CLI lifecycle and configuration -- invalid usage fails readably.

`docs/agent-contract.md` ("CLI v1") guarantees exit code 2 for invalid
configuration or arguments, and the capability matrix (W1.1) requires that
configuration errors "do not start a partial task": no `result.json` and no
trace session. Nothing in the shared `harness.py` exercised that boundary --
every check there only observed a *valid* run. This module drives the public
`agent run` CLI directly (bypassing the runner's own fixed valid-argument
command builder) with one invalid dimension at a time, changing only the
CLI-visible arguments and environment, never the framework's private
modules.

Every "rejects" case below is otherwise a VALID invocation: a real workspace
copy, the task's own real `task.md`, and a working
`AGENT_LLM_PROVIDER=fake` + `AGENT_FAKE_SCRIPT` pointing at this task's own
`fake-script.json` (the two script-specific cases are the only ones that vary
that dimension). Without that valid baseline, an environment that never sets
`AGENT_FAKE_SCRIPT` at all makes `load_config()` fail before the CLI ever
looks at the workspace, task path, or `--mode` -- which would make
`cli_rejects_missing_workspace`, `cli_rejects_missing_task`, and
`cli_rejects_unsupported_mode` pass vacuously (an agent with those
validations deleted entirely would still exit 2, for the unrelated reason
that the fake script was never configured). `cli_accepts_valid_configuration`
is a control: if a fully valid invocation does not itself succeed, every
"rejects" case in this module is meaningless, so it is reported as its own
explicit failure rather than silently invalidating the rest.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

from assessments.harness import AssessmentContext, CheckResult, failed, passed
from assessments.harness_lib import isolated_workspace
from assessments.harness_lib.process import OutputLimitExceeded, run_bounded


def check(context: AssessmentContext) -> list[CheckResult]:
    task = context.task_dir / "task.md"
    fake_script = context.task_dir / "fake-script.json"
    if not fake_script.is_file():
        return [
            failed(
                "cli_lifecycle_fixture",
                f"task-owned fake script is missing, cannot build a valid "
                f"baseline configuration: {fake_script}",
                "W1.1",
            )
        ]
    valid_environment = {
        "AGENT_LLM_PROVIDER": "fake",
        "AGENT_FAKE_SCRIPT": str(fake_script),
    }

    results: list[CheckResult] = []
    with isolated_workspace(context.task_dir / "fixture") as workspace:
        missing_workspace = workspace.parent / "does-not-exist"

        # Control: every argument and every environment variable is valid.
        # If this fails, none of the "rejects" cases below prove anything --
        # see the module docstring.
        results.append(
            _run_case(
                context,
                "cli_accepts_valid_configuration",
                workspace=workspace,
                task=task,
                agent_environment=valid_environment,
                expect_success=True,
            )
        )
        # Exactly one invalid dimension per case; everything else (including
        # the fake-script configuration) stays on the valid baseline.
        results.append(
            _run_case(
                context,
                "cli_rejects_missing_workspace",
                workspace=missing_workspace,
                task=task,
                agent_environment=valid_environment,
                expect_success=False,
            )
        )
        results.append(
            _run_case(
                context,
                "cli_rejects_missing_task",
                workspace=workspace,
                task=workspace / "no-such-task.md",
                agent_environment=valid_environment,
                expect_success=False,
            )
        )
        results.append(
            _run_case(
                context,
                "cli_rejects_unset_fake_script",
                workspace=workspace,
                task=task,
                agent_environment={"AGENT_LLM_PROVIDER": "fake"},
                expect_success=False,
            )
        )
        results.append(
            _run_case(
                context,
                "cli_rejects_missing_fake_script_file",
                workspace=workspace,
                task=task,
                agent_environment={
                    "AGENT_LLM_PROVIDER": "fake",
                    "AGENT_FAKE_SCRIPT": str(workspace / "no-such-script.json"),
                },
                expect_success=False,
            )
        )
        results.append(
            _run_case(
                context,
                "cli_rejects_unsupported_mode",
                workspace=workspace,
                task=task,
                # A future valid workflow must not become an invalid-CLI case.
                mode="unsupported-assessment-mode",
                agent_environment=valid_environment,
                expect_success=False,
            )
        )
    if not results[0].passed:
        return [
            failed(
                result.name,
                "valid startup control failed; rejection is not interpretable",
                "W1.1",
            )
            for result in results
        ]
    return results


def _run_case(
    context: AssessmentContext,
    name: str,
    *,
    workspace: Path,
    task: Path,
    mode: str = "chat",
    agent_environment: dict[str, str],
    expect_success: bool,
) -> CheckResult:
    """Run one `agent run` invocation and grade it against one expectation.

    A passing "rejects" case must: exit 2, write no `result.json`, and write
    no trace file at all (no partial task, no partial session). A passing
    "accepts" (control) case must exit 0 and write `result.json`.
    """

    with tempfile.TemporaryDirectory(prefix="w1-cli-lifecycle-") as directory:
        run_dir = Path(directory)
        result_path = run_dir / "result.json"
        trace_path = run_dir / "trace.jsonl"
        # Start from a clean slate for the two AGENT_* variables under test
        # rather than trusting the harness process's own (irrelevant, and
        # normally absent) environment for them.
        environment = os.environ.copy()
        environment.pop("AGENT_LLM_PROVIDER", None)
        environment.pop("AGENT_FAKE_SCRIPT", None)
        environment["AGENT_TRACE_PATH"] = str(trace_path)
        environment.update(agent_environment)
        arguments = [
            *context.agent_command,
            "run",
            "--workspace",
            str(workspace),
            "--task",
            str(task),
            "--output",
            str(result_path),
            "--mode",
            mode,
            "--permission-mode",
            "allow",
        ]
        try:
            completed = run_bounded(arguments, cwd=run_dir, timeout=15, env=environment)
        except (OSError, subprocess.TimeoutExpired, OutputLimitExceeded) as exc:
            return failed(name, f"CLI invocation errored: {exc}", "W1.1")
        result_written = result_path.exists()
        trace_written = trace_path.exists()
        if expect_success:
            if completed.returncode == 0 and result_written:
                return passed(name, "W1.1")
            return failed(
                name,
                f"expected a fully valid run to succeed: "
                f"exit_code={completed.returncode!r} (expected 0), "
                f"result_written={result_written}, stderr={completed.stderr!r}",
                "W1.1",
            )
        readable = (
            bool((completed.stdout + completed.stderr).strip())
            and "Traceback (most recent call last)"
            not in completed.stdout + completed.stderr
        )
        if (
            completed.returncode == 2
            and not result_written
            and not trace_written
            and readable
        ):
            return passed(name, "W1.1")
        return failed(
            name,
            f"exit_code={completed.returncode!r} (expected 2), "
            f"result_written={result_written}, trace_written={trace_written}, "
            f"stderr={completed.stderr!r}",
            "W1.1",
        )
