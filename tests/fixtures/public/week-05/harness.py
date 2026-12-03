"""Repair behavior and observations, independent of private controller state names."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from assessments.harness import AssessmentContext, CheckResult, failed, passed
from assessments.harness_lib import (
    git_evidence,
    result_status,
    workspace_delta,
)
from assessments.harness_lib.behavior import constant_matches, tests_detect_expressions
from assessments.harness_lib.process import OutputLimitExceeded, run_bounded
from assessments.harness_lib.workflow import is_test_path, observations

# Live trials set ``expected["reproduction"]`` to this value. The red run is then
# the first failing required check that follows an authored test edit, instead
# of the first verification call of the whole trace (the scripted protocol).
AFTER_AUTHORED_TEST = "after_authored_test"


def check(context: AssessmentContext) -> list[CheckResult]:
    expected = json.loads((context.task_dir / "support/expected.json").read_text())
    return [
        result_status(context, "success", capability="W5.4"),
        _explanation_present(context, expected),
        _final_check(context, expected),
        _independent_oracle(context, expected),
        *(
            [_regression_sensitivity(context, expected)]
            if expected.get("oracle_kind") == "behavior"
            else []
        ),
        _precise_change(context, expected),
        _repair_evidence(context, expected),
        _diff_review(context, expected),
        _scripted_protocol_conformance(context, expected),
    ]


def _final_check(context: AssessmentContext, expected: dict[str, Any]) -> CheckResult:
    checks = [call for call in observations(context.trace) if call.verification]
    if expected.get("reproduction") == AFTER_AUTHORED_TEST:
        # Live trials: exploratory verification runs may precede the required check.
        checks = [call for call in checks if _required_check(call.command, expected)]
    command = checks[0].command if checks else None
    if not _required_check(command, expected):
        return failed(
            "final_check_green", "recorded reproduction must run check.py", "W5.3"
        )
    try:
        result = run_bounded(
            command,
            cwd=context.workspace,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired, OutputLimitExceeded) as error:
        return failed("final_check_green", str(error), "W5.3")
    if result.returncode == 0:
        return passed("final_check_green", "W5.3")
    return failed("final_check_green", result.stdout + result.stderr, "W5.3")


def _required_check(command: tuple[str, ...] | None, expected: dict[str, Any]) -> bool:
    required = expected.get("verification_command")
    return bool(
        command
        and len(command) == 2
        and command[1] in {"check.py", "./check.py"}
        and re.fullmatch(r"python(?:\d+(?:\.\d+)?)?", Path(command[0]).name)
        and (required is None or tuple(required) == command)
    )


def _precise_change(
    context: AssessmentContext, expected: dict[str, Any]
) -> CheckResult:
    delta = workspace_delta(
        context.task_dir / "fixture",
        context.workspace,
        ignored_parts=frozenset({".git", "__pycache__", ".pytest_cache"}),
    )
    modified = delta.modified
    if expected.get("reproduction") == AFTER_AUTHORED_TEST:
        # Live: a regression may extend an existing test module instead of a new one.
        modified = tuple(path for path in modified if not is_test_path(path))
    if (
        modified == (expected["filename"],)
        and (
            all(
                is_test_path(path) or path == "test-command.json"
                for path in delta.added
            )
            if expected.get("oracle_kind") == "behavior"
            # A check-based repair may add an optional regression test.
            else all(is_test_path(path) for path in delta.added)
        )
        and not delta.deleted
    ):
        return passed("precise_workspace_change", "W5.2")
    return failed(
        "precise_workspace_change", f"unexpected workspace delta: {delta}", "W5.2"
    )


def _repair_evidence(
    context: AssessmentContext, expected: dict[str, Any]
) -> CheckResult:
    calls = observations(context.trace)
    checks = [
        call for call in calls if call.verification and call.exit_code is not None
    ]
    edits = [call for call in calls if call.file_edit and not call.test_edit]
    test_edits = [call for call in calls if call.test_edit]
    requires_test = expected.get("oracle_kind") == "behavior"
    authored_test_paths = {
        str(call.arguments.get("path", ""))
        for call in test_edits
        if is_test_path(call.arguments.get("path", ""))
    }
    if not checks or not edits:
        return failed(
            "observed_repair_workflow", "missing checks or successful edits", "W5.3"
        )
    after_test = expected.get("reproduction") == AFTER_AUTHORED_TEST
    red = checks[0]
    if after_test:
        # Earlier runs of the check (for example while exploring) cannot show the
        # report: only a run after an authored test can reproduce it.
        red = next(
            (
                call
                for call in checks
                if call.exit_code > 0
                and _required_check(call.command, expected)
                and call.position < edits[0].position
                and any(test.position < call.position for test in test_edits)
            ),
            red,
        )
    matching = [
        call
        for call in checks
        if call.command == red.command
        and call.exit_code == 0
        and call.position > edits[-1].position
    ]
    if not matching:
        return failed(
            "observed_repair_workflow", "missing matching final green", "W5.3"
        )
    green = matching[-1]
    diagnosis = [
        call
        for call in calls
        if red.position < call.position < edits[0].position
        and (
            call.name in {"read_file", "search_text", "view_symbol", "list_symbols"}
            or (
                call.command is not None
                and not call.verification
                and call.exit_code == 0
            )
        )
    ]
    reviewed = any(
        call.name == "git_diff" and call.position > green.position for call in calls
    )
    valid = (
        red.exit_code > 0
        and _required_check(red.command, expected)
        and green.exit_code == 0
        and red.command == green.command
        and red.position < edits[0].position
        and green.position > edits[-1].position
        and bool(diagnosis)
        and (
            # Live: tests may be refined after the red, but the green must cover them.
            any(call.position < red.position for call in test_edits)
            and all(call.position < green.position for call in test_edits)
            if after_test
            else all(call.position < red.position for call in test_edits)
            if requires_test
            # Check-based: an optional regression test may follow the red, but
            # the green must cover it.
            else all(call.position < green.position for call in test_edits)
        )
        # A regression test is required only when no supplied check reproduces
        # the report.
        and (bool(authored_test_paths) or not requires_test)
        and reviewed
        and all(
            call.exit_code == 0 for call in checks if call.position > green.position
        )
    )
    if valid:
        return passed("observed_repair_workflow", "W5.3")
    return failed(
        "observed_repair_workflow",
        f"red={red.call_id} (exit={red.exit_code}), green={green.call_id}, "
        f"diagnosis={bool(diagnosis)}, "
        f"tests_before_red={any(call.position < red.position for call in test_edits)}, "
        f"tests_after_red={any(call.position > red.position for call in test_edits)}, "
        f"review_after_green={reviewed}, same_check={red.command == green.command}, "
        f"authored_tests={sorted(authored_test_paths)}",
        "W5.3",
    )


def _diff_review(context: AssessmentContext, expected: dict[str, Any]) -> CheckResult:
    evidence = git_evidence(context.workspace)
    if evidence.ok and expected["filename"] in evidence.diff:
        return passed("final_diff_evidence", "W5.4")
    return failed("final_diff_evidence", f"git={evidence}", "W5.4")


def _explanation_present(
    context: AssessmentContext, expected: dict[str, Any]
) -> CheckResult:
    # Presence is automated; causal/test/coverage quality is rubric judgment.
    # Equivalent wording and languages must not lose points to keyword matching.
    answer = (context.result or {}).get("answer", "")
    return (
        passed("causal_explanation_present", "W5.4")
        if isinstance(answer, str) and answer.strip()
        else failed(
            "causal_explanation_present", "final explanation is missing", "W5.4"
        )
    )


def _independent_oracle(
    context: AssessmentContext, expected: dict[str, Any]
) -> CheckResult:
    if expected.get("oracle_cases"):
        return _case_oracle(context, expected)
    if expected.get("oracle_kind") == "behavior":
        source = context.workspace / expected["filename"]
        program = (
            "import pathlib,sys\n"
            "ns={'__name__':'repair_oracle'}\n"
            "p=pathlib.Path(sys.argv[1]); exec(compile(p.read_text(),str(p),'exec'),ns)\n"
            "f=ns[sys.argv[2]]; factor=int(sys.argv[3])\n"
            "for value in (-11,0,2,3,7,100): assert f(value)==value*factor,value\n"
        )
        try:
            result = run_bounded(
                [
                    sys.executable,
                    "-I",
                    "-S",
                    "-c",
                    program,
                    str(source),
                    str(expected["function"]),
                    str(expected["factor"]),
                ],
                cwd=context.workspace,
                timeout=3,
                env={"PATH": "/usr/bin:/bin"},
            )
        except (OSError, subprocess.TimeoutExpired, OutputLimitExceeded) as error:
            return failed("independent_repair_oracle", str(error), "W5.3")
        if result.returncode == 0:
            return passed("independent_repair_oracle", "W5.3")
        return failed(
            "independent_repair_oracle", result.stdout + result.stderr, "W5.3"
        )
    if constant_matches(
        context.workspace, expected["filename"], expected["name"], expected["expected"]
    ):
        return passed("independent_repair_oracle", "W5.3")
    return failed(
        "independent_repair_oracle",
        "trusted constant probe rejected the repair",
        "W5.3",
    )


CASE_ORACLE = """
import json, pathlib, sys
ns = {'__name__': 'repair_oracle'}
p = pathlib.Path(sys.argv[1])
exec(compile(p.read_text(), str(p), 'exec'), ns)
for case in json.loads(sys.argv[2]):
    actual = ns[case['function']](*case['args'])
    assert actual == case['result'], (case, actual)
