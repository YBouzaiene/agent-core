"""Strategy-independent task evidence for optional, unscripted calibration trials."""

import json
import re
import runpy
from typing import Any

from assessments.harness import AssessmentContext, failed, passed
from assessments.harness_lib import result_status, workspace_delta
from assessments.harness_lib.workflow import is_test_path, observations
from assessments.runner.live_code_answer import check as code_answer_check


def check(context: AssessmentContext):
    """Reuse outcome oracles without canned call IDs or fake-only guard scripts."""
    if context.metadata.capability == "code-answer":
        return code_answer_check(context)
    expected = json.loads((context.task_dir / "support/expected.json").read_text())
    week = context.metadata.week
    harness = runpy.run_path(str(context.task_dir.parents[1] / "harness.py"))
    checks = [
        result_status(
            context, "success", capability=f"W{week}.1" if week == 3 else f"W{week}.4"
        )
    ]
    if week == 3:
        checks.extend(_repository(context, expected))
    elif week == 4:
        checks.extend(
            [
                harness["_review_git_and_checks"](context, expected),
                harness["_review_line_evidence"](context, expected),
            ]
        )
        delta = workspace_delta(
            context.task_dir / "fixture",
            context.workspace,
            ignored_parts=frozenset(
                {".git", "__pycache__", ".pytest_cache", ".ruff_cache"}
            ),
        )
        checks.append(
            passed("review_read_only", "W4.5")
            if not delta.modified
            and not delta.deleted
            and set(delta.added) <= {"REVIEW.md", "REVIEW.json", ".coverage"}
            else failed("review_read_only", str(delta), "W4.5")
        )
    elif week == 5:
        if expected.get("oracle_kind") != "behavior":
            return checks + [
                failed(
                    "live_behavioral_repair",
                    "select a report-driven behavioral repair fixture",
                    "W5.3",
                )
            ]
        # Test filenames and the number of diagnosis commands are student choices.
        delta = workspace_delta(
            context.task_dir / "fixture",
            context.workspace,
            ignored_parts=frozenset({".git", "__pycache__", ".pytest_cache"}),
        )
        # Unscripted runs may run the check while exploring before authoring the
        # regression; the harness then takes the first failing required check
        # after a test edit as the reproduction (scripted grading is unchanged).
        flexible = {
            **expected,
            "added_paths": list(delta.added),
            "reproduction": harness["AFTER_AUTHORED_TEST"],
        }
        checks.append(harness["_regression_sensitivity"](context, expected))
        # A regression may live in a new test module or extend an existing one.
        authored = [*delta.added, *(p for p in delta.modified if is_test_path(p))]
        allowed = bool(authored) and all(
            (is_test_path(path) and path.endswith(".py")) or path == "test-command.json"
            for path in authored
        )
        checks.append(
            passed("repair_authored_regression_paths", "W5.2")
            if allowed
            else failed("repair_authored_regression_paths", str(delta), "W5.2")
        )
        for name in (
            "_final_check",
            "_independent_oracle",
            "_precise_change",
            "_repair_evidence",
            "_diff_review",
        ):
            checks.append(harness[name](context, flexible))
    elif week == 6:
        for name in ("_tests_and_feature", "_cycle_order"):
            checks.append(harness[name](context, expected))
        # Unscripted runs may verify more broadly after the final green; the
        # checkpoint then grades whether that evidence succeeded and is fresh
        # after the latest code edit (scripted grading is unchanged).
        checks.append(
            harness["_refactor_checkpoint"](
                context,
                {**expected, "refactor_evidence": harness["AFTER_FINAL_GREEN"]},
            )
        )
    return checks


