"""Repair entry: the clean-worktree rule of `agent run --mode repair`."""

import json
import subprocess

import pytest
from typer.testing import CliRunner

from agent_framework import repair
from agent_framework.cli import app

IDENTITY = ["-c", "user.name=T", "-c", "user.email=t@example.invalid"]


def git(ws, *args):
    subprocess.run(["git", *args], cwd=ws, check=True, capture_output=True)


def make_repo(tmp_path, ignore=""):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "threshold.py").write_text("LEVEL = 3\n")
    if ignore:
        (ws / ".gitignore").write_text(ignore)
    git(ws, "init", "-q")
    git(ws, "add", ".")
    git(ws, *IDENTITY, "commit", "-qm", "base")
    return ws


def invoke(tmp_path, monkeypatch, ws, *extra):
    script = tmp_path / "script.json"
    script.write_text(json.dumps([{"content": "done"}, {"content": "done"}]), encoding="utf-8")
    trace = tmp_path / "trace.jsonl"
    monkeypatch.setenv("AGENT_LLM_PROVIDER", "fake")
    monkeypatch.setenv("AGENT_FAKE_SCRIPT", str(script))
    monkeypatch.setenv("AGENT_TRACE_PATH", str(trace))
    task = tmp_path / "repair.md"
    task.write_text("Fix it.", encoding="utf-8")
    output = tmp_path / "result.json"
    result = CliRunner().invoke(
        app,
        [
            "run",
            "--workspace",
            str(ws),
            "--task",
            str(task),
            "--output",
            str(output),
            "--mode",
            "repair",
            "--permission-mode",
            "allow",
            *extra,
        ],
    )
    return result, output, trace


def test_dirty_start_is_refused_before_any_request(tmp_path, monkeypatch):
    ws = make_repo(tmp_path)
    (ws / "threshold.py").write_text("LEVEL = 4\n")
    result, output, trace = invoke(tmp_path, monkeypatch, ws)
    assert result.exit_code == 2
    assert "dirty" in result.output
    assert not output.exists()
    assert not trace.exists()
    assert (ws / "threshold.py").read_text() == "LEVEL = 4\n"


def test_allow_dirty_keeps_changes_and_proceeds(tmp_path, monkeypatch):
    ws = make_repo(tmp_path)
    (ws / "threshold.py").write_text("LEVEL = 4\n")
    result, output, _ = invoke(tmp_path, monkeypatch, ws, "--allow-dirty")
    assert result.exit_code == 1
    assert json.loads(output.read_text())["status"] == "failure"
    assert (ws / "threshold.py").read_text() == "LEVEL = 4\n"


def test_clean_worktree_proceeds(tmp_path, monkeypatch):
    ws = make_repo(tmp_path)
    result, output, trace = invoke(tmp_path, monkeypatch, ws)
    assert result.exit_code == 1
    assert json.loads(output.read_text())["status"] == "failure"
    start = json.loads(trace.read_text().splitlines()[0])
    assert start["data"]["workflow"] == "repair"


def test_untracked_file_counts_as_dirty(tmp_path, monkeypatch):
    ws = make_repo(tmp_path)
    (ws / "new.txt").write_text("x")
    result, output, _ = invoke(tmp_path, monkeypatch, ws)
    assert result.exit_code == 2
    assert "new.txt" in result.output
    assert not output.exists()


def test_ignored_file_is_not_dirty(tmp_path, monkeypatch):
    ws = make_repo(tmp_path, ignore="*.log\n")
    (ws / "noise.log").write_text("x")
    result, _, _ = invoke(tmp_path, monkeypatch, ws)
    assert result.exit_code == 1


def test_non_git_folder_is_refused(tmp_path, monkeypatch):
    ws = tmp_path / "plain"
    ws.mkdir()
    result, output, _ = invoke(tmp_path, monkeypatch, ws)
    assert result.exit_code == 2
    assert "not usable" in result.output
    assert not output.exists()


def test_allow_dirty_is_harmless_in_chat_mode(tmp_path, monkeypatch):
    ws = tmp_path / "plain"
    ws.mkdir()
    script = tmp_path / "script.json"
    script.write_text(json.dumps([{"content": "done"}]), encoding="utf-8")
    monkeypatch.setenv("AGENT_LLM_PROVIDER", "fake")
    monkeypatch.setenv("AGENT_FAKE_SCRIPT", str(script))
    monkeypatch.setenv("AGENT_TRACE_PATH", str(tmp_path / "trace.jsonl"))
    task = tmp_path / "t.md"
    task.write_text("hi", encoding="utf-8")
    result = CliRunner().invoke(
        app,
        [
            "run",
            "--workspace",
            str(ws),
            "--task",
            str(task),
            "--output",
            str(tmp_path / "r.json"),
            "--allow-dirty",
        ],
    )
    assert result.exit_code == 0


def test_worktree_entries_lists_porcelain_lines(tmp_path):
    ws = make_repo(tmp_path)
    (ws / "threshold.py").write_text("LEVEL = 9\n")
    assert repair.worktree_entries(ws) == [" M threshold.py"]


def test_git_missing_is_reported(tmp_path, monkeypatch):
    def boom(*_args, **_kwargs):
        raise OSError("no git")

    monkeypatch.setattr(repair.subprocess, "run", boom)
    with pytest.raises(repair.WorktreeError, match="cannot run git"):
        repair.worktree_entries(tmp_path)
    message = repair.refusal_message(tmp_path)
    assert message is not None and "not usable" in message