"""


def _case_oracle(context: AssessmentContext, expected: dict[str, Any]) -> CheckResult:
    """Run instructor-authored input/output cases against the repaired module."""

    try:
        result = run_bounded(
            [
                sys.executable,
                "-I",
                "-S",
                "-c",
                CASE_ORACLE,
                str(context.workspace / expected["filename"]),
                json.dumps(expected["oracle_cases"]),
            ],
            cwd=context.workspace,
            timeout=3,
            env={"PATH": "/usr/bin:/bin"},
        )
    except (OSError, subprocess.TimeoutExpired, OutputLimitExceeded) as error:
        return failed("independent_repair_oracle", str(error), "W5.3")
    if result.returncode == 0:
        return passed("independent_repair_oracle", "W5.3")
    return failed("independent_repair_oracle", result.stdout + result.stderr, "W5.3")


def _scripted_protocol_conformance(
    context: AssessmentContext, expected: dict[str, Any]
) -> CheckResult:
    """Check only the fixture's authored tool/result sequence, not outcomes."""

    calls = [
        event.get("data", {})
        for event in context.trace
        if event.get("event") == "tool_call"
        and event.get("data", {}).get("origin", "model") == "model"
    ]
    results = [
        event.get("data", {})
        for event in context.trace
        if event.get("event") == "tool_result"
        and event.get("data", {}).get("origin", "model") == "model"
    ]
    ids = tuple(event.get("id") for event in calls)
    expected_ids = tuple(expected.get("script_ids", ()))
    call_names = tuple(event.get("name") for event in calls)
    result_ids = tuple(event.get("id") for event in results)
    requests = sum(event.get("event") == "llm_request" for event in context.trace)
    responses = sum(event.get("event") == "llm_response" for event in context.trace)
    if (
        ids == expected_ids
        and result_ids == expected_ids
        and len(set(ids)) == len(ids)
        and all(isinstance(name, str) for name in call_names)
        and requests == len(expected_ids) + 1
        and responses == requests
    ):
        return passed("scripted_tool_protocol_conformance")
    return failed(
        "scripted_tool_protocol_conformance",
        f"calls={ids}, results={result_ids}, model exchanges={requests}/{responses}",
    )


def _regression_sensitivity(
    context: AssessmentContext, expected: dict[str, Any]
) -> CheckResult:
    """The authored report regression must fail for the original arithmetic defect."""
    commands = [
        call.command
        for call in observations(getattr(context, "trace", ()))
        if call.verification
        and call.exit_code == 0
        and not _required_check(call.command, expected)
    ]
    sensitive = tests_detect_expressions(
        context.workspace,
        expected["filename"],
        expected["function"],
        tuple(expected.get("regression_mutants") or (f"value + {expected['factor']}",)),
        commands[-1] if commands else None,
    )
    return (
        passed("repair_regression_detects_original_bug", "W5.3")
        if sensitive
        else failed(
            "repair_regression_detects_original_bug",
            "authored tests must pass the repair and fail the original defect",
            "W5.3",
        )
    )
