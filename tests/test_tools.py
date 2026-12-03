import json

import pytest

from agent_framework import tools
from agent_framework.tools import ToolFailure


def call(ws, name, args):
    raw = args if isinstance(args, str) else json.dumps(args)
    return tools.execute(ws, tools.validate(ws, name, raw))


def failure(ws, name, args):
    with pytest.raises(ToolFailure) as caught:
        tools.validate(ws, name, args if isinstance(args, str) else json.dumps(args))
    return caught.value.error_type


def test_schemas_are_object_schemas_without_extra_keys():
    names = [s["function"]["name"] for s in tools.TOOL_SCHEMAS]
    assert names == [
        "read_file",
        "list_files",
        "write_file",
        "search_text",
        "list_symbols",
        "view_symbol",
        "run_command",
        "apply_patch",
        "move_path",
        "remove_path",
        "git_status",
        "git_diff",
        "update_plan",
    ]
    for schema in tools.TOOL_SCHEMAS:
        params = schema["function"]["parameters"]
        assert params["type"] == "object" and params["additionalProperties"] is False


def test_risky_flags():
    assert tools.is_risky("write_file")
    assert not tools.is_risky("read_file") and not tools.is_risky("list_files")


@pytest.mark.parametrize(
    "name,args,kind",
    [
        ("nope", {}, "unknown_tool"),
        ("read_file", "{bad", "invalid_arguments"),
        ("read_file", "[]", "invalid_arguments"),
        ("read_file", {}, "invalid_arguments"),
        ("read_file", {"path": "a", "extra": 1}, "invalid_arguments"),
        ("read_file", {"path": 5}, "invalid_arguments"),
        ("read_file", {"path": "a", "start_line": True}, "invalid_arguments"),
        ("read_file", {"path": "a", "max_lines": False}, "invalid_arguments"),
        ("read_file", {"path": "a", "start_line": 0}, "invalid_arguments"),
        ("read_file", {"path": "a", "max_lines": 0}, "invalid_arguments"),
        ("write_file", {"path": "a"}, "invalid_arguments"),
        ("write_file", {"path": "a", "content": 42}, "invalid_arguments"),
        ("list_files", {"path": 1}, "invalid_arguments"),
    ],
)
def test_validation_errors(tmp_path, name, args, kind):
    assert failure(tmp_path, name, args) == kind


def test_empty_arguments_string_means_no_arguments(tmp_path):
    (tmp_path / "f.txt").write_text("x")
    assert tools.execute(tmp_path, tools.validate(tmp_path, "list_files", "")) == ["f.txt"]


def test_validate_arguments_rejects_unknown_tool(tmp_path):
    with pytest.raises(ToolFailure) as caught:
        tools.validate_arguments(tmp_path, "nope", {})
    assert caught.value.error_type == "unknown_tool"


@pytest.mark.parametrize("path", ["../x", "docs/../../x", "/etc/hosts", "\\x", "a\0b"])
def test_escapes_are_rejected_for_every_tool(tmp_path, path):
    for name in ("read_file", "list_files"):
        assert failure(tmp_path, name, {"path": path}) == "invalid_arguments"
    assert failure(tmp_path, "write_file", {"path": path, "content": "x"}) == "invalid_arguments"


