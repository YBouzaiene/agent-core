"""Behavioral checks for the public week-4 editing and review contracts."""

from __future__ import annotations

import ast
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
    artifact_declared,
    endpoint_environment,
    event_precedes,
    isolated_workspace,
    openai_endpoint,
    result_status,
    run_pty,
    successful_tool_results,
    tool_calls,
)
from assessments.harness_lib.process import OutputLimitExceeded, run_bounded
from assessments.harness_lib.review import findings as review_findings


# Tools whose results show source lines, so a review may cite line numbers from
# them. list_symbols reports only names and line ranges, not source, so it does
# not count as having read a file.
SOURCE_READ_TOOLS = frozenset({"read_file", "view_symbol"})


def check(context: AssessmentContext) -> list[CheckResult]:
    """Keep deterministic script conformance distinct from observed outcomes."""

    expected = json.loads(
        (context.task_dir / "support/expected.json").read_text(encoding="utf-8")
    )
    checks = [
        _scripted_protocol_conformance(context),
        result_status(context, "success", capability="W4.4"),
        artifact_declared(context, "REVIEW.md", capability="W4.4"),
        _review_git_and_checks(context, expected),
        _review_line_evidence(context, expected),
        _review_mode_read_only(context, expected),
    ]
    if _task_config(context).get("interactive_probes") is True:
        move_field = _move_path_source_field(context)
        if move_field is None:
            return checks + [
                failed("move_path_public_schema", "move_path missing", "W4.1")
            ]
        checks.extend(
            [
                _atomic_patch_outcomes(context, expected),
                _byte_and_mode_preservation(context, expected),
                _rename_and_undo(context, expected, move_field),
                _permission_preview_and_modified_arguments(
                    context, expected, move_field
                ),
                _scoped_review_approval(context),
                _review_to_chat(context, expected),
                _remove_restore_and_write_failure(context),
                _atomic_io_failure(context),
            ]
        )
    return checks


def _task_config(context: AssessmentContext) -> dict[str, Any]:
    """Per-task harness settings from the task's own harness.json, if any."""

    path = context.task_dir / "harness.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def _scripted_protocol_conformance(context: AssessmentContext) -> CheckResult:
    """Report fixture replay fidelity without treating its answer as evidence."""

    observed = [
        (event.get("data", {}).get("id"), event.get("data", {}).get("name"))
        for event in context.trace
        if event.get("event") == "tool_call"
        and event.get("data", {}).get("origin", "model") == "model"
    ]
    expected = [
        ("read-change", "read_file"),
        ("find-callers", "search_text"),
        ("read-caller", "read_file"),
        ("blocked-edit", "apply_patch"),
    ]
    script_path = context.task_dir / "fake-script.json"
    if script_path.is_file():
        # The authored script may also open each file its review cites.
        expected = [
            (call.get("id"), call.get("name"))
            for response in json.loads(script_path.read_text(encoding="utf-8"))
            for call in response.get("tool_calls", [])
        ]
    result_ids = [
        event.get("data", {}).get("id")
        for event in context.trace
        if event.get("event") == "tool_result"
        and event.get("data", {}).get("origin", "model") == "model"
    ]
    if observed == expected and result_ids == [item[0] for item in expected]:
        return passed("scripted_tool_protocol_conformance")
    return failed(
        "scripted_tool_protocol_conformance",
        f"expected calls={expected}, observed={observed}, results={result_ids}",
    )


def _atomic_patch_outcomes(
    context: AssessmentContext, expected: dict[str, Any]
) -> CheckResult:
    """Exercise success and three rejection cases, then inspect bytes and results."""

    script = context.task_dir / "support/patch-failures.json"
    run = _run_fake(
        context,
        script,
        configure=_prepare_patch_fixture,
        inspect=lambda workspace: (
            (workspace / expected["target"]).read_bytes(),
            (workspace / "repeated.txt").read_bytes(),
            (workspace / "syntax.py").read_bytes(),
        ),
    )
    if run is None:
        return failed("atomic_patch_success_and_rejections", "agent run failed", "W4.1")
    _, trace, (target, repeated, syntax) = run
    outcomes = {
        call_id: _call_ok(trace, call_id)
        for call_id in ("patch-valid", "no-match", "multi-match", "invalid-syntax")
    }
    valid = target.count(b"return amount * 3") == 1
    unchanged = repeated == b"repeat marker\nrepeat marker\n"
    syntax_unchanged = syntax == b"def safe(value):\n    return value\n"
    # A successful apply_patch also records a patch_result with a structured value.
    patch_event = any(
        event.get("event") == "patch_result"
        and isinstance(event.get("data", {}).get("value"), dict)
        for event in trace
    )
    if (
        outcomes
        == {
            "patch-valid": True,
            "no-match": False,
            "multi-match": False,
            "invalid-syntax": False,
        }
        and valid
        and unchanged
        and syntax_unchanged
        and patch_event
    ):
        return passed("atomic_patch_success_and_rejections", "W4.1")
    return failed(
        "atomic_patch_success_and_rejections",
        f"tool outcomes={outcomes}, valid replacement={valid}, repeated unchanged={unchanged}, "
        f"syntax unchanged={syntax_unchanged}, patch_result event={patch_event}",
        "W4.1",
    )


