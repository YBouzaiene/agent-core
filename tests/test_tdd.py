"""TDD evidence: red classification, cycle count and the edit and finish gates."""

import pytest

from agent_framework.tdd import TddState, fingerprints, is_red, required_cycles

CHECK = ["python3", "-m", "unittest", "discover", "-s", "tests", "-q"]
IMPL = {"path": "src/bounds.py"}
TEST = {"path": "tests/test_bounds.py"}


def run(state, code, err="", *, argv=None, purpose="verification", impl="i1", same=True):
    result = {"stdout": "", "stderr": err, "exit_code": code, "timed_out": False}
    arguments = {"arguments": argv or CHECK, "purpose": purpose}
    after = "a1" if same else "a2"
    state.observe("run_command", arguments, result, "a1", after, impl)


def edit(state, arguments, impl, before="a0", after="a1"):
    state.observe("apply_patch", arguments, {}, before, after, impl)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("two cycles", 2),
        ("2 cycles", 2),
        ("exactly two test-first cycles", 2),
        ("above 8 in one test-first cycle", 1),
        ("no number here", 1),
    ],
)
def test_required_cycles(text, expected):
    assert required_cycles(text) == expected


@pytest.mark.parametrize(
    ("code", "err", "expected"),
    [
        (1, "AssertionError: 11 != 8\nFAILED (failures=1)", True),
        (1, "ImportError: cannot import name 'x' from 'src.bounds'", True),
        (1, "ModuleNotFoundError: No module named 'src.x'", False),
        (1, 'File "t.py", line 8, in setUp\nRuntimeError: boom', False),
        (1, "SyntaxError: expected ':'", False),
        (1, "", False),
        (0, "OK", False),
    ],
)
def test_is_red(code, err, expected):
    assert is_red({"exit_code": code, "stderr": err}) is expected


def test_timeout_and_missing_exit_code_are_not_red():
    assert not is_red({"exit_code": 1, "stderr": "AssertionError", "timed_out": True})
    assert not is_red({"exit_code": None, "stderr": "AssertionError"})


def test_edit_gate_before_and_after_red():
    state = TddState("task")
    assert state.edit_allowed("apply_patch", TEST)
    assert not state.edit_allowed("apply_patch", IMPL)
    assert state.edit_allowed("read_file", IMPL)
    assert not state.edit_allowed("move_path", {"source": "tests/a.py", "destination": "src/a.py"})
    run(state, 1, "AssertionError")
    assert state.phase == "red"
    assert state.edit_allowed("apply_patch", IMPL)


def test_complete_cycle_with_refactor():
    state = TddState("task")
    run(state, 1, "AssertionError")
    assert state.missing() is not None
    edit(state, IMPL, "i2")
    run(state, 0, impl="i2")
    assert state.phase == "green" and state.cycles == 1
    assert state.missing() is None
    edit(state, IMPL, "i3", before="a1", after="a2")
    assert state.phase == "stale"
    assert not state.edit_allowed("apply_patch", IMPL)
    assert state.missing() is not None
    run(state, 0, impl="i3")
    assert state.phase == "green" and state.missing() is None


def test_green_needs_a_change_and_the_same_command():
    state = TddState("task")
    run(state, 1, "AssertionError")
    run(state, 0)
    assert state.phase == "red"
    edit(state, IMPL, "i2")
    run(state, 0, argv=["python3", "other.py"], impl="i2")
    assert state.phase == "red"
    run(state, 0, purpose="exploratory", impl="i2")
    assert state.phase == "red"


def test_failed_attempt_keeps_gate_open_and_other_failing_command_replaces_check():
    state = TddState("task")
    run(state, 1, "AssertionError", argv=["a"])
    run(state, 1, "AssertionError", argv=["b"])
    assert state.check == ("b",)
    edit(state, IMPL, "i2")
    run(state, 1, "AssertionError", argv=["c"])
    assert state.check == ("b",) and state.edit_allowed("apply_patch", IMPL)


def test_broken_refactor_needs_fresh_green():
    state = TddState("task")
    run(state, 1, "AssertionError")
    edit(state, IMPL, "i2")
    run(state, 0, impl="i2")
    edit(state, IMPL, "i3", before="a1", after="a2")
    run(state, 1, "AssertionError", impl="i3")
    assert state.phase == "red" and state.missing() is not None
    edit(state, IMPL, "i4", before="a2", after="a3")
    run(state, 0, impl="i4")
    assert state.missing() is None


def test_new_test_after_green_starts_next_cycle():
    state = TddState("two cycles")
    run(state, 1, "AssertionError")
    edit(state, IMPL, "i2")
    run(state, 0, impl="i2")
    assert "1 test-first" in state.missing()
    edit(state, TEST, "i2", before="a1", after="a2")
    assert state.phase == "idle" and not state.edit_allowed("apply_patch", IMPL)
    run(state, 1, "AssertionError", impl="i2")
    edit(state, IMPL, "i3", before="a2", after="a3")
    run(state, 0, impl="i3")
    assert state.cycles == 2 and state.missing() is None


def test_corrected_test_blocks_implementation_until_it_fails_again():
    state = TddState("task")
    run(state, 1, "AssertionError")
    edit(state, IMPL, "i2")
    edit(state, TEST, "i2", before="a1", after="a2")
    assert not state.edit_allowed("apply_patch", IMPL)


def test_command_that_changes_files_is_ignored():
    state = TddState("task")
    run(state, 1, "AssertionError", same=False)
    assert state.phase == "idle"


def test_fingerprints_split_implementation_and_ignore_caches(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "src" / "a.py").write_text("x = 1\n")
    (tmp_path / "tests" / "test_a.py").write_text("y = 1\n")
    impl, every = fingerprints(tmp_path)
    (tmp_path / "tests" / "test_a.py").write_text("y = 2\n")
    assert fingerprints(tmp_path)[0] == impl and fingerprints(tmp_path)[1] != every
    (tmp_path / "src" / "__pycache__").mkdir()
    (tmp_path / "src" / "__pycache__" / "a.pyc").write_bytes(b"1")
    assert fingerprints(tmp_path)[0] == impl


def test_unreadable_file_still_has_a_fingerprint(tmp_path, monkeypatch):
    (tmp_path / "a.py").write_text("x")
    monkeypatch.setattr("pathlib.Path.read_bytes", lambda self: (_ for _ in ()).throw(OSError()))
    assert fingerprints(tmp_path)[0]


def test_fingerprints_can_ignore_the_session_trace(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\n")
    trace = tmp_path / "trace.jsonl"
    trace.write_text("one\n")
    first = fingerprints(tmp_path, frozenset({trace.resolve()}))
    trace.write_text("two\n")
    assert fingerprints(tmp_path, frozenset({trace.resolve()})) == first
    assert fingerprints(tmp_path) != first


def test_test_edits_without_a_pending_implementation_step_change_nothing():
    state = TddState("task")
    edit(state, TEST, "i1")
    assert state.phase == "idle" and not state.blocked
    run(state, 1, "AssertionError")
    edit(state, TEST, "i1", before="a1", after="a2")
    assert state.phase == "red" and not state.blocked


def test_implementation_edit_while_idle_is_only_observed():
    state = TddState("task")
    edit(state, IMPL, "i2")
    assert state.phase == "idle" and state.cycles == 0


def test_failing_verification_that_is_not_red_changes_nothing():
    state = TddState("task")
    run(state, 1, "ModuleNotFoundError: No module named 'x'")
    assert state.phase == "idle" and state.check is None
