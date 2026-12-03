"""Workspace discovery: ignore rules, binary files, search options."""

import json

import pytest

from agent_framework import repository, tools


def run(ws, name, args):
    return tools.execute(ws, tools.validate(ws, name, json.dumps(args)))


def fail(ws, name, args):
    with pytest.raises(tools.ToolFailure) as caught:
        run(ws, name, args)
    return caught.value.error_type


def build(tmp_path):
    (tmp_path / ".gitignore").write_text("ignored/\n*.log\n!keep.log\n/root_only.txt\n# c\n\n")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("first\nNEEDLE one\nlast\n")
    (tmp_path / "ignored").mkdir()
    (tmp_path / "ignored" / "b.py").write_text("NEEDLE ignored\n")
    (tmp_path / "x.log").write_text("NEEDLE log\n")
    (tmp_path / "keep.log").write_text("NEEDLE keep\n")
    (tmp_path / "root_only.txt").write_text("NEEDLE root\n")
    (tmp_path / "src" / "root_only.txt").write_text("NEEDLE nested\n")
    (tmp_path / "blob.bin").write_bytes(b"NEEDLE\x00\x01")
    (tmp_path / "latin.txt").write_bytes(b"NEEDLE \xff\xfe")
    for skipped in (".git", "node_modules", ".venv", "__pycache__", "pkg.egg-info"):
        (tmp_path / skipped).mkdir()
        (tmp_path / skipped / "f.txt").write_text("NEEDLE hidden\n")
    return tmp_path


def test_search_honours_gitignore_and_skips_binary_and_cache_trees(tmp_path):
    ws = build(tmp_path)
    found = run(ws, "search_text", {"query": "NEEDLE"})
    assert [(r["path"], r["line"]) for r in found] == [
        ("keep.log", 1),
        ("src/a.py", 2),
        ("src/root_only.txt", 1),
    ]
    assert found[1]["text"] == "NEEDLE one"
    assert "ignored" not in json.dumps(found)


def test_list_files_uses_same_rules(tmp_path):
    ws = build(tmp_path)
    assert run(ws, "list_files", {}) == [".gitignore", "keep.log", "src/a.py", "src/root_only.txt"]
    assert run(ws, "list_files", {"path": "src"}) == ["src/a.py", "src/root_only.txt"]


def test_nested_gitignore_applies_only_below_its_directory(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / ".gitignore").write_text("*.tmp\n")
    (tmp_path / "sub" / "a.tmp").write_text("N\n")
    (tmp_path / "a.tmp").write_text("N\n")
    assert run(tmp_path, "list_files", {}) == ["a.tmp", "sub/.gitignore"]


def test_gitignore_double_star_question_and_class_patterns(tmp_path):
    (tmp_path / ".gitignore").write_text("**/gen/\nfile?.txt\n[ab].dat\n[!x]y.cfg\ndoc/**\n\\#h\n")
    for rel in (
        "gen/a",
        "p/gen/a",
        "file1.txt",
        "file12.txt",
        "a.dat",
        "c.dat",
        "zy.cfg",
        "xy.cfg",
    ):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x\n")
    (tmp_path / "doc").mkdir()
    (tmp_path / "doc" / "i.txt").write_text("x\n")
    assert run(tmp_path, "list_files", {}) == [".gitignore", "c.dat", "file12.txt", "xy.cfg"]


def test_malformed_gitignore_pattern_is_skipped(tmp_path):
    (tmp_path / ".gitignore").write_text("[\n/\n!\nok.txt\n")
    (tmp_path / "ok.txt").write_text("x\n")
    (tmp_path / "other.txt").write_text("x\n")
    assert run(tmp_path, "list_files", {}) == [".gitignore", "other.txt"]