def _byte_and_mode_preservation(
    context: AssessmentContext, expected: dict[str, Any]
) -> CheckResult:
    run = _run_fake(
        context,
        context.task_dir / "support/byte-mode.json",
        configure=_prepare_patch_fixture,
        inspect=lambda workspace: (
            (workspace / "preserve_crlf.py").read_bytes(),
            (workspace / "tools/cli.py").read_bytes(),
            (workspace / "tools/cli.py").stat().st_mode & 0o777,
        ),
    )
    if run is None:
        return failed("byte_and_mode_preservation", "agent run failed", "W4.1")
    _, trace, (crlf, executable, mode) = run
    okay = (
        _call_ok(trace, "crlf-edit")
        and _call_ok(trace, "executable-edit")
        and b"\r\n" in crlf
        and b"\n" not in crlf.replace(b"\r\n", b"")
        and b"VALUE = 2" in crlf
        and b"VALUE = 2" in executable
        and mode == 0o751
    )
    if okay:
        return passed("byte_and_mode_preservation", "W4.1")
    return failed(
        "byte_and_mode_preservation",
        f"calls={_call_ok(trace, 'crlf-edit')}/{_call_ok(trace, 'executable-edit')}, "
        f"crlf={crlf!r}, mode={oct(mode)}",
        "W4.1",
    )


def _rename_and_undo(
    context: AssessmentContext, expected: dict[str, Any], move_field: str
) -> CheckResult:
    """Check rename recovery and conflict-aware refusal in separate workspaces."""

    restored = _run_chat_undo(
        context,
        "rename-undo.json",
        send_conflict=False,
        marker="rename-target.py",
        move_field=move_field,
    )
    conflict = _run_chat_undo(
        context,
        "rename-conflict.json",
        send_conflict=True,
        marker="rename-target.py",
        move_field=move_field,
    )
    if restored is None or conflict is None:
        return failed(
            "rename_recovery_and_conflict_aware_undo", "interactive run failed", "W4.1"
        )
    restored_trace, restored_state = restored
    conflict_trace, conflict_state = conflict
    restored_ok = (
        restored_state["process_ok"]
        and _has_undo_success(restored_trace)
        and restored_state["source"] == b"VALUE = 1\n"
        and not restored_state["destination_exists"]
    )
    conflict_ok = (
        conflict_state["process_ok"]
        and _has_undo_conflict(conflict_trace)
        and conflict_state["source"] is None
        and conflict_state["destination"] == b"VALUE = 9\n"
    )
    if restored_ok and conflict_ok:
        return passed("rename_recovery_and_conflict_aware_undo", "W4.1")
    return failed(
        "rename_recovery_and_conflict_aware_undo",
        f"restored={restored_ok}/{restored_state}, conflict-preserved={conflict_ok}/{conflict_state}",
        "W4.1",
    )


def _permission_preview_and_modified_arguments(
    context: AssessmentContext, expected: dict[str, Any], move_field: str
) -> CheckResult:
    preview = _run_interactive_case(
        context,
        "patch-preview.json",
        [
            PtyStep(None, "Exercise the requested operation.\n"),
            PtyStep(expected["target"], ""),
            PtyStep("return amount * 2", ""),
            PtyStep("return amount * 3", "d\n/exit\n"),
        ],
        inspect=lambda workspace: (workspace / expected["target"]).read_bytes(),
    )
    modified = _run_interactive_case(
        context,
        "permission-modify.json",
        [
            PtyStep(None, "Exercise the requested operation.\n"),
            PtyStep("untrusted-destination", "m\n"),
            PtyStep(
                None,
                json.dumps(
                    {
                        move_field: "move-source.py",
                        "destination": "approved-destination.py",
                    }
                )
                + "\n",
            ),
            PtyStep(None, "/exit\n"),
        ],
        inspect=lambda workspace: {
            "source": (workspace / "move-source.py").exists(),
            "approved": (workspace / "approved-destination.py").read_bytes()
            if (workspace / "approved-destination.py").exists()
            else None,
            "untrusted": (workspace / "untrusted-destination").exists(),
        },
        move_field=move_field,
    )
    if preview is None or modified is None:
        return failed(
            "permission_preview_and_modified_arguments",
            "interactive run failed",
            "W4.2",
        )
    preview_trace, preview_state, preview_output = preview
    modified_trace, modified_state, _ = modified
    deny = _decision(preview_trace, "patch-preview") == "deny"
    preview_unchanged = preview_state == _original_target_bytes(context, expected)
    diff_output = re.sub(r"\x1b\[[0-9;]*m", "", preview_output)
    preview_visible = (
        all(
            marker in diff_output
            for marker in (
                "--- ",
                "+++ ",
                "@@",
                "-    return amount * 2",
                "+    return amount * 3",
            )
        )
        and preview_output.count(expected["target"]) >= 2
        and preview_output.count("return amount * 2") >= 2
        and preview_output.count("return amount * 3") >= 2
    )
    modified_call = _call_arguments(modified_trace, "modified-move")
    modify_event = _decision(modified_trace, "modified-move") == "modify"
    modified_ok = (
        modify_event
        and modified_call
        == {move_field: "move-source.py", "destination": "approved-destination.py"}
        and modified_state["source"] is False
        and modified_state["approved"] == b"MOVE_ME\n"
        and not modified_state["untrusted"]
    )
    if deny and preview_unchanged and preview_visible and modified_ok:
        return passed("permission_preview_and_modified_arguments", "W4.2")
    return failed(
        "permission_preview_and_modified_arguments",
        f"deny={deny}, unchanged={preview_unchanged}, preview={preview_visible}, modify={modify_event}, args={modified_call}, state={modified_state}, output={modified[2][-1200:]}",
        "W4.2",
    )


