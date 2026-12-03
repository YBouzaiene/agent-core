"""Repair evidence: classification, gates and fingerprints."""

import subprocess

import pytest

from agent_framework import evidence
from agent_framework.evidence import RepairState, fingerprint, is_test_path, meaningful_failure

CHECK = ["python3", "check.py"]
RED = "expected LEVEL=6, observed 3"
PATCH = {"path": "threshold.py"}


def run(
    state,
    code,
    out="",
    *,
    purpose="verification",
    argv=None,
    before="a",
    after="a",
    timed_out=False,
):
    result = {"stdout": out, "stderr": "", "exit_code": code, "timed_out": timed_out}
    arguments = {"arguments": argv or CHECK, "purpose": purpose}
    state.observe("run_command", arguments, result, before, after)


def read(state, name="read_file", fp="a"):
    state.observe(name, {"path": "x"}, {}, fp, fp)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("tests/a.py", True),
        ("pkg/test_a.py", True),
        ("pkg/a_test.py", True),
        ("pkg\\tests\\a.py", True),
        ("threshold.py", False),
        ("src/contest.py", False),
    ],
)
def test_is_test_path(path, expected):
    assert is_test_path(path) is expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (RED, True),
        ("AssertionError: -11", True),
        ("1 failed, 2 passed in 0.1s", True),
        ("FAIL: test_x (t.T)", True),
        ("", False),
        ("ModuleNotFoundError: No module named 'x'\n1 failed", False),
        ("ERROR collecting tests/test_a.py\n1 failed", False),
        ("collected 0 items\nno tests ran", False),
        ("python3: can't open file 'check.py'", False),
    ],
)
def test_meaningful_failure(text, expected):
    assert meaningful_failure({"stdout": text, "stderr": ""}) is expected
    assert meaningful_failure({"stdout": "", "stderr": text}) is expected


def test_complete_repair_with_a_failed_attempt():
    state = RepairState(baseline="a")
    assert not state.edit_allowed("apply_patch", PATCH)
    run(state, 1, RED)
    assert state.red and state.check == ("python3", "check.py")
    assert not state.edit_allowed("apply_patch", PATCH)
    read(state)
    assert state.edit_allowed("apply_patch", PATCH)
    run(state, 1, "expected LEVEL=6, observed 7", before="b", after="b")
    assert not state.edit_allowed("apply_patch", PATCH)
    read(state, "search_text", "b")
    assert state.edit_allowed("apply_patch", PATCH)
    run(state, 0, before="c", after="c")
    assert state.passed and not state.finish_open("c")
    assert "git_diff" in state.missing("c")
    state.observe("git_diff", {}, {"diff": "--- a\n+++ b\n", "exit_code": 0}, "c", "c")
    assert state.finish_open("c")
    state.observe("apply_patch", PATCH, {}, "c", "d")
    assert not state.passed and not state.finish_open("d")
    assert "check again" in state.missing("d")


def test_edits_to_tests_are_allowed_before_reproduction():
    state = RepairState()
    assert state.edit_allowed("write_file", {"path": "tests/test_new.py"})
    assert state.edit_allowed("read_file", {"path": "threshold.py"})
    move = {"path": "tests/a.py", "destination": "threshold.py"}
    assert not state.edit_allowed("move_path", move)
    source = {"source": "tests/a.py", "destination": "tests/b.py"}
    assert state.edit_allowed("move_path", source)


def test_localisation_before_red_does_not_open_the_gate():
    state = RepairState()
    read(state)
    run(state, 0, purpose="exploratory")
    run(state, 1, RED)
    assert not state.edit_allowed("apply_patch", PATCH)


def test_exploratory_runs_localise_only_when_successful_and_never_verify():
    state = RepairState()
    run(state, 1, RED)
    run(state, 1, "boom", purpose="exploratory")
    assert not state.edit_allowed("apply_patch", PATCH)
    run(state, 0, purpose="exploratory")
    assert state.edit_allowed("apply_patch", PATCH)
    assert not state.passed


def test_failing_command_not_named_by_the_task_is_not_the_check():
    state = RepairState(task="Verify with `python3 check.py`.")
    run(state, 1, "AssertionError: x", argv=["python3", "-c", "assert 1 == 2"])
    assert state.check is None and not state.red
    run(state, 1, RED)
    assert state.red and state.check == ("python3", "check.py")


def test_task_without_a_named_command_accepts_the_first_meaningful_red():
    state = RepairState(task="Use the requested tools, then reply.")
    run(state, 1, RED)
    assert state.red


