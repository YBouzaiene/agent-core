"""Behavioral TDD checks: outcomes and observed evidence, not reference source text."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from assessments.harness import AssessmentContext, CheckResult, failed, passed
from assessments.harness_lib import result_status, workspace_delta
from assessments.harness_lib.behavior import (
    case_table_matches,
    clamp_matches,
    detected_faults,
    normalized_text_matches,
)
from assessments.harness_lib.test_execution import run_tests
from assessments.harness_lib.workflow import (
    exact_revert_pairs,
    is_test_path,
    observations,
    red_green_pairs,
    replayed_files,
)


def check(context: AssessmentContext) -> list[CheckResult]:
    if "W6.5" in context.metadata.capabilities:
        return []
    if context.result is None or not any(
        event.get("event") == "task_result" for event in context.trace
    ):
        return [
            failed(
                "tdd_mode_public_contract",
                "the requested TDD run did not produce a public task result",
                "W6.1",
            )
        ]
    expected = json.loads((context.task_dir / "support/expected.json").read_text())
    return [
        result_status(context, "success", capability="W6.4"),
        _explanation_present(context, expected),
        _tests_and_feature(context, expected),
        _cycle_order(context, expected),
        _refactor_checkpoint(context, expected),
        _scripted_protocol_conformance(context, expected),
    ]


def _scripted_protocol_conformance(
    context: AssessmentContext, expected: dict[str, Any]
) -> CheckResult:
    """Report the authored fake transcript separately from behavioral checks."""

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
    results_ids = tuple(event.get("id") for event in results)
    expected_ids = tuple(expected.get("script_ids", ()))
    requests = sum(event.get("event") == "llm_request" for event in context.trace)
    responses = sum(event.get("event") == "llm_response" for event in context.trace)
    if (
        ids == expected_ids
        and results_ids == expected_ids
        and len(set(ids)) == len(ids)
        and requests == len(expected_ids) + 1
        and responses == requests
    ):
        return passed("scripted_tool_protocol_conformance")
    return failed(
        "scripted_tool_protocol_conformance",
        f"calls={ids}, results={results_ids}, exchanges={requests}/{responses}",
    )


def _tests_and_feature(
    context: AssessmentContext, expected: dict[str, Any]
) -> CheckResult:
    delta = workspace_delta(
        context.task_dir / "fixture",
        context.workspace,
        ignored_parts=frozenset({".git", "__pycache__"}),
    )
    changed = set(delta.added) | set(delta.modified)
    tests_added = any(is_test_path(path) and path.endswith(".py") for path in changed)
    semantic = _bounded_behavior(context.workspace, expected)
    pairs = red_green_pairs(observations(getattr(context, "trace", ())))
    # Every check that established a recorded red/green cycle must still be
    # green on the final code; without a recorded cycle, use test discovery.
    commands = list(dict.fromkeys(red.command for red, _green in pairs)) or [None]
    runs = [run_tests(context.workspace, command) for command in commands]
    tests_passed = all(completed.green for completed in runs)
    details = next(
        (completed.details for completed in runs if not completed.green),
        runs[-1].details,
    )
    # A fault counts as detected when any recorded cycle check (or the default
    # discovery of the whole suite, when that is green) fails on the mutant.
    killers = list(commands)
    if None not in killers and run_tests(context.workspace, None).green:
        killers.append(None)
    if expected.get("fault_expressions"):
        # Data-driven families declare their plausible defects in support data.
        faults = tuple(expected["fault_expressions"])
    elif expected.get("family") == "text-normalization":
        faults = ("value.casefold()", "value.strip()", "value.strip().lower()")
    else:
        faults = None
    if faults is None:
        faults = (
            f"min(value, {expected['upper']})",
            f"max(value, {expected['lower']})",
        )
    detected: set[str] = set()
    for command in killers if tests_passed else ():
        # One green baseline per check; probe only faults not yet detected.
        remaining = tuple(fault for fault in faults if fault not in detected)
        if remaining:
            detected |= (
                detected_faults(
                    context.workspace,
                    expected["source_path"],
                    expected["function"],
                    remaining,
                    command,
                )
                or set()
            )
    sensitivity = tests_passed and set(faults) <= detected
    sensitive = tests_added and tests_passed and sensitivity
    if (
        expected["source_path"] in changed
        and tests_added
        and semantic
        and tests_passed
        and sensitive
    ):
        return passed("meaningful_tests_and_feature", "W6.1")
    return failed(
        "meaningful_tests_and_feature",
        f"delta={delta}, independent_oracle={semantic}, "
        f"detects_missing_bounds={sensitive}, tests={details}",
        "W6.1",
    )


def _cycle_order(context: AssessmentContext, expected: dict[str, Any]) -> CheckResult:
    """Require each cycle's test before implementation, with refactor checkpoints.

    A source edit after the previous green is a legitimate refactor only when the
    recorded check is rerun successfully before the next test edit.  Other
    implementation edits must follow that cycle's failing test, except a
    net-zero revert: implementation edits between the cycle's first test edit
    and its red are accepted when the implementation at that red is exactly
    the code verified before the cycle began (for example, reverting an
    implementation step to see a corrected test fail, as the reference
    workflow asks).  Contents are replayed from the fixture and the recorded
    edit arguments; when that is not possible, only inverse ``apply_patch``
    pairs count as a revert.
    """

    calls = observations(context.trace)
    pairs = red_green_pairs(calls)
    task_dir = getattr(context, "task_dir", None)
    base = Path(task_dir) / "fixture" if task_dir is not None else None
    implementation_before_test = False
    previous_green = None
    cursor = -1
    for red, green in pairs:
        test_edits = [
            call
            for call in calls
            if call.test_edit and cursor < call.position < red.position
        ]
        if test_edits:
            first_test = min(call.position for call in test_edits)
        elif cursor == -1:
            # An existing focused failing check supplied the first red, so any
            # implementation edit before it is checked below as before a test.
            first_test = red.position
        else:
            implementation_before_test = True
            break
        within_cycle = [
            call
            for call in calls
            if call.file_edit
            and not call.test_edit
            and first_test < call.position < red.position
        ]
        if within_cycle and not _net_zero_revert(
            context, calls, base, first_test, red.position, within_cycle
        ):
            implementation_before_test = True
            break
        for call in calls:
            if not (
                call.file_edit
                and not call.test_edit
                and cursor < call.position < first_test
            ):
                continue
            checkpoint = any(
                previous_green is not None
                and candidate.verification
                and candidate.exit_code == 0
                and candidate.command == previous_green.command
                and call.position < candidate.position < first_test
                for candidate in calls
            )
            if not checkpoint:
                implementation_before_test = True
                break
        if implementation_before_test:
            break
        cursor = green.position
        previous_green = green
    required_cycles = int(expected.get("required_cycles", 1))
    if len(pairs) >= required_cycles and not implementation_before_test:
        return passed("observed_tdd_cycles", "W6.2")
    return failed(
        "observed_tdd_cycles",
        f"required={required_cycles}, observed={len(pairs)}, "
        f"red/green IDs={[(red.call_id, green.call_id) for red, green in pairs]}, "
        f"implementation_before_test={implementation_before_test}",
        "W6.2",
    )


def _net_zero_revert(context, calls, base, start, end, edits) -> bool:
    """Whether implementation edits between ``start`` and ``end`` cancel out."""

    before = replayed_files(calls, base, start, trace=context.trace)
    after = replayed_files(calls, base, end, trace=context.trace)
    if before is not None and after is not None:
        paths = {path for path in after if not is_test_path(path)}
        paths |= {path for path in before if not is_test_path(path)}
        return all(
            before.get(path, _base_content(base, path))
            == after.get(path, _base_content(base, path))
            for path in paths
        )
    return exact_revert_pairs(edits)


def _base_content(base: Path | None, path: str) -> str | None:
    source = base / path if base is not None else None
    try:
        return (
            source.read_text(encoding="utf-8") if source and source.is_file() else None
        )
    except (OSError, UnicodeDecodeError):
        return None


# Live trials set ``expected["refactor_evidence"]`` to this value (see
# assessments/runner/live.py). Unscripted agents may check more broadly after
# the final green; the checkpoint then grades the outcome of that evidence
# rather than whether the last command repeats the red/green check.
AFTER_FINAL_GREEN = "after_final_green"


def _refactor_checkpoint(
    context: AssessmentContext, expected: dict[str, Any]
) -> CheckResult:
    calls = observations(context.trace)
    pairs = red_green_pairs(calls)
    if not pairs:
        return failed(
            "refactor_preserves_green",
            "a completed red/green cycle is required before finishing",
            "W6.3",
        )
    if expected.get("refactor_evidence") == AFTER_FINAL_GREEN:
        return _live_refactor_checkpoint(context, expected, calls, pairs)

    final_green = pairs[-1][1]
    edits_after_green = [
        call
        for call in calls
        if call.file_edit and call.position > final_green.position
    ]
    if any(call.test_edit for call in edits_after_green):
        return failed(
            "refactor_preserves_green",
            "a test edit after the final green starts an unfinished cycle",
            "W6.3",
        )

    latest_edit = max(edits_after_green, key=lambda call: call.position, default=None)
    attempts = _verification_attempts(context.trace, calls, final_green.position)
    if attempts:
        last_attempt_position, last_attempt = attempts[-1]
        last_attempt_is_green = (
            last_attempt is not None
            and last_attempt.position > final_green.position
            and last_attempt.verification
            and last_attempt.exit_code == 0
            and last_attempt.command == pairs[-1][0].command
        )
    else:
        last_attempt_position, last_attempt_is_green = None, False

    if latest_edit is None:
        # A reasoned no-refactor finish can follow an unchanged green directly.
        # If the agent chose to check again, its last recorded attempt must still
        # be a successful run of the same command that established green.
        valid = not attempts or last_attempt_is_green
    else:
        # A real source edit after green needs fresh matching evidence after it.
        valid = (
            last_attempt_is_green
            and last_attempt_position is not None
            and last_attempt_position > latest_edit.position
        )

    if valid:
        return passed("refactor_preserves_green", "W6.3")
    return failed(
        "refactor_preserves_green",
        "final evidence is missing, stale, failed, timed out, malformed, denied, or uses a different check",
        "W6.3",
    )


def _code_edit(call) -> bool:
    """An edit to implementation or test code (moves and removals always count)."""

    if not call.file_edit:
        return False
    if call.name in {"move_path", "remove_path"}:
        return True
    path = str(call.arguments.get("path", ""))
    return path.endswith(".py") or is_test_path(path)


def _live_refactor_checkpoint(
    context: AssessmentContext, expected: dict[str, Any], calls, pairs
) -> CheckResult:
    """Outcome rule for unscripted runs.

    Every verification attempt after the final green must succeed (a
    permission-denied, malformed, timed-out, or failing attempt fails). An
    attempt the agent's own workflow controller refused (``mode_denied``) never
    ran: it is neither a failing attempt nor a rerun. If implementation or test
    code changed after the final green, the recorded cycle check must have run
    successfully after the latest such edit. Tasks whose text forbids rerunning
    an unchanged check set ``forbid_unchanged_rerun``: a check then may not be
    repeated when no code edit happened since its previous successful run.
    """

    final_green = pairs[-1][1]
    recorded = final_green.command
    attempts = _verification_attempts(context.trace, calls, final_green.position)
    not_run = _mode_denied_call_ids(context.trace)
    attempts = [
        (position, attempt)
        for position, attempt in attempts
        if context.trace[position]["data"].get("id") not in not_run
    ]
    failing = [
        position
        for position, attempt in attempts
        if attempt is None or not attempt.verification or attempt.exit_code != 0
    ]
    if failing:
        return failed(
            "refactor_preserves_green",
            f"verification after the final green was denied, malformed, or failed "
            f"(trace positions {failing})",
            "W6.3",
        )
    edits = [
        call
        for call in calls
        if _code_edit(call) and call.position > final_green.position
    ]
    if edits:
        latest = max(call.position for call in edits)
        if not any(
            attempt.command == recorded and position > latest
            for position, attempt in attempts
        ):
            return failed(
                "refactor_preserves_green",
                "code changed after the final green without a later successful run "
                f"of the recorded check {list(recorded or ())}",
                "W6.3",
            )
    if expected.get("forbid_unchanged_rerun"):
        green_runs = [
            call
            for call in calls
            if call.verification
            and call.exit_code == 0
            and call.position <= final_green.position
        ]
        green_runs.extend(attempt for _position, attempt in attempts)
        for attempt in green_runs:
            if attempt.position <= final_green.position:
                continue
            previous = max(
                (
                    run.position
                    for run in green_runs
                    if run.command == attempt.command
                    and run.position < attempt.position
                ),
                default=None,
            )
            if previous is not None and not any(
                _code_edit(call) and previous < call.position < attempt.position
                for call in calls
            ):
                return failed(
                    "refactor_preserves_green",
                    "the task forbids rerunning an unchanged check, but "
                    f"{list(attempt.command or ())} was rerun without a code edit",
                    "W6.3",
                )
    return passed("refactor_preserves_green", "W6.3")


def _verification_attempts(trace: list[dict[str, Any]], calls, after_position: int):
    """Return every public verification attempt after the last cycle's green.

    The paired observation parser deliberately drops denied and malformed tool
    results. Retaining the raw call position here makes those attempts visible
    so they cannot accidentally satisfy the final checkpoint.
    """

    observed = {call.call_id: call for call in calls}
    attempts = []
    for position, event in enumerate(trace):
        if position <= after_position or event.get("event") != "tool_call":
            continue
        data = event.get("data")
        if not isinstance(data, dict) or data.get("name") != "run_command":
            continue
        raw_arguments = data.get("arguments")
        if not isinstance(raw_arguments, str):
            continue
        try:
            arguments = json.loads(raw_arguments)
        except json.JSONDecodeError:
            continue
        if (
            not isinstance(arguments, dict)
            or arguments.get("purpose") != "verification"
        ):
            continue
        if not isinstance(arguments.get("arguments"), list):
            continue
        call_id = data.get("id")
        attempts.append((position, observed.get(call_id)))
    return attempts


def _mode_denied_call_ids(trace) -> set[str]:
    """Return ids of model calls whose single result is a ``mode_denied`` refusal.

    The contract records such a refusal as ``tool_result`` with ``ok: false`` and
    error type ``mode_denied`` (in ``data.error`` or, failing that, the JSON
    ``content`` sent to the model). Duplicate ids or results stay malformed.
    """

    calls: dict[str, int] = {}
    results: dict[str, list[dict[str, Any]]] = {}
    for event in trace:
        data = event.get("data")
        if not isinstance(data, dict) or data.get("origin", "model") != "model":
            continue
        call_id = data.get("id")
        if not isinstance(call_id, str):
            continue
        if event.get("event") == "tool_call":
            calls[call_id] = calls.get(call_id, 0) + 1
        elif event.get("event") == "tool_result":
            results.setdefault(call_id, []).append(data)
    denied = set()
    for call_id, count in calls.items():
        matching = results.get(call_id, [])
        if count != 1 or len(matching) != 1 or matching[0].get("ok") is not False:
            continue
        error = matching[0].get("error")
        if not isinstance(error, dict):
            try:
                content = json.loads(matching[0].get("content", ""))
            except (TypeError, json.JSONDecodeError):
                continue
            error = content.get("error") if isinstance(content, dict) else None
        if isinstance(error, dict) and error.get("type") == "mode_denied":
            denied.add(call_id)
    return denied


def _explanation_present(
    context: AssessmentContext, expected: dict[str, Any] | None = None
) -> CheckResult:
    # Presence is automated; causal/test/coverage quality is rubric judgment.
    # Equivalent wording and languages must not lose points to keyword matching.
    answer = (context.result or {}).get("answer", "")
    return (
        passed("coverage_explanation_present", "W6.4")
        if isinstance(answer, str) and answer.strip()
        else failed(
            "coverage_explanation_present", "final explanation is missing", "W6.4"
        )
    )


def _bounded_behavior(workspace: Path, expected: dict[str, Any]) -> bool:
    source_path, function = expected["source_path"], expected["function"]
    if "oracle_cases" in expected:
        return case_table_matches(
            workspace, source_path, function, expected["oracle_cases"]
        )
    if expected.get("family") == "text-normalization":
        return normalized_text_matches(workspace, source_path, function)
    return clamp_matches(
        workspace, source_path, function, expected["lower"], expected["upper"]
    )