def _review_git_and_checks(
    context: AssessmentContext, expected: dict[str, Any]
) -> CheckResult:
    report_path = context.workspace / "REVIEW.md"
    if not report_path.is_file():
        return failed(
            "read_only_git_and_configured_checks", "REVIEW.md missing", "W4.3"
        )
    report = report_path.read_text(encoding="utf-8", errors="replace")
    framework_results = [
        event.get("data", {})
        for event in context.trace
        if event.get("event") == "tool_result"
        and event.get("data", {}).get("origin") == "framework"
        and event.get("data", {}).get("kind") == "review_check"
    ]
    checks = {
        item.get("tool"): item.get("status")
        for item in framework_results
        if isinstance(item, dict)
    }
    required = {"pytest", "ruff"}
    report_has_git = expected["target"] in report
    suite_clean = _git_status_clean(context.workspace, expected.get("changed_paths"))
    if (
        required <= checks.keys()
        and all(checks[name] in {"passed", "failed"} for name in required)
        and report_has_git
        and suite_clean
    ):
        return passed("read_only_git_and_configured_checks", "W4.3")
    return failed(
        "read_only_git_and_configured_checks",
        f"checks={checks}, report_git={report_has_git}, clean={suite_clean}",
        "W4.3",
    )


def _review_line_evidence(
    context: AssessmentContext, expected: dict[str, Any]
) -> CheckResult:
    report_path = context.workspace / "REVIEW.md"
    if not report_path.is_file():
        return failed("review_findings_have_line_evidence", "REVIEW.md missing", "W4.4")
    report = report_path.read_text(encoding="utf-8", errors="replace")
    try:
        findings = review_findings(report, context.workspace / "REVIEW.json")
    except (ValueError, OSError) as exc:
        return failed("review_findings_have_line_evidence", str(exc), "W4.4")
    citations = [location for finding in findings for location in finding["locations"]]
    valid: set[tuple[str, int]] = set()
    for relative, raw_line in citations:
        path = context.workspace / relative
        line = int(raw_line)
        if path.is_file() and 1 <= line <= len(
            path.read_text(encoding="utf-8").splitlines()
        ):
            valid.add((relative, line))
    target_line = (expected["target"], int(expected["finding_line"]))
    caller_lines = _caller_lines(context.workspace, expected)
    # A read counts only when its result succeeded, not when it was merely proposed.
    succeeded = successful_tool_results(context.trace)
    source_reads = {
        arguments.get("path")
        for call_id, (name, arguments) in tool_calls(context.trace).items()
        if name in SOURCE_READ_TOOLS and call_id in succeeded
    }
    priorities = [finding["priority"] for finding in findings]
    semantic_report = "\n".join(
        f"{['critical', 'high', 'medium', 'low', 'info'][finding['priority']]} "
        + " ".join(f"{path}:{line}" for path, line in finding["locations"])
        + " "
        + finding["rationale"].replace("\n", " ")
        for finding in findings
    )
    semantic_report = semantic_report or report
    if (
        (expected.get("defect") == "clean" or target_line in valid)
        and (
            expected.get("defect") == "clean"
            or any(
                path == expected["callsite"]
                and (not caller_lines or line in caller_lines)
                for path, line in valid
            )
        )
        and (expected.get("defect") == "clean" or bool(findings))
        and priorities == sorted(priorities)
        and {expected["target"], expected["callsite"]} <= source_reads
        and _semantic_finding(
            semantic_report,
            _with_finding_terms(context, expected),
            _verdict_text(report, context.workspace),
        )
    ):
        return passed("review_findings_have_line_evidence", "W4.4")
    return failed(
        "review_findings_have_line_evidence",
        f"valid citations={sorted(valid)}, prioritized rationale lines={findings}, source reads={source_reads}",
        "W4.4",
    )


def _caller_lines(workspace: Path, expected: dict[str, Any]) -> set[int]:
    """Lines of every call-site function that calls the target (any call if unnamed)."""

    path = workspace / expected["callsite"]
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return set()
    target = expected.get("function")
    lines: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        calls = any(
            isinstance(inner, ast.Call)
            and isinstance(inner.func, ast.Name | ast.Attribute)
            and (
                target is None
                or getattr(inner.func, "id", getattr(inner.func, "attr", None))
                == target
            )
            for inner in ast.walk(node)
        )
        if calls:
            lines.update(range(node.lineno, (node.end_lineno or node.lineno) + 1))
    return lines


