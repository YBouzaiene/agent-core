"""Direct tests for small review and file-tool branches."""

import os

import pytest

from agent_framework import review
from agent_framework import tools as toolbox


def test_split_entries_separates_staged_unstaged_and_untracked():
    staged, unstaged, untracked = review.split_entries(
        [" M a.py", "M  b.py", "MM c.py", "?? d.txt"]
    )
    assert staged == ["M b.py", "M c.py"]
    assert unstaged == ["M a.py", "M c.py"]
    assert untracked == ["d.txt"]


def test_report_says_checks_did_not_run_when_all_skipped():
    outcomes = review.skipped_outcomes("the check batch was not approved")
    report = review.build_report("Verdict: the change preserves behaviour.\n", outcomes, [])
    assert "did not run" in report
    assert "introduces a defect" not in report


def test_write_file_replaces_existing_file_and_keeps_mode(tmp_path):
    target = tmp_path / "tool.py"
    target.write_bytes(b"old\r\n")
    target.chmod(0o751)
    toolbox._write_file(tmp_path, {"path": "tool.py", "content": "new\n"})
    assert target.read_bytes() == b"new\n"
    assert target.stat().st_mode & 0o777 == 0o751


def test_failed_replace_keeps_original_and_removes_temporary(tmp_path, monkeypatch):
    target = tmp_path / "note.txt"
    target.write_bytes(b"keep\n")

    def boom(source, destination):
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        toolbox._replace_bytes_atomically(target, b"lost\n")
    assert target.read_bytes() == b"keep\n"
    assert [p.name for p in tmp_path.iterdir()] == ["note.txt"]


def test_write_file_reports_os_error_as_tool_error(tmp_path, monkeypatch):
    target = tmp_path / "note.txt"
    target.write_bytes(b"keep\n")

    def boom(source, destination):
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(toolbox.ToolFailure) as caught:
        toolbox._write_file(tmp_path, {"path": "note.txt", "content": "new\n"})
    assert caught.value.error_type == "tool_error"
    assert target.read_bytes() == b"keep\n"


def test_preview_is_empty_when_file_vanished(tmp_path):
    target = tmp_path / "note.txt"
    target.write_text("first\n")
    call = toolbox.validate_arguments(
        tmp_path, "apply_patch", {"path": "note.txt", "old": "first", "new": "second"}
    )
    target.unlink()
    assert toolbox.preview(tmp_path, call) == ""
