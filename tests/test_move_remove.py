"""Tests for move_path and remove_path: validation, effects and rejections."""

import os
import stat

import pytest

from agent_framework import tools


@pytest.fixture
def ws(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    return root


def run(ws, name, **arguments):
    return tools.execute(ws, tools.validate_arguments(ws, name, arguments))


def failure(ws, name, **arguments):
    with pytest.raises(tools.ToolFailure) as excinfo:
        run(ws, name, **arguments)
    return excinfo.value


def test_move_renames_keeping_bytes_and_mode(ws):
    (ws / "a.txt").write_bytes(b"x\r\n")
    (ws / "a.txt").chmod(0o751)
    result = run(ws, "move_path", path="a.txt", destination="sub/b.txt")
    assert result == {"path": "a.txt", "destination": "sub/b.txt"}
    assert not (ws / "a.txt").exists()
    assert (ws / "sub/b.txt").read_bytes() == b"x\r\n"
    assert stat.S_IMODE((ws / "sub/b.txt").stat().st_mode) == 0o751


def test_move_accepts_source_spelling(ws):
    (ws / "a.txt").write_bytes(b"x\n")
    run(ws, "move_path", source="a.txt", destination="b.txt")
    assert (ws / "b.txt").read_bytes() == b"x\n"
    assert not (ws / "a.txt").exists()


def test_move_needs_exactly_one_source_field(ws):
    (ws / "a.txt").write_bytes(b"x\n")
    both = failure(ws, "move_path", path="a.txt", source="a.txt", destination="b.txt")
    assert both.error_type == "invalid_arguments"
    neither = failure(ws, "move_path", destination="b.txt")
    assert neither.error_type == "invalid_arguments"
    assert (ws / "a.txt").read_bytes() == b"x\n"


def test_move_to_occupied_destination_changes_nothing(ws):
    (ws / "a.txt").write_bytes(b"a\n")
    (ws / "b.txt").write_bytes(b"b\n")
    error = failure(ws, "move_path", path="a.txt", destination="b.txt")
    assert error.error_type == "tool_error"
    assert (ws / "a.txt").read_bytes() == b"a\n"
    assert (ws / "b.txt").read_bytes() == b"b\n"


def test_move_rejects_directory_and_missing_source(ws):
    (ws / "d").mkdir()
    assert failure(ws, "move_path", path="d", destination="e").error_type == "tool_error"
    assert failure(ws, "move_path", path="no", destination="e").error_type == "tool_error"
    assert (ws / "d").is_dir()


def test_move_paths_cannot_escape_the_workspace(ws, tmp_path):
    (ws / "a.txt").write_bytes(b"a\n")
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, ws / "link")
    cases = [
        {"path": "a.txt", "destination": "../x.txt"},
        {"path": "a.txt", "destination": "link/x.txt"},
        {"path": "../a.txt", "destination": "x.txt"},
        {"source": "/etc/passwd", "destination": "x.txt"},
    ]
    for arguments in cases:
        assert failure(ws, "move_path", **arguments).error_type == "invalid_arguments"
    assert (ws / "a.txt").read_bytes() == b"a\n"
    assert list(outside.iterdir()) == []


def test_remove_deletes_one_file(ws):
    (ws / "a.txt").write_bytes(b"a\n")
    (ws / "keep.txt").write_bytes(b"k\n")
    assert run(ws, "remove_path", path="a.txt") == {"path": "a.txt"}
    assert not (ws / "a.txt").exists()
    assert (ws / "keep.txt").read_bytes() == b"k\n"


def test_remove_rejects_directories_and_missing_paths(ws):
    (ws / "d").mkdir()
    (ws / "d" / "sentinel.txt").write_bytes(b"s\n")
    assert failure(ws, "remove_path", path="d").error_type == "tool_error"
    assert (ws / "d" / "sentinel.txt").read_bytes() == b"s\n"
    assert failure(ws, "remove_path", path="nope").error_type == "tool_error"


def test_remove_rejects_extra_arguments_and_escapes(ws):
    (ws / "a.txt").write_bytes(b"a\n")
    extra = failure(ws, "remove_path", path="a.txt", recursive=True)
    assert extra.error_type == "invalid_arguments"
    assert failure(ws, "remove_path", path="../a.txt").error_type == "invalid_arguments"
    assert (ws / "a.txt").exists()


def test_schemas_advertise_path_and_both_are_risky():
    schemas = {s["function"]["name"]: s["function"]["parameters"] for s in tools.TOOL_SCHEMAS}
    move = schemas["move_path"]
    assert set(move["properties"]) == {"path", "destination"}
    assert set(move["required"]) == {"path", "destination"}
    assert schemas["remove_path"]["required"] == ["path"]
    assert tools.is_risky("move_path") and tools.is_risky("remove_path")
    assert not tools.is_risky("read_file")