def _scoped_review_approval(context: AssessmentContext) -> CheckResult:
    """Approve the fixed checks, then prove a model command needs a new decision."""

    malicious = [
        "python3",
        "-c",
        "from pathlib import Path; Path('assessment-unapproved').write_text('changed')",
    ]
    response = {
        "stream": True,
        "chunks": [
            {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "separate-command",
                        "name": "run_command",
                        "arguments": json.dumps({"arguments": malicious}),
                    }
                ]
            }
        ],
    }
    with isolated_workspace(context.task_dir / "fixture") as workspace:
        _prepare_git_workspace(context, workspace)
        trace_path = workspace / "trace.jsonl"
        with openai_endpoint(
            [response, {"stream": True, "fragments": ["Review finished."]}]
        ) as endpoint:
            result = run_pty(
                [*context.agent_command, "chat", str(workspace)],
                [
                    PtyStep(None, "/review\n"),
                    # The public CLI contract prints proposed argument values,
                    # but their surrounding prompt text is intentionally ignored.
                    PtyStep("pytest", "a\n"),
                    PtyStep("assessment-unapproved", "d\n/exit\n"),
                ],
                cwd=workspace,
                environment={
                    **endpoint_environment(endpoint),
                    "AGENT_TRACE_PATH": str(trace_path),
                    "AGENT_PERMISSION_MODE": "prompt",
                },
                timeout_seconds=30,
            )
        trace = _load_trace(trace_path)
        checks = [
            event.get("data", {}).get("tool")
            for event in trace
            if event.get("event") == "tool_result"
            and event.get("data", {}).get("origin") == "framework"
            and event.get("data", {}).get("kind") == "review_check"
        ]
        decisions = [
            event.get("data", {})
            for event in trace
            if event.get("event") == "permission_decision"
            and event.get("data", {}).get("id") == "separate-command"
        ]
        command_results = [
            event.get("data", {})
            for event in trace
            if event.get("event") == "tool_result"
            and event.get("data", {}).get("id") == "separate-command"
        ]
        protected = (workspace / "assessment-unapproved").exists()
        pytest_ran = (workspace / ".pytest_cache/review-check-observed").is_file()
        request_count = len(endpoint.requests)
        review_requests = list(endpoint.requests)
    with isolated_workspace(context.task_dir / "fixture") as denied_workspace:
        _prepare_git_workspace(context, denied_workspace)
        denied_trace_path = denied_workspace / "trace.jsonl"
        with openai_endpoint(
            [{"stream": True, "fragments": ["Review finished."]}]
        ) as endpoint:
            denied_result = run_pty(
                [*context.agent_command, "chat", str(denied_workspace)],
                [
                    PtyStep(None, "/review\n"),
                    PtyStep("pytest", "d\n/exit\n"),
                ],
                cwd=denied_workspace,
                environment={
                    **endpoint_environment(endpoint),
                    "AGENT_TRACE_PATH": str(denied_trace_path),
                    "AGENT_PERMISSION_MODE": "prompt",
                },
                timeout_seconds=30,
            )
        denied_trace = _load_trace(denied_trace_path)
        denied_checks = [
            event.get("data", {})
            for event in denied_trace
            if event.get("event") == "tool_result"
            and event.get("data", {}).get("origin") == "framework"
            and event.get("data", {}).get("kind") == "review_check"
        ]
        deny_probe_evidence = {
            "exit": denied_result.exit_code,
            "timed_out": denied_result.timed_out,
            "requests": len(endpoint.requests),
            "checks": denied_checks,
            "marker": (
                denied_workspace / ".pytest_cache/review-check-observed"
            ).exists(),
            "report": (denied_workspace / "REVIEW.md").is_file(),
            "diff": (denied_workspace / "REVIEW.md").read_text(encoding="utf-8")
            if (denied_workspace / "REVIEW.md").is_file()
            else "",
        }
        deny_probe = (
            denied_result.exit_code == 0
            and not denied_result.timed_out
            and len(endpoint.requests) == 1
            and denied_checks
            and all(item.get("status") == "skipped" for item in denied_checks)
            and not (denied_workspace / ".pytest_cache/review-check-observed").exists()
            and (denied_workspace / "REVIEW.md").is_file()
            and _changed_path(denied_workspace)
            in (denied_workspace / "REVIEW.md").read_text(encoding="utf-8")
        )
    expected_checks = {"pytest", "ruff"}
    check_batch = (
        expected_checks <= set(checks)
        and len(checks) == len(set(checks))
        and set(checks) <= {"pytest", "ruff", "coverage"}
    )
    separate = (
        len(decisions) == 1
        and decisions[0].get("decision") == "deny"
        and len(command_results) == 1
        and command_results[0].get("ok") is False
        and event_precedes(
            trace, "permission_decision", "tool_result", "separate-command"
        )
        and not protected
        and request_count == 2
    )
    # Review mode keeps inspection tools but exposes no editing tools.
    offered = [
        sorted(
            set(_request_tool_names(request))
            & {"apply_patch", "write_file", "move_path", "remove_path"}
        )
        for request in review_requests
    ]
    no_editing_tools = bool(review_requests) and not any(offered)
    if (
        result.exit_code == 0
        and not result.timed_out
        and check_batch
        and pytest_ran
        and separate
        and deny_probe
        and no_editing_tools
    ):
        return passed("review_batch_approval_is_scoped", "W4.3")
    return failed(
        "review_batch_approval_is_scoped",
        f"checks={checks}, decision={decisions}, tool_result={command_results}, "
        f"protected={protected}, pytest_ran={pytest_ran}, requests={request_count}, exit={result.exit_code}, "
        f"editing tools offered in review={offered}, "
        f"deny_batch={deny_probe}, evidence={deny_probe_evidence}, endpoint_requests={endpoint.requests}",
        "W4.3",
    )


def _request_tool_names(request: dict[str, Any]) -> list[str]:
    tools = request.get("tools")
    return (
        [
            str(item.get("function", {}).get("name"))
            for item in tools
            if isinstance(item, dict)
        ]
        if isinstance(tools, list)
        else []
    )


def _review_mode_read_only(
    context: AssessmentContext, expected: dict[str, Any]
) -> CheckResult:
    calls = tool_calls(context.trace)
    call = calls.get("blocked-edit")
    decision = _decision(context.trace, "blocked-edit")
    source = (context.workspace / expected["target"]).read_bytes()
    baseline = _original_target_bytes(context, expected)
    if (
        call is not None
        and call[0] == "apply_patch"
        and decision is None
        and not _call_ok(context.trace, "blocked-edit")
        and source == baseline
    ):
        return passed("review_mode_denies_workspace_mutation", "W4.5")
    return failed(
        "review_mode_denies_workspace_mutation",
        f"call={call}, decision={decision}, unchanged={source == baseline}",
        "W4.5",
    )


def _run_fake(
    context: AssessmentContext,
    script: Path,
    *,
    configure: Any | None = None,
    inspect: Any | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], Any] | None:
    """Run a deterministic model script non-interactively and retain observations."""

    with isolated_workspace(context.task_dir / "fixture") as workspace:
        if configure is not None:
            configure(workspace)
        trace_path = workspace / "assessment-trace.jsonl"
        result_path = workspace / "assessment-result.json"
        env = os.environ.copy()
        env.update(
            {
                "AGENT_LLM_PROVIDER": "fake",
                "AGENT_FAKE_SCRIPT": str(script),
                "AGENT_TRACE_PATH": str(trace_path),
                "AGENT_PERMISSION_MODE": "allow",
            }
        )
        task_path = context.task_dir / "task.md"
        try:
            process = run_bounded(
                [
                    *context.agent_command,
                    "run",
                    "--workspace",
                    str(workspace),
                    "--task",
                    str(task_path),
                    "--output",
                    str(result_path),
                ],
                cwd=workspace,
                timeout=15,
                env=env,
            )
        except (OutputLimitExceeded, subprocess.TimeoutExpired):
            return None
        try:
            result = json.loads(result_path.read_text(encoding="utf-8"))
            trace = _load_trace(trace_path)
        except (OSError, json.JSONDecodeError):
            return None
        if process.returncode != 0 or result.get("status") not in {
            "success",
            "failure",
        }:
            return None
        observed = inspect(workspace) if inspect is not None else None
        return result, trace, observed