def test_max_results_caps_records(tmp_path):
    (tmp_path / "f.txt").write_text("hit\nhit\nhit\n")
    assert len(run(tmp_path, "search_text", {"query": "hit", "max_results": 2})) == 2
    assert fail(tmp_path, "search_text", {"query": "hit", "max_results": 0}) == "invalid_arguments"
    assert fail(tmp_path, "search_text", {"query": "hit", "max_results": True}) == (
        "invalid_arguments"
    )


def test_no_match_empty_directory_and_missing_path(tmp_path):
    (tmp_path / "empty").mkdir()
    (tmp_path / "f.txt").write_text("abc\n")
    assert run(tmp_path, "search_text", {"query": "zzz"}) == []
    assert run(tmp_path, "search_text", {"query": "abc", "path": "empty"}) == []
    assert run(tmp_path, "list_files", {"path": "empty"}) == []
    assert fail(tmp_path, "search_text", {"query": "abc", "path": "nope"}) == "tool_error"


def test_regex_plain_and_invalid_expression(tmp_path):
    (tmp_path / "f.py").write_text("class CobaltFault(E):\nFault(\n")
    plain = run(tmp_path, "search_text", {"query": "Fault("})
    assert [r["line"] for r in plain] == [1, 2]
    pattern = run(tmp_path, "search_text", {"query": r"class \w+Fault", "regex": True})
    assert [r["line"] for r in pattern] == [1]
    assert fail(tmp_path, "search_text", {"query": "Fault(", "regex": True}) == "invalid_arguments"
    assert fail(tmp_path, "search_text", {"query": "x", "regex": "yes"}) == "invalid_arguments"
    assert fail(tmp_path, "search_text", {"query": ""}) == "invalid_arguments"


def test_path_and_include_must_both_match(tmp_path):
    for rel in ("src/a.py", "src/b.txt", "docs/c.py"):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("hit\n")
    paths = lambda args: [r["path"] for r in run(tmp_path, "search_text", args)]  # noqa: E731
    assert paths({"query": "hit", "include": "*.py"}) == ["docs/c.py", "src/a.py"]
    assert paths({"query": "hit", "path": "src", "include": "*.py"}) == ["src/a.py"]
    assert paths({"query": "hit", "include": "src/*"}) == ["src/a.py", "src/b.txt"]
    assert paths({"query": "hit", "path": "src/b.txt"}) == ["src/b.txt"]


def test_single_binary_file_path_gives_empty_list(tmp_path):
    (tmp_path / "b.bin").write_bytes(b"hit\x00")
    assert run(tmp_path, "search_text", {"query": "hit", "path": "b.bin"}) == []


def test_search_text_edge_cases(tmp_path):
    (tmp_path / "crlf.txt").write_bytes(b"one\r\nhit\r\n")
    (tmp_path / "long.txt").write_text("hit" + "x" * 900 + "\n")
    big = tmp_path / "big.txt"
    big.write_text("hit\n" + "y" * repository.MAX_SEARCH_FILE_BYTES)
    found = run(tmp_path, "search_text", {"query": "hit"})
    by_path = {r["path"]: r for r in found}
    assert by_path["crlf.txt"]["text"] == "hit" and by_path["crlf.txt"]["line"] == 2
    assert len(by_path["long.txt"]["text"]) == repository.MAX_LINE_CHARACTERS
    assert "big.txt" not in by_path


def test_paths_cannot_escape_and_symlinks_are_not_followed(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "o.txt").write_text("hit\n")
    (ws / "in.txt").write_text("hit\n")
    (ws / "link.txt").symlink_to(outside / "o.txt")
    assert [r["path"] for r in run(ws, "search_text", {"query": "hit"})] == ["in.txt"]
    assert fail(ws, "search_text", {"query": "hit", "path": "../outside"}) == "invalid_arguments"
    assert fail(ws, "search_text", {"query": "hit", "path": "/etc"}) == "invalid_arguments"


def test_is_binary_unreadable_file(tmp_path):
    assert repository.is_binary(tmp_path / "missing") is True