def test_sibling_directory_with_same_prefix_is_rejected(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (tmp_path / "ws-old").mkdir()
    assert failure(ws, "read_file", {"path": "../ws-old/secret"}) == "invalid_arguments"


def test_symlink_escape_is_rejected_and_nothing_is_written(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("SECRET")
    (ws / "link").symlink_to(outside, target_is_directory=True)
    assert failure(ws, "read_file", {"path": "link/secret.txt"}) == "invalid_arguments"
    bad = {"path": "link/new.txt", "content": "x"}
    assert failure(ws, "write_file", bad) == "invalid_arguments"
    assert not (outside / "new.txt").exists()


def test_read_whole_and_ranges(tmp_path):
    (tmp_path / "a.txt").write_text("1\n2\n3\n4\n")
    whole = call(tmp_path, "read_file", {"path": "a.txt"})
    assert whole == {"path": "a.txt", "content": "1\n2\n3\n4\n"}
    assert call(tmp_path, "read_file", {"path": "a.txt", "start_line": 2})["content"] == "2\n3\n4\n"
    assert call(tmp_path, "read_file", {"path": "a.txt", "max_lines": 2})["content"] == "1\n2\n"
    both = call(tmp_path, "read_file", {"path": "a.txt", "start_line": 2, "max_lines": 2})
    assert both["content"] == "2\n3\n"


def test_read_missing_file_and_directory_are_tool_errors(tmp_path):
    (tmp_path / "d").mkdir()
    for path in ("missing.txt", "d"):
        with pytest.raises(ToolFailure) as caught:
            call(tmp_path, "read_file", {"path": path})
        assert caught.value.error_type == "tool_error"


def test_read_non_utf8_is_tool_error(tmp_path):
    (tmp_path / "b.bin").write_bytes(b"\xff\xfe")
    with pytest.raises(ToolFailure) as caught:
        call(tmp_path, "read_file", {"path": "b.bin"})
    assert caught.value.error_type == "tool_error"


def test_list_files_is_sorted_relative_and_skips_git(tmp_path):
    (tmp_path / "b.txt").write_text("")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "plan.md").write_text("")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("")
    assert call(tmp_path, "list_files", {}) == ["b.txt", "docs/plan.md"]
    assert call(tmp_path, "list_files", {"path": "docs"}) == ["docs/plan.md"]


def test_list_files_skips_links_that_leave_the_workspace(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (tmp_path / "out.txt").write_text("x")
    (ws / "ok.txt").write_text("x")
    (ws / "link.txt").symlink_to(tmp_path / "out.txt")
    assert call(ws, "list_files", {}) == ["ok.txt"]


def test_list_files_on_a_file_is_a_tool_error(tmp_path):
    (tmp_path / "f.txt").write_text("x")
    with pytest.raises(ToolFailure) as caught:
        call(tmp_path, "list_files", {"path": "f.txt"})
    assert caught.value.error_type == "tool_error"


def test_write_creates_parents_and_keeps_text_exactly(tmp_path):
    result = call(tmp_path, "write_file", {"path": "x/y.txt", "content": "a\r\nb\n"})
    assert result == {"path": "x/y.txt"}
    assert (tmp_path / "x" / "y.txt").read_bytes() == b"a\r\nb\n"


def test_write_to_a_directory_is_a_tool_error(tmp_path):
    (tmp_path / "d").mkdir()
    with pytest.raises(ToolFailure) as caught:
        call(tmp_path, "write_file", {"path": "d", "content": "x"})
    assert caught.value.error_type == "tool_error"


def test_write_under_a_file_is_a_tool_error(tmp_path):
    (tmp_path / "f").write_text("x")
    with pytest.raises(ToolFailure) as caught:
        call(tmp_path, "write_file", {"path": "f/g.txt", "content": "x"})
    assert caught.value.error_type == "tool_error"


def test_small_results_are_not_truncated():
    text = tools.success_text({"path": "a", "content": "hello"})
    assert json.loads(text) == {"ok": True, "result": {"path": "a", "content": "hello"}}


def test_large_results_are_bounded_valid_json_with_note():
    text = tools.success_text({"path": "a", "content": "é" * 50000})
    payload = json.loads(text)
    assert len(text) <= 12000
    assert payload["truncated"] is True and payload["note"]
    assert payload["ok"] is True and isinstance(payload["result"], str)


def test_results_around_the_limit_stay_bounded():
    for size in range(11900, 12100):
        text = tools.success_text("x" * size)
        assert len(text) <= 12000
        json.loads(text)


def test_error_text_shape_and_bound():
    payload = json.loads(tools.error_text("tool_error", "boom"))
    assert payload == {"ok": False, "error": {"type": "tool_error", "message": "boom"}}
    big = json.loads(tools.error_text("tool_error", "x" * 20000))
    assert big["truncated"] is True and len(big["error"]["message"]) == 200