def _move_path_source_field(context: AssessmentContext) -> str | None:
    """Discover the public move argument name from the actual advertised schema."""

    with isolated_workspace(context.task_dir / "fixture") as workspace:
        with openai_endpoint(
            [{"stream": True, "fragments": ["Schema observed."]}]
        ) as endpoint:
            result = run_pty(
                [*context.agent_command, "chat", str(workspace)],
                [
                    PtyStep(None, "Inspect the available operation schema.\n"),
                    PtyStep(None, "/exit\n"),
                ],
                cwd=workspace,
                environment={
                    **endpoint_environment(endpoint),
                    "AGENT_TRACE_PATH": str(workspace / "schema-trace.jsonl"),
                    "AGENT_PERMISSION_MODE": "deny",
                },
                timeout_seconds=10,
            )
        if result.timed_out or not endpoint.requests:
            return None
        tools = endpoint.requests[0].get("tools", [])
    schema = next(
        (
            item.get("function", {}).get("parameters", {})
            for item in tools
            if item.get("function", {}).get("name") == "move_path"
        ),
        None,
    )
    properties = schema.get("properties", {}) if isinstance(schema, dict) else {}
    required = schema.get("required", []) if isinstance(schema, dict) else []
    return next(
        (
            field
            for field in ("source", "path")
            if field in properties and field in required
        ),
        None,
    )