def test_non_evidence_results_change_nothing():
    state = RepairState()
    run(state, 1, "")
    run(state, 1, RED, timed_out=True)
    run(state, 1, "ImportError: x\n1 failed")
    run(state, None, RED)
    state.observe("run_command", {"arguments": CHECK}, "oops", "a", "a")
    assert state.check is None and not state.red and not state.passed


def test_different_command_does_not_verify():
    state = RepairState()
    run(state, 1, RED)
    read(state)
    run(state, 0, argv=["python3", "other.py"])
    assert not state.passed
    run(state, 1, RED, argv=["python3", "other.py"])
    assert state.edit_allowed("apply_patch", PATCH)


def test_exploratory_exact_check_verifies_nothing():
    state = RepairState()
    run(state, 1, RED)
    run(state, 0, purpose="exploratory")
    assert not state.passed


def test_check_that_changes_files_cannot_verify():
    state = RepairState()
    run(state, 1, RED)
    run(state, 0, before="a", after="b")
    assert not state.passed


def test_already_green_needs_no_diff():
    state = RepairState(baseline="a", task="Verify with python3 check.py")
    run(state, 0)
    assert state.finish_open("a")
    assert not state.finish_open("changed-outside")


def test_diff_must_be_nonempty_and_after_the_pass():
    state = RepairState(baseline="a")
    state.observe("git_diff", {}, {"diff": "x", "exit_code": 0}, "a", "a")
    assert not state.diff_reviewed
    run(state, 1, RED)
    run(state, 0, before="b", after="b")
    state.observe("git_diff", {}, {"diff": "  \n", "exit_code": 0}, "b", "b")
    state.observe("git_diff", {}, "not a dict", "b", "b")
    assert not state.finish_open("b")
    state.observe("git_diff", {}, {"diff": "d", "exit_code": 0}, "b", "b")
    assert state.finish_open("b")


def test_a_new_red_closes_both_gates():
    state = RepairState()
    run(state, 1, RED)
    read(state)
    run(state, 0, before="b", after="b")
    state.observe("git_diff", {}, {"diff": "d", "exit_code": 0}, "b", "b")
    run(state, 1, RED, before="b", after="b")
    assert not state.passed and not state.diff_reviewed and not state.edit_open


def git(ws, *args):
    subprocess.run(["git", *args], cwd=ws, check=True, capture_output=True)


def make_repo(tmp_path):
    (tmp_path / "a.py").write_text("A = 1\n")
    (tmp_path / ".gitignore").write_text("*.log\n")
    git(tmp_path, "init", "-q")
    git(tmp_path, "add", ".")
    git(tmp_path, "-c", "user.name=T", "-c", "user.email=t@e.invalid", "commit", "-qm", "b")
    return tmp_path


def test_fingerprint_tracks_content_and_ignores_caches(tmp_path):
    ws = make_repo(tmp_path)
    first = fingerprint(ws)
    assert len(first) == 64
    (ws / "noise.log").write_text("x")
    (ws / "__pycache__").mkdir()
    (ws / "__pycache__" / "a.cpython-314.pyc").write_bytes(b"x")
    (ws / ".pytest_cache").mkdir()
    (ws / ".pytest_cache" / "v").write_text("x")
    (ws / "b.pyc").write_bytes(b"x")
    assert fingerprint(ws) == first
    (ws / "a.py").write_text("A = 2\n")
    changed = fingerprint(ws)
    assert changed != first
    (ws / "new.txt").write_text("x")
    assert fingerprint(ws) != changed
    (ws / "a.py").write_text("A = 1\n")
    (ws / "new.txt").unlink()
    assert fingerprint(ws) == first
    (ws / "a.py").unlink()
    assert fingerprint(ws) != first


def test_fingerprint_failures_give_an_empty_string(tmp_path, monkeypatch):
    assert fingerprint(tmp_path) == ""

    def boom(*_args, **_kwargs):
        raise OSError("no git")

    monkeypatch.setattr(evidence.subprocess, "run", boom)
    assert fingerprint(tmp_path) == ""


def test_unreadable_file_still_has_a_fingerprint(tmp_path, monkeypatch):
    ws = make_repo(tmp_path)
    first = fingerprint(ws)

    def deny(_self):
        raise PermissionError("no")

    monkeypatch.setattr(evidence.Path, "read_bytes", deny)
    assert fingerprint(ws) != first


def test_unrelated_green_on_clean_code_is_not_the_check():
    state = RepairState(baseline="a", task="Verify with python3 check.py")
    run(state, 0, argv=["python3", "-c", "print(1)"])
    assert state.check is None and not state.passed
    assert not state.finish_open("a")


def test_green_matching_the_task_text_is_the_check():
    state = RepairState(baseline="a", task="Verify with python3 check.py")
    run(state, 0)
    assert state.check == ("python3", "check.py") and state.passed
    assert state.finish_open("a")
