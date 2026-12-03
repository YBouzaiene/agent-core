"""Tests for the apply_patch tool: exact anchors, bytes, modes, atomic writes."""

from __future__ import annotations

import os
import stat

import pytest

from agent_framework import tools


def run(workspace, **arguments):
    call = tools.validate_arguments(workspace, "apply_patch", arguments)
    return tools.execute(workspace, call)


def mode_of(path):
    return stat.S_IMODE(path.stat().st_mode)


def test_unique_anchor_replaces_exactly_once(tmp_path):
    target = tmp_path / "note.txt"
    target.write_bytes(b"first\nkeep\n")
    result = run(tmp_path, path="note.txt", old="first", new="second")
    assert target.read_bytes() == b"second\nkeep\n"
    assert result["path"] == "note.txt"
    assert result["replacements"] == 1


def test_result_diff_is_unified(tmp_path):
    (tmp_path / "note.txt").write_bytes(b"first\n")
    diff = run(tmp_path, path="note.txt", old="first", new="second")["diff"]
    assert "--- note.txt" in diff
    assert "+++ note.txt" in diff
    assert "@@" in diff
    assert "-first" in diff
    assert "+second" in diff


def test_missing_anchor_fails_and_keeps_file(tmp_path):
    target = tmp_path / "note.txt"
    target.write_bytes(b"first\n")
    with pytest.raises(tools.ToolFailure) as excinfo:
        run(tmp_path, path="note.txt", old="absent", new="x")
    assert "does not occur" in excinfo.value.message
    assert target.read_bytes() == b"first\n"


def test_repeated_anchor_fails_and_keeps_file(tmp_path):
    target = tmp_path / "twice.txt"
    target.write_bytes(b"again\nagain\n")
    with pytest.raises(tools.ToolFailure) as excinfo:
        run(tmp_path, path="twice.txt", old="again", new="other")
    assert "2 times" in excinfo.value.message
    assert target.read_bytes() == b"again\nagain\n"


def test_empty_old_is_invalid_before_execution(tmp_path):
    (tmp_path / "note.txt").write_bytes(b"first\n")
    with pytest.raises(tools.ToolFailure) as excinfo:
        tools.validate_arguments(
            tmp_path, "apply_patch", {"path": "note.txt", "old": "", "new": "x"}
        )
    assert excinfo.value.error_type == "invalid_arguments"


def test_unparsable_python_is_rejected_unchanged(tmp_path):
    target = tmp_path / "syntax.py"
    target.write_bytes(b"def safe(value):\n    return value\n")
    with pytest.raises(tools.ToolFailure) as excinfo:
        run(tmp_path, path="syntax.py", old="return value", new="return (")
    assert "not valid Python" in excinfo.value.message
    assert target.read_bytes() == b"def safe(value):\n    return value\n"


def test_non_python_file_may_contain_broken_syntax(tmp_path):
    target = tmp_path / "notes.txt"
    target.write_bytes(b"return value\n")
    run(tmp_path, path="notes.txt", old="return value", new="return (")
    assert target.read_bytes() == b"return (\n"


def test_valid_python_replacement_succeeds(tmp_path):
    target = tmp_path / "ok.py"
    target.write_bytes(b"VALUE = 1\n")
    run(tmp_path, path="ok.py", old="VALUE = 1", new="VALUE = 2")
    assert target.read_bytes() == b"VALUE = 2\n"


def test_crlf_line_endings_are_preserved(tmp_path):
    target = tmp_path / "crlf.py"
    target.write_bytes(b"VALUE = 1\r\nLABEL = 'stay'\r\n")
    run(tmp_path, path="crlf.py", old="VALUE = 1", new="VALUE = 2")
    assert target.read_bytes() == b"VALUE = 2\r\nLABEL = 'stay'\r\n"


def test_executable_mode_is_preserved(tmp_path):
    target = tmp_path / "cli.py"
    target.write_bytes(b"VALUE = 1\n")
    target.chmod(0o751)
    run(tmp_path, path="cli.py", old="VALUE = 1", new="VALUE = 2")
    assert target.read_bytes() == b"VALUE = 2\n"
    assert mode_of(target) == 0o751


def test_read_only_file_in_writable_directory_is_replaced(tmp_path):
    target = tmp_path / "readonly.txt"
    target.write_bytes(b"old\n")
    target.chmod(0o444)
    run(tmp_path, path="readonly.txt", old="old", new="new")
    assert target.read_bytes() == b"new\n"
    assert mode_of(target) == 0o444


def test_non_writable_directory_fails_and_keeps_original(tmp_path):
    locked = tmp_path / "locked"
    locked.mkdir()
    target = locked / "data.txt"
    target.write_bytes(b"old\r\n")
    target.chmod(0o640)
    locked.chmod(0o500)
    try:
        with pytest.raises(tools.ToolFailure) as excinfo:
            run(tmp_path, path="locked/data.txt", old="old", new="new")
        assert excinfo.value.error_type == "tool_error"
        assert target.read_bytes() == b"old\r\n"
        assert mode_of(target) == 0o640
        assert sorted(os.listdir(locked)) == ["data.txt"]
    finally:
        locked.chmod(0o700)


def test_path_escape_is_rejected(tmp_path):
    with pytest.raises(tools.ToolFailure) as excinfo:
        tools.validate_arguments(
            tmp_path, "apply_patch", {"path": "../x.txt", "old": "a", "new": "b"}
        )
    assert excinfo.value.error_type == "invalid_arguments"


def test_missing_file_and_directory_are_tool_errors(tmp_path):
    (tmp_path / "folder").mkdir()
    for name in ("absent.txt", "folder"):
        with pytest.raises(tools.ToolFailure) as excinfo:
            run(tmp_path, path=name, old="a", new="b")
        assert excinfo.value.error_type == "tool_error"


def test_non_utf8_file_is_rejected_unchanged(tmp_path):
    target = tmp_path / "blob.bin"
    target.write_bytes(b"\xff\xfe\x00data")
    with pytest.raises(tools.ToolFailure):
        run(tmp_path, path="blob.bin", old="data", new="x")
    assert target.read_bytes() == b"\xff\xfe\x00data"


def test_apply_patch_is_risky_and_advertised():
    assert tools.is_risky("apply_patch")
    names = [schema["function"]["name"] for schema in tools.TOOL_SCHEMAS]
    assert "apply_patch" in names
