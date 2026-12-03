"""git_status and git_diff: staged, unstaged and untracked evidence, no state change."""

import subprocess

import pytest

from agent_framework import tools

IDENTITY = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]


def git(ws, *arguments):
    return subprocess.run(
        ["git", *IDENTITY, *arguments], cwd=ws, capture_output=True, text=True, check=True
    ).stdout


@pytest.fixture
def repo(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "limits.py").write_text("LIMIT = 1\n")
    (ws / "price.py").write_text("RATE = 1\n")
    git(ws, "init", "-q")
    git(ws, "add", ".")
    git(ws, "commit", "-qm", "baseline")
    return ws


def run(ws, name, **arguments):
    return tools.execute(ws, tools.validate_arguments(ws, name, arguments))


def make_pending(ws):
    (ws / "limits.py").write_text("LIMIT = 2\n")
    git(ws, "add", "limits.py")
    (ws / "price.py").write_text("RATE = 2\n")
    (ws / "new.txt").write_text("untracked\n")


def test_status_lists_staged_unstaged_and_untracked(repo):
    make_pending(repo)
    result = run(repo, "git_status")
    assert result["dirty"] is True
    assert set(result["entries"]) == {"?? new.txt", " M price.py", "M  limits.py"}
    assert len(result["entries"]) == 3


def test_status_of_clean_repository_is_not_dirty(repo):
    result = run(repo, "git_status")
    assert result["dirty"] is False
    assert result["entries"] == []


def test_diff_contains_staged_and_unstaged_changes(repo):
    make_pending(repo)
    result = run(repo, "git_diff")
    assert result["exit_code"] == 0
    assert "+LIMIT = 2" in result["diff"]
    assert "+RATE = 2" in result["diff"]
    assert "untracked" not in result["diff"]


def test_tools_leave_git_state_unchanged(repo):
    make_pending(repo)
    before = (git(repo, "status", "--porcelain"), git(repo, "diff", "--cached"))
    run(repo, "git_status")
    run(repo, "git_diff")
    after = (git(repo, "status", "--porcelain"), git(repo, "diff", "--cached"))
    assert after == before
    assert git(repo, "log", "--oneline").count("\n") == 1


def test_outside_a_repository_fails(tmp_path):
    ws = tmp_path / "plain"
    ws.mkdir()
    for name in ("git_status", "git_diff"):
        with pytest.raises(tools.ToolFailure) as excinfo:
            run(ws, name)
        assert excinfo.value.error_type == "tool_error"


def test_repository_without_commits_fails_diff(tmp_path):
    ws = tmp_path / "fresh"
    ws.mkdir()
    git(ws, "init", "-q")
    with pytest.raises(tools.ToolFailure):
        run(ws, "git_diff")


def test_extra_arguments_are_rejected_and_tools_are_safe(repo):
    for name in ("git_status", "git_diff"):
        with pytest.raises(tools.ToolFailure) as excinfo:
            tools.validate_arguments(repo, name, {"path": "."})
        assert excinfo.value.error_type == "invalid_arguments"
        assert not tools.is_risky(name)


def test_git_missing_is_reported(repo, monkeypatch):
    def missing(*_args, **_kwargs):
        raise FileNotFoundError("git")

    monkeypatch.setattr(tools.subprocess, "run", missing)
    with pytest.raises(tools.ToolFailure) as excinfo:
        run(repo, "git_status")
    assert "not installed" in excinfo.value.message
