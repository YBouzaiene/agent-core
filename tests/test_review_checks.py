"""Review checks: planned commands, real execution, statuses and skipped batches."""

import sys

from agent_framework import review


def test_planned_checks_use_the_agents_interpreter():
    names = [name for name, _ in review.planned_checks()]
    assert names[0] == "pytest" and names[-1] == "ruff"
    assert all(command[0] == sys.executable for _, command in review.planned_checks())
    assert "coverage" in names  # coverage is installed in the dev environment


def test_without_coverage_only_pytest_and_ruff_are_planned(monkeypatch):
    monkeypatch.setattr(review, "coverage_available", lambda: False)
    planned = review.planned_checks()
    assert [name for name, _ in planned] == ["pytest", "ruff"]
    assert planned[0][1][1:] == ["-m", "pytest", "-q"]


def test_prompt_commands_start_with_python():
    assert all(command[0] == "python" for command in review.prompt_commands())


def test_skipped_outcomes_cover_every_check():
    outcomes = review.skipped_outcomes("batch denied")
    assert {o.status for o in outcomes} == {"skipped"}
    assert [o.tool for o in outcomes] == [n for n, _ in review.planned_checks()]


def make_repo(tmp_path, test_body):
    (tmp_path / "pyproject.toml").write_text("[tool.ruff]\nline-length = 100\n")
    (tmp_path / "test_x.py").write_text(test_body)
    return tmp_path


def test_failing_test_is_recorded_as_failed(tmp_path):
    make_repo(tmp_path, "def test_x():\n    value = 1\n    assert value == 2\n")
    by_tool = {o.tool: o for o in review.run_checks(tmp_path)}
    assert by_tool["pytest"].status == "failed" and by_tool["pytest"].exit_code != 0
    assert by_tool["ruff"].status == "passed"


def test_ruff_violation_is_recorded_as_failed(tmp_path):
    make_repo(tmp_path, "import os\n\n\ndef test_x():\n    assert True\n")
    by_tool = {o.tool: o for o in review.run_checks(tmp_path)}
    assert by_tool["ruff"].status == "failed"
    assert by_tool["pytest"].status == "passed"


def test_passing_test_is_recorded_as_passed(tmp_path):
    make_repo(tmp_path, "def test_x():\n    assert 1 == 1\n")
    by_tool = {o.tool: o for o in review.run_checks(tmp_path)}
    assert by_tool["pytest"].status == "passed" and by_tool["pytest"].exit_code == 0


def test_unstartable_command_is_skipped(tmp_path, monkeypatch):
    monkeypatch.setattr(review, "planned_checks", lambda: [("pytest", ["/no/such/python"])])
    outcome = review.run_checks(tmp_path)[0]
    assert outcome.status == "skipped" and "could not run" in outcome.output


def test_format_names_each_check_and_status_on_one_line():
    outcomes = [
        review.CheckOutcome("pytest", "failed", []),
        review.CheckOutcome("ruff", "passed", []),
    ]
    text = review.format_checks(outcomes)
    assert text.splitlines() == ["- pytest: failed", "- ruff: passed"]
    assert "introduces a defect" not in text
