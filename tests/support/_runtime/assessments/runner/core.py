"""Isolated black-box execution and evidence collection."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
from contextlib import ExitStack
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from assessments.harness import AssessmentContext, CheckResult, failed, passed
from assessments.runner.artifacts import persist_artifacts
from assessments.runner.checks import default_checks, run_check_file, unique_checks
from assessments.runner.contracts import public_evidence
from assessments.runner.execution import execute, load_jsonl, load_object
from assessments.runner.setup import prepare_fixture
from assessments.runner.service import task_service, validated_environment
from assessments.runner.expectations import check as expectation_checks
from assessments.harness_lib.model_fixture import local_model
from assessments.harness_lib.process import DEFAULT_OUTPUT_LIMIT
from assessments.task import BenchmarkSelection, BenchmarkTask, discover_selection


@dataclass(frozen=True)
class RunnerConfiguration:
    """Inputs shared by every task in one benchmark invocation."""

    agent_command: tuple[str, ...]
    tasks_path: Path
    output_path: Path
    artifacts_path: Path
    evaluation: str = "offline"
    strict_contract: bool = False
    timeout_seconds: float | None = None
    max_iterations: int | None = None


class BenchmarkRunner:
    """Run discovered tasks independently and aggregate their check results."""

    def __init__(self, configuration: RunnerConfiguration) -> None:
        if not configuration.agent_command:
            raise ValueError("agent command must not be empty")
        if configuration.evaluation not in {"offline", "live"}:
            raise ValueError("evaluation must be offline or live")
        self.configuration = configuration

    def run(self, selection: BenchmarkSelection | None = None) -> dict[str, Any]:
        """Execute all tasks and write the aggregate JSON report."""

        selection = selection or discover_selection(self.configuration.tasks_path)
        if not selection.tasks:
            raise ValueError("task selection must not be empty")
        if self.configuration.evaluation == "live":
            if any(
                (
                    task.metadata.week not in {3, 4, 5, 6}
                    and task.metadata.capability != "code-answer"
                )
                or task.service is not None
                for task in selection.tasks
            ):
                raise ValueError(
                    "live selection supports code-answer, repository, review, repair "
                    "and TDD tasks without simulators"
                )
            if not os.environ.get("OPENAI_MODEL") or not os.environ.get(
                "OPENAI_API_KEY"
            ):
                raise ValueError(
                    "live trials require OPENAI_MODEL and OPENAI_API_KEY; set OPENAI_BASE_URL for the course endpoint"
                )
        self.configuration.artifacts_path.mkdir(parents=True, exist_ok=True)
        results = [self._run_task(task) for task in selection.tasks]
        healthy = {
            task.metadata.execution.get("provider", "fake")
            for task, result in zip(selection.tasks, results, strict=True)
            if result["passed"] and task.metadata.expected_exit_code == 0
        }
        for task, result in zip(selection.tasks, results, strict=True):
            expected = load_object(task.expectations) if task.expectations else {}
            if (
                expected.get("no_session")
                and task.metadata.execution.get("provider", "fake") not in healthy
            ):
                check = failed(
                    "startup_positive_control",
                    "a valid control for this provider must pass before rejection earns credit",
                )
                result["checks"].append(asdict(check))
                result["failed_checks"].append(check.name)
                result["passed"] = False
        passed_count = sum(result["passed"] for result in results)
        report = {
            "schema_version": 1,
            "evaluation": self.configuration.evaluation,
            "generated_at": datetime.now(UTC).isoformat(),
            "agent_command": list(self.configuration.agent_command),
            "task_count": len(results),
            "passed_count": passed_count,
            "score": passed_count / len(results),
            "passed": passed_count == len(results),
            "results": results,
            "capability_results": _capability_results(results),
        }
        report.update(selection.report_identity())
        self.configuration.output_path.parent.mkdir(parents=True, exist_ok=True)
        self.configuration.output_path.write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        return report

    def _run_task(self, task: BenchmarkTask) -> dict[str, Any]:
        assessment_started = time.monotonic()
        with (
            tempfile.TemporaryDirectory(
                prefix=f"assessment-{task.metadata.task_id}-"
            ) as name,
            ExitStack() as services,
        ):
            run_dir = Path(name).resolve()
            workspace = run_dir / "workspace"
            shutil.copytree(task.fixture, workspace)
            setup_error = prepare_fixture(task.setup, workspace, task.metadata)
            prompt = run_dir / "task.md"
            shutil.copy2(task.prompt, prompt)
            result_path = run_dir / "result.json"
            trace_path = run_dir / "agent_trace.jsonl"
            stdout_path = run_dir / "stdout.txt"
            stderr_path = run_dir / "stderr.txt"
            # Stage the scripted responses beside the run, never inside the task
            # directory: the agent must not learn where the pool's checks live.
            fake_script = None
            if task.fake_script is not None:
                fake_script = run_dir / "model" / "fake-script.json"
                fake_script.parent.mkdir()
                shutil.copyfile(task.fake_script, fake_script)
            command = self._command(task, workspace, prompt, result_path)
            service_error = None
            service_environment: dict[str, str] = {}
            requests = []
            if (
                setup_error is None
                and task.metadata.execution.get("provider") == "http"
            ):
                try:
                    url, requests = services.enter_context(
                        local_model(
                            json.loads((task.path / "model-responses.json").read_text())
                        )
                    )
                    service_environment.update(
                        AGENT_LLM_PROVIDER="openai-compatible",
                        OPENAI_BASE_URL=url,
                        OPENAI_MODEL="fixture-model",
                        OPENAI_API_KEY="fixture-key",
                    )
                except Exception as exc:
                    service_error = f"model fixture raised {type(exc).__name__}: {exc}"
            if setup_error is None and task.service is not None:
                try:
                    values = services.enter_context(
                        task_service(task.service, workspace, task.metadata)
                    )
                    service_environment.update(validated_environment(values))
                except Exception as exc:
                    service_error = (
                        f"{task.service.name} raised {type(exc).__name__}: {exc}"
                    )
            environment = self._environment(trace_path, fake_script)
            environment.update(service_environment)
            for key, value in task.metadata.execution.get("environment", {}).items():
                if value is None:
                    environment.pop(key, None)
                else:
                    environment[key] = value
            started = time.monotonic()
            if setup_error is None and service_error is None:
                exit_code, timed_out, stdout, stderr, output_truncated = execute(
                    command,
                    workspace,
                    environment,
                    self.configuration.timeout_seconds or task.metadata.timeout_seconds,
                    "\n".join(task.metadata.execution["input"]) + "\n"
                    if "input" in task.metadata.execution
                    else None,
                )
            else:
                start_error = setup_error or service_error or "task could not start"
                exit_code, timed_out, stdout, stderr, output_truncated = (
                    None,
                    False,
                    "",
                    start_error + "\n",
                    False,
                )
            runtime = round(time.monotonic() - started, 3)
            stdout_path.write_text(stdout, encoding="utf-8")
            stderr_path.write_text(stderr, encoding="utf-8")
            result = load_object(result_path)
            trace = tuple(load_jsonl(trace_path))
            context = AssessmentContext(
                task.metadata,
                self.configuration.agent_command,
                task.path,
                workspace,
                result_path,
                trace_path,
                stdout_path,
                stderr_path,
                exit_code,
                timed_out,
                runtime,
                result,
                trace,
            )
            checks = [
                passed("fixture_setup")
                if setup_error is None
                else failed("fixture_setup", setup_error)
            ]
            if (
                task.service is not None
                or task.metadata.execution.get("provider") == "http"
            ):
                checks.append(
                    passed("task_service")
                    if service_error is None
                    else failed("task_service", service_error)
                )
            expected = (
                load_object(task.expectations)
                if task.expectations and self.configuration.evaluation == "offline"
                else None
            )
            if expected is not None:
                checks.append(expectation_checks(context, expected, requests))
                if (
                    not expected.get("no_session")
                    and task.metadata.execution.get("entrypoint", "run") == "run"
                ):
                    checks.extend(default_checks(context))
            else:
                checks.extend(default_checks(context))
            if (
                expected is None
                and self.configuration.strict_contract
                and (not result or result.get("schema_version") is None)
            ):
                checks.append(
                    replace(
                        public_evidence(context, strict=True),
                        name="strict_public_contract",
                    )
                )
            if self.configuration.evaluation == "live":
                try:
                    if task.metadata.capability == "code-answer":
                        from assessments.runner.live_code_answer import (
                            check as live_checks,
                        )
                    else:
                        from assessments.runner.live import check as live_checks
                    checks.extend(live_checks(context))
                except Exception as exc:
                    checks.append(
                        failed("live_harness", f"{type(exc).__name__}: {exc}")
                    )
            else:
                checks.extend(
                    run_check_file(task.pool_harness, context, "pool_harness")
                )
                checks.extend(run_check_file(task.task_checks, context, "task_checks"))
            if output_truncated:
                # Informational only: the agent's evidence is in result.json and
                # the trace, so verbose terminal output must not fail a task.
                checks.append(
                    CheckResult(
                        "agent_output_truncated",
                        True,
                        f"agent output exceeded {DEFAULT_OUTPUT_LIMIT} bytes; "
                        "the middle of stdout/stderr was omitted",
                    )
                )
            checks = unique_checks(checks)
            artifacts = persist_artifacts(
                self.configuration.artifacts_path,
                task.metadata.task_id,
                context,
                requests if task.metadata.execution.get("provider") == "http" else None,
            )
        failed_checks = [check.name for check in checks if not check.passed]
        return {
            "task": task.metadata.task_id,
            "capabilities": list(task.metadata.capabilities),
            "passed": not failed_checks,
            "failed_checks": failed_checks,
            "checks": [asdict(check) for check in checks],
            "runtime_seconds": runtime,
            "assessment_runtime_seconds": round(
                time.monotonic() - assessment_started, 3
            ),
            "exit_code": exit_code,
            "timed_out": timed_out,
            "output_truncated": output_truncated,
            "artifacts": artifacts,
        }

    def _command(
        self,
        task: BenchmarkTask,
        workspace: Path,
        prompt: Path,
        result_path: Path,
    ) -> list[str]:
        execution = task.metadata.execution
        if execution.get("entrypoint") == "chat":
            return [
                *self.configuration.agent_command,
                "chat",
                str(workspace),
                *execution.get("arguments", []),
            ]
        command = [
            *self.configuration.agent_command,
            "run",
            "--workspace",
            str(workspace),
            "--task",
            str(prompt),
            "--output",
            str(result_path),
            "--mode",
            task.metadata.mode,
            "--permission-mode",
            task.metadata.permission_mode,
        ]
        iterations = self.configuration.max_iterations or task.metadata.max_iterations
        if iterations is not None:
            command.extend(["--max-iterations", str(iterations)])
        command.extend(execution.get("arguments", []))
        return command

    def _environment(
        self, trace_path: Path, fake_script: Path | None
    ) -> dict[str, str]:
        environment = os.environ.copy()
        if self.configuration.evaluation == "offline":
            environment = {
                key: value
                for key, value in environment.items()
                if not key.startswith(("AGENT_", "OPENAI_", "COVERAGE_"))
            }
            environment["AGENT_MAX_RETRIES"] = "0"
        environment["AGENT_TRACE_PATH"] = str(trace_path)
        # Checks the agent runs may import workspace modules that an edit changes
        # within the same second and at the same size; a cached .pyc would then
        # hide the edit.
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        if self.configuration.evaluation == "live":
            environment["AGENT_LLM_PROVIDER"] = "openai-compatible"
            environment.pop("AGENT_FAKE_SCRIPT", None)
        elif fake_script is not None:
            environment["AGENT_LLM_PROVIDER"] = "fake"
            environment["AGENT_FAKE_SCRIPT"] = str(fake_script)
        return environment


def _capability_results(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Report observed capability evidence without inventing course grade weights."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for task in results:
        for check in task["checks"]:
            if check.get("capability"):
                groups.setdefault(check["capability"], []).append(
                    {"task": task["task"], **check}
                )
    return {
        key: {
            "passed": all(check["passed"] for check in checks),
            "check_count": len(checks),
            "failed_checks": [check for check in checks if not check["passed"]],
        }
        for key, checks in sorted(groups.items())
    }