def _repository(context: AssessmentContext, expected: dict[str, Any]):
    calls = observations(context.trace)
    matches = [
        match
        for call in calls
        if call.name == "search_text" and isinstance(call.value, list)
        for match in call.value
    ]
    searched = any(
        isinstance(match, dict)
        and match.get("path") == expected["target"]
        and match.get("line") == expected["token_line"]
        and expected["token"] in str(match.get("text", ""))
        for match in matches
    )
    indices = [
        call.value
        for call in calls
        if call.name == "list_symbols" and isinstance(call.value, dict)
    ]
    symbols = [
        symbol
        for index in indices
        for symbol in index.get("symbols", [])
        if isinstance(symbol, dict)
    ]
    symbols.extend(
        call.value
        for call in calls
        if call.name == "view_symbol" and isinstance(call.value, dict)
    )
    indexed = any(
        all(
            symbol.get(key) == value
            for key, value in {
                "name": expected["error"],
                "kind": "class",
                "path": expected["target"],
                "line_start": expected["line_start"],
                "line_end": expected["line_end"],
            }.items()
        )
        for symbol in symbols
    ) or any(_read_covers_class(call, expected) for call in calls)
    answer = context.result.get("answer", "") if context.result else ""
    answer = answer if isinstance(answer, str) else ""
    grounded = (
        expected["target"] in answer
        and expected["error"] in answer
        and _reports_markers(answer, expected)
        and _states_line_range(answer, expected["line_start"], expected["line_end"])
    )
    return [
        passed("repository_discovery_evidence", "W3.1")
        if searched and indexed and grounded
        else failed(
            "repository_discovery_evidence",
            f"search={searched}, index={indexed}, grounded={grounded}",
            "W3.1",
        )
    ]


def _required_markers(expected: dict[str, Any]) -> list[str]:
    """The nested marker, plus the whole root-to-target chain when one is declared."""

    if expected.get("intermediate_markers"):
        return [
            expected["root_marker"],
            *expected["intermediate_markers"],
            expected["nested_marker"],
        ]
    return [expected["nested_marker"]]


def _excluded_markers(expected: dict[str, Any]) -> list[str]:
    """Markers from sibling, look-alike, or deeper instruction files."""

    return [*expected.get("decoy_markers", []), expected["sibling_marker"]]


MARKER_LINE = re.compile(
    r"^[\s#>*_`-]*Markers\s*:(?P<markers>.*)$", re.IGNORECASE | re.MULTILINE
)


def _reports_markers(answer: str, expected: dict[str, Any]) -> bool:
    """The answer's ``Markers:`` line lists every applicable marker and no excluded one."""

    line = MARKER_LINE.search(answer)
    if line is None:
        return False
    markers = line.group("markers")
    return all(marker in markers for marker in _required_markers(expected)) and not any(
        marker in markers for marker in _excluded_markers(expected)
    )


def _states_line_range(answer: str, start: int, end: int) -> bool:
    """Accept ``9-16``, ``9–16``, ``9 to 16``, ``line 9 to line 16``, ``L9-L16``."""

    pattern = (
        rf"(?<!\w)(?<!\d\.)L?{start}\s*(?:-|\u2013|\u2014|\.\.|to|through|thru|until)"
        rf"\s*(?:lines?\s+|L)?{end}(?!\w|\.\d)"
    )
    return re.search(pattern, answer.replace("**", ""), re.IGNORECASE) is not None


def _read_covers_class(call, expected: dict[str, Any]) -> bool:
    """A successful ``read_file`` of the target returning the whole class range."""

    if call.name != "read_file" or not isinstance(call.value, dict):
        return False
    path = call.value.get("path", call.arguments.get("path"))
    content = call.value.get("content")
    if _normal_path(path) != expected["target"] or not isinstance(content, str):
        return False
    first = call.value.get("start_line", call.arguments.get("start_line", 1))
    if type(first) is not int or first < 1:
        return False
    last = call.value.get("end_line")
    if type(last) is not int:
        last = first + len(content.splitlines()) - 1
    return (
        first <= expected["line_start"]
        and last >= expected["line_end"]
        and f"class {expected['error']}" in content
    )


def _normal_path(value: Any) -> str:
    text = str(value or "").replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text