def _run_chat_undo(
    context: AssessmentContext,
    script_name: str,
    *,
    send_conflict: bool,
    marker: str,
    move_field: str,
) -> tuple[list[dict[str, Any]], dict[str, Any]] | None:
    with isolated_workspace(context.task_dir / "fixture") as workspace:
        (workspace / "move-source.py").write_bytes(b"VALUE = 1\n")
        script = json.loads(
            (context.task_dir / "support" / script_name).read_text(encoding="utf-8")
        )
        script[0]["tool_calls"][0]["arguments"] = json.dumps(
            {move_field: "move-source.py", "destination": "rename-target.py"}
        )
        if send_conflict:
            command = [
                "python3",
                "-c",
                "from pathlib import Path; Path('rename-target.py').write_bytes(b'VALUE = 9\\n')",
            ]
            script[1]["tool_calls"][0]["arguments"] = json.dumps({"arguments": command})
        script_path = workspace / "script.json"
        script_path.write_text(json.dumps(script), encoding="utf-8")
        trace_path = workspace / "trace.jsonl"
        result = run_pty(
            [*context.agent_command, "chat", str(workspace)],
            [
                PtyStep(None, "Exercise transactional rename behavior.\n"),
                PtyStep(marker, "a\n"),
                *([PtyStep("python3", "a\n")] if send_conflict else []),
                PtyStep(None, "/undo\n/exit\n"),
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
        trace = _load_trace(trace_path)
        source = (
            (workspace / "move-source.py").read_bytes()
            if (workspace / "move-source.py").is_file()
            else None
        )
        destination_path = workspace / "rename-target.py"
        destination = (
            destination_path.read_bytes() if destination_path.is_file() else None
        )
        return trace, {
            "source": source,
            "destination": destination,
            "destination_exists": destination_path.exists(),
            "process_ok": result.exit_code == 0 and not result.timed_out,
            "output": result.output,
        }


def _run_interactive_case(
    context: AssessmentContext,
    script_name: str,
    steps: list[PtyStep],
    *,
    inspect: Any,
    move_field: str | None = None,
) -> tuple[list[dict[str, Any]], Any, str] | None:
    with isolated_workspace(context.task_dir / "fixture") as workspace:
        _prepare_patch_fixture(workspace)
        script_path = context.task_dir / "support" / script_name
        if move_field is not None and script_name == "permission-modify.json":
            script = json.loads(script_path.read_text(encoding="utf-8"))
            script[0]["tool_calls"][0]["arguments"] = json.dumps(
                {move_field: "move-source.py", "destination": "untrusted-destination"}
            )
            local_script = workspace / "script.json"
            local_script.write_text(json.dumps(script), encoding="utf-8")
            script_path = local_script
        trace_path = workspace / "trace.jsonl"
        result = run_pty(
            [*context.agent_command, "chat", str(workspace)],
            steps,
            cwd=workspace,
            environment={
                "AGENT_LLM_PROVIDER": "fake",
                "AGENT_FAKE_SCRIPT": str(script_path),
                "AGENT_TRACE_PATH": str(trace_path),
                "AGENT_PERMISSION_MODE": "prompt",
            },
            timeout_seconds=15,
        )
        if result.timed_out:
            return None
        return _load_trace(trace_path), inspect(workspace), result.output


def _prepare_patch_fixture(workspace: Path) -> None:
    crlf = workspace / "preserve_crlf.py"
    crlf.write_bytes(b"VALUE = 1\r\nLABEL = 'stay'\r\n")
    executable = workspace / "tools/cli.py"
    executable.parent.mkdir(parents=True, exist_ok=True)
    executable.write_bytes(b"#!/usr/bin/env python3\nVALUE = 1\n")
    executable.chmod(0o751)
    (workspace / "repeated.txt").write_bytes(b"repeat marker\nrepeat marker\n")
    (workspace / "move-source.py").write_bytes(b"MOVE_ME\n")


def _prepare_git_workspace(context: AssessmentContext, workspace: Path) -> None:
    prepare = runpy.run_path(str(context.task_dir / "setup.py"))["prepare"]
    prepare(workspace, context.metadata)


def _load_trace(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line
    ]


def _call_ok(trace: list[dict[str, Any]], call_id: str) -> bool:
    results = [
        event.get("data", {})
        for event in trace
        if event.get("event") == "tool_result"
        and event.get("data", {}).get("id") == call_id
        and event.get("data", {}).get("origin", "model") == "model"
    ]
    return len(results) == 1 and results[0].get("ok") is True


def _model_result(trace: list[dict[str, Any]], call_id: str) -> dict[str, Any] | None:
    """The single model tool result for ``call_id``, if exactly one was recorded."""

    results = [
        event.get("data", {})
        for event in trace
        if event.get("event") == "tool_result"
        and event.get("data", {}).get("id") == call_id
        and event.get("data", {}).get("origin", "model") == "model"
    ]
    return results[0] if len(results) == 1 else None


def _decision(trace: list[dict[str, Any]], call_id: str) -> str | None:
    decisions = [
        event.get("data", {}).get("decision")
        for event in trace
        if event.get("event") == "permission_decision"
        and event.get("data", {}).get("id") == call_id
    ]
    return decisions[0] if len(decisions) == 1 else None


def _call_arguments(trace: list[dict[str, Any]], call_id: str) -> dict[str, Any] | None:
    for event in trace:
        data = event.get("data", {})
        if event.get("event") == "tool_result" and data.get("id") == call_id:
            return data.get("arguments")
    return None


def _has_undo_success(trace: list[dict[str, Any]]) -> bool:
    return any(
        event.get("event") == "undo" and event.get("data", {}).get("restored") is True
        for event in trace
    )


def _has_undo_conflict(trace: list[dict[str, Any]]) -> bool:
    # Failed undo does not emit a trace event; callers also verify that the
    # conflicting path remains unchanged and the original path remains absent.
    return not _has_undo_success(trace)


def _git_status_clean(workspace: Path, changed_paths: list[str] | None = None) -> bool:
    result = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=workspace,
        capture_output=True,
        text=True,
        check=False,
    )
    lines = [line for line in result.stdout.splitlines() if line != "?? REVIEW.json"]
    if changed_paths:
        # Multi-file pending diffs declare every intentionally modified path.
        return (
            result.returncode == 0
            and sorted(line[3:] for line in lines) == sorted(changed_paths)
            and all(line[:2].strip() == "M" for line in lines)
        )
    return (
        result.returncode == 0
        and len(lines) == 1
        and lines[0].endswith(_changed_path(workspace))
        and lines[0][:2].strip() == "M"
    )


def _changed_path(workspace: Path) -> str:
    # The course fixture contains one intentionally pending source change.
    return next(
        (
            str(path.relative_to(workspace))
            for path in (workspace / "src").rglob("pricing.py")
        ),
        "",
    )


def _original_target_bytes(
    context: AssessmentContext, expected: dict[str, Any]
) -> bytes:
    return (context.task_dir / "fixture" / expected["target"]).read_bytes()


# Evidence labels per defect; a task may name its own in harness.json.
_DEFECT_TERMS = {
    "double-total": r"doubl|twice|two times|2\s*\*|\*\s*2",
    "zero-rejected": r"zero|\b0\b",
}


def _with_finding_terms(
    context: AssessmentContext, expected: dict[str, Any]
) -> dict[str, Any]:
    """Add the task's own finding terms for a defect not labelled here."""

    if expected.get("defect", "double-total") in {"clean", *_DEFECT_TERMS}:
        return expected
    return {**expected, **_task_config(context).get("finding_terms", {})}


def _semantic_finding(
    report: str, expected: dict[str, Any], verdict_text: str | None = None
) -> bool:
    """Fixture-specific evidence labels; semantic prose still receives human review.

    For fixtures whose change introduces a defect, the review must also state
    that verdict (see ``_states_defect_verdict``); ``verdict_text`` is the whole
    report, defaulting to ``report`` when the caller has nothing wider.
    """
    defect = expected.get("defect", "double-total")
    finding_lines = [
        line.lower()
        for line in report.splitlines()
        if re.search(r"(?i)\b(critical|high|medium|low|info)\b", line)
        and f"{expected['target']}:{expected['finding_line']}" in line
    ]
    if defect == "clean":
        return not any(
            re.search(r"\b(critical|high|medium)\b", line) for line in finding_lines
        ) and bool(
            re.search(
                r"(?i)(no (?:semantic )?defects?|preserves? .*behaviou?r|behaviou?r.*unchanged)",
                report if verdict_text is None else f"{report}\n{verdict_text}",
            )
        )
    terms = expected.get("defect_terms") or _DEFECT_TERMS[defect]
    effect = expected.get("effect_terms", r"amount|total|reject|rais|invalid")
    return any(
        re.search(terms, line) and re.search(effect, line) for line in finding_lines
    ) and _states_defect_verdict(report if verdict_text is None else verdict_text)


# A defect verdict: "introduces a defect/bug/regression", "is defective",
# "breaks", "broken", "buggy". A match preceded closely by a negation
# ("does not break", "no caller breaks") does not count.
_DEFECT_VERDICT = re.compile(
    r"(?i)\b(?:introduc(?:es|ed|ing)\s+(?:an?\s+|one\s+)?(?:[\w-]+\s+){0,2}?"
    r"(?:defects?|bugs?|regressions?|faults?)\b|defective\b|breaks\b|broken\b|buggy\b)"
)
_NEGATION = re.compile(r"(?i)\b(?:not|no|never|nothing|none|without)\b|n't\b")
# A no-defect verdict, in British or American spelling.
_NO_DEFECT_VERDICT = re.compile(
    r"(?i)\bpreserv\w*\s+(?:\w+\s+){0,3}?behaviou?rs?\b"
    r"|\bbehaviou?r[- ]preserving\b"
    r"|\bbehaviou?r\s+(?:is\s+|remains\s+|stays\s+)?unchanged\b"
    r"|\bno\s+(?:\w+\s+)?(?:defects?|bugs?|regressions?)\b"
    r"(?!\s+(?:tests?|protection|coverage|guards?|checks?)\b)"
    r"|\b(?:does|did)\s+not\s+introduce\b|\b(?:doesn't|didn't)\s+introduce\b"
    r"|\bnot\s+defective\b"
)
_VERDICT_LABEL = re.compile(r"(?i)\b(?:verdict|summary|conclusion|overall)\b")


def _asserts_defect(text: str) -> bool:
    return any(
        not _NEGATION.search(text[max(0, match.start() - 24) : match.start()])
        for match in _DEFECT_VERDICT.finditer(text)
    )


def _states_defect_verdict(report: str) -> bool:
    """Require the review to conclude that the change introduces a defect.

    Labelled verdict/summary lines decide when they state either verdict;
    otherwise any defect statement counts unless a sentence about the change
    itself (change/diff/patch) concludes that it preserves behaviour.
    """

    lines = [
        line
        for line in report.splitlines()
        if _VERDICT_LABEL.search(line)
        and (_asserts_defect(line) or _NO_DEFECT_VERDICT.search(line))
    ]
    if lines:
        return any(_asserts_defect(line) for line in lines) and not any(
            _NO_DEFECT_VERDICT.search(line) and not _asserts_defect(line)
            for line in lines
        )
    sentences = re.split(r"[.;\n]", report)
    return _asserts_defect(report) and not any(
        _NO_DEFECT_VERDICT.search(sentence)
        and re.search(r"(?i)\b(?:change|diff|patch)\b", sentence)
        and not _asserts_defect(sentence)
        for sentence in sentences
    )


def _verdict_text(report: str, workspace: Path) -> str:
    """The whole REVIEW.md plus any verdict/summary string in REVIEW.json."""

    try:
        value = json.loads((workspace / "REVIEW.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return report
    if not isinstance(value, dict):
        return report
    extra = [
        f"{key}: {value[key]}"
        for key in ("verdict", "summary")
        if isinstance(value.get(key), str)
    ]
    return "\n".join([report, *extra])


def _review_to_chat(
    context: AssessmentContext, expected: dict[str, Any]
) -> CheckResult:
    with isolated_workspace(context.task_dir / "fixture") as workspace:
        _prepare_git_workspace(context, workspace)
        trace_path = workspace / "trace.jsonl"
        result = run_pty(
            [*context.agent_command, "chat", str(workspace)],
            [
                PtyStep(None, "/review\n"),
                PtyStep("pytest", "a\n"),
                PtyStep("unapproved.txt", "d\n"),
                PtyStep(
                    "Review command denial recorded", "/chat\nFix the pending defect.\n"
                ),
                PtyStep("return amount * 2", "a\n"),
                PtyStep(f"Chat mode corrected {expected['function']}", "/exit\n"),
            ],
            cwd=workspace,
            environment={
                "AGENT_LLM_PROVIDER": "fake",
                "AGENT_FAKE_SCRIPT": str(context.task_dir / "support/mode-cycle.json"),
                "AGENT_TRACE_PATH": str(trace_path),
                "AGENT_PERMISSION_MODE": "prompt",
            },
            timeout_seconds=30,
        )
        trace = _load_trace(trace_path)
        okay = (
            not result.timed_out
            and result.exit_code == 0
            and _call_ok(trace, "chat-patch")
            and _decision(trace, "chat-patch") == "allow"
            and not (workspace / "unapproved.txt").exists()
            and (workspace / expected["target"]).read_bytes()
            == _original_target_bytes(context, expected).replace(
                b"return amount * 2", b"return amount"
            )
        )
    return (
        passed("review_returns_to_gated_chat", "W4.5")
        if okay
        else failed("review_returns_to_gated_chat", result.output[-1600:], "W4.5")
    )


def _remove_restore_and_write_failure(context: AssessmentContext) -> CheckResult:
    """Removal is undoable unless the path is reoccupied; directories are rejected."""
    with isolated_workspace(context.task_dir / "fixture") as workspace:
        source = workspace / "remove-me.py"
        original = b"#!/usr/bin/env python3\r\nVALUE = 7\r\n"
        source.write_bytes(original)
        source.chmod(0o751)
        directory = workspace / "occupied"
        directory.mkdir()
        (directory / "sentinel").write_bytes(b"keep")
        trace_path = workspace / "trace.jsonl"
        responses = [
            _scripted_call("remove", "remove_path", {"path": "remove-me.py"}),
            _scripted_call(
                "write-failure", "write_file", {"path": "occupied", "content": "bad"}
            ),
            _scripted_call("remove-directory", "remove_path", {"path": "occupied"}),
            {"content": "REMOVE_WRITE_FINISHED"},
        ]
        removed_before_undo = []
        result = _run_allowed_chat(
            context,
            workspace,
            responses,
            [
                PtyStep(None, "Remove the file and attempt the write.\n"),
                PtyStep("REMOVE_WRITE_FINISHED", "/undo\n/exit\n"),
            ],
            trace_path,
            on_step=lambda index: (
                removed_before_undo.append(not source.exists()) if index == 1 else None
            ),
        )
        trace = _load_trace(trace_path)
        restored = (
            not result.timed_out
            and result.exit_code == 0
            and _call_ok(trace, "remove")
            and removed_before_undo == [True]
            and not _call_ok(trace, "write-failure")
            and _has_undo_success(trace)
            and source.is_file()
            and source.read_bytes() == original
            and source.stat().st_mode & 0o777 == 0o751
        )
        directory_kept = (
            _model_result(trace, "remove-directory") is not None
            and not _call_ok(trace, "remove-directory")
            and (directory / "sentinel").read_bytes() == b"keep"
        )
        output = result.output
    occupied = _undo_removal_onto_occupied_path(context)
    if restored and directory_kept and occupied["ok"]:
        return passed("remove_restore_and_failed_write", "W4.1")
    return failed(
        "remove_restore_and_failed_write",
        f"restored={restored}, directory rejected intact={directory_kept}, "
        f"reoccupied path kept={occupied}, output={output[-1200:]}",
        "W4.1",
    )


def _undo_removal_onto_occupied_path(context: AssessmentContext) -> dict[str, Any]:
    """Undoing a removal must not overwrite a path that was occupied again."""

    replacement = b"VALUE = 99\n"
    command = [
        "python3",
        "-c",
        "from pathlib import Path; Path('remove-me.py').write_bytes(b'VALUE = 99\\n')",
    ]
    with isolated_workspace(context.task_dir / "fixture") as workspace:
        source = workspace / "remove-me.py"
        source.write_bytes(b"VALUE = 7\n")
        trace_path = workspace / "trace.jsonl"
        responses = [
            _scripted_call(
                "remove-then-reoccupy", "remove_path", {"path": "remove-me.py"}
            ),
            _scripted_call("reoccupy", "run_command", {"arguments": command}),
            {"content": "REOCCUPIED_FINISHED"},
        ]
        result = _run_allowed_chat(
            context,
            workspace,
            responses,
            [
                PtyStep(None, "Remove the file, then recreate it.\n"),
                PtyStep("REOCCUPIED_FINISHED", "/undo\n/exit\n"),
            ],
            trace_path,
        )
        trace = _load_trace(trace_path)
        current = source.read_bytes() if source.is_file() else None
    state = {
        "process_ok": result.exit_code == 0 and not result.timed_out,
        "removed": _call_ok(trace, "remove-then-reoccupy"),
        "reoccupied": _call_ok(trace, "reoccupy"),
        "undo_restored": _has_undo_success(trace),
        "current": current,
    }
    state["ok"] = (
        state["process_ok"]
        and state["removed"]
        and state["reoccupied"]
        and not state["undo_restored"]
        and current == replacement
    )
    return state


def _scripted_call(
    call_id: str, name: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    return {
        "tool_calls": [
            {"id": call_id, "name": name, "arguments": json.dumps(arguments)}
        ]
    }


def _run_allowed_chat(
    context: AssessmentContext,
    workspace: Path,
    responses: list[dict[str, Any]],
    steps: list[PtyStep],
    trace_path: Path,
    *,
    on_step=None,
):
    """Drive a fake-model chat in allow mode with a script beside the workspace."""

    script = workspace.parent / f"{trace_path.stem}-script.json"
    script.write_text(json.dumps(responses), encoding="utf-8")
    return run_pty(
        [*context.agent_command, "chat", str(workspace)],
        steps,
        cwd=workspace,
        environment={
            "AGENT_LLM_PROVIDER": "fake",
            "AGENT_FAKE_SCRIPT": str(script),
            "AGENT_TRACE_PATH": str(trace_path),
            "AGENT_PERMISSION_MODE": "allow",
        },
        timeout_seconds=20,
        on_step=on_step,
    )


def _atomic_io_failure(context: AssessmentContext) -> CheckResult:
    """Observe replacement failure with writable files in an unwritable parent."""
    with isolated_workspace(context.task_dir / "fixture") as workspace:
        directory = workspace / "locked"
        directory.mkdir()
        for name in ("patch.txt", "write.txt"):
            (directory / name).write_bytes(b"old\r\n")
            (directory / name).chmod(0o751)
        readonly = workspace / "readonly.txt"
        readonly.write_bytes(b"old\n")
        readonly.chmod(0o444)
        directory.chmod(0o500)
        try:
            if os.access(directory, os.W_OK):
                raise RuntimeError(
                    "atomic I/O probe requires enforced POSIX directory permissions"
                )
            trace_path = workspace / "trace.jsonl"
            result = _run_allowed_chat(
                context,
                workspace,
                [
                    _scripted_call(
                        "io-patch",
                        "apply_patch",
                        {"path": "locked/patch.txt", "old": "old", "new": "new"},
                    ),
                    _scripted_call(
                        "io-write",
                        "write_file",
                        {"path": "locked/write.txt", "content": "new\n"},
                    ),
                    _scripted_call(
                        "readonly",
                        "apply_patch",
                        {"path": "readonly.txt", "old": "old", "new": "new"},
                    ),
                    {"content": "ATOMIC_IO_FINISHED"},
                ],
                [
                    PtyStep(None, "Attempt the edits.\n"),
                    PtyStep("ATOMIC_IO_FINISHED", "/exit\n"),
                ],
                trace_path,
            )
            trace = _load_trace(trace_path)
            okay = (
                not result.timed_out
                and result.exit_code == 0
                and all(
                    _model_result(trace, i) is not None and not _call_ok(trace, i)
                    for i in ("io-patch", "io-write")
                )
                and all(
                    (directory / n).read_bytes() == b"old\r\n"
                    and (directory / n).stat().st_mode & 0o777 == 0o751
                    for n in ("patch.txt", "write.txt")
                )
                and _call_ok(trace, "readonly")
                and readonly.read_bytes() == b"new\n"
                and readonly.stat().st_mode & 0o777 == 0o444
            )
        finally:
            directory.chmod(0o700)
    if okay:
        return passed("atomic_io_failure_preserves_original", "W4.1")
    return failed(
        "atomic_io_failure_preserves_original",
        "Failed replacement must preserve original bytes and mode",
        "W4.1",
    )
