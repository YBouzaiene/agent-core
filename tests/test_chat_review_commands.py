"""Chat commands /review, /chat and /reset, and the shared chat-turn error handling."""

import subprocess

import pytest

from agent_framework import application as app_module
from agent_framework.llm.base import Response, ResponseInterrupted
from tests.test_review_mode import make


def feed(monkeypatch, lines):
    iterator = iter([*lines, "/exit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(iterator))


def git_repo(ws):
    identity = ["-c", "user.name=T", "-c", "user.email=t@example.invalid"]
    for args in (["init", "-q"], ["add", "."], [*identity, "commit", "-qm", "base"]):
        subprocess.run(["git", *args], cwd=ws, check=True, capture_output=True)


def test_review_command_writes_report_and_chat_returns(tmp_path, monkeypatch, capsys):
    app, _, trace, ws = make(
        tmp_path, [{"content": "Verdict: the change preserves behaviour."}], "chat"
    )
    (ws / "a.txt").write_text("one\n")
    git_repo(ws)
    feed(monkeypatch, ["/review", "/chat"])
    app.chat()
    assert app.workflow == "chat"
    report = (ws / "REVIEW.md").read_text()
    assert "preserves behaviour" in report
    assert "introduces a defect" not in report
    assert "Review written to REVIEW.md." in capsys.readouterr().out
    assert "REVIEW.md" in app.artifacts


def test_reset_returns_to_chat_mode(tmp_path, monkeypatch):
    app, _, _, ws = make(tmp_path, [{"content": "ok"}], "chat")
    (ws / "a.txt").write_text("one\n")
    git_repo(ws)
    feed(monkeypatch, ["/review", "/reset"])
    app.chat()
    assert app.workflow == "chat"


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (ResponseInterrupted(Response()), "Response interrupted"),
        (app_module.IterationLimitReached(Response()), "Iteration limit"),
        (app_module.BudgetExceeded("too large"), "Budget exceeded: too large"),
    ],
)
def test_chat_turn_reports_handled_failures(tmp_path, monkeypatch, capsys, error, message):
    app, _, _, _ = make(tmp_path, [{"content": "ok"}], "chat")

    def boom(*args, **kwargs):
        raise error

    monkeypatch.setattr(app, "turn", boom)
    assert app._chat_turn("hello") == ("", False)
    assert message in capsys.readouterr().out


def test_chat_turn_reports_model_error(tmp_path, monkeypatch, capsys):
    app, _, _, _ = make(tmp_path, [{"content": "ok"}], "chat")

    def boom(*args, **kwargs):
        raise app_module.LLMError("down")

    monkeypatch.setattr(app, "turn", boom)
    assert app._chat_turn("hello") == ("", True)
    assert "Model error: down" in capsys.readouterr().out


def test_write_review_twice_keeps_a_single_artifact(tmp_path):
    app, _, _, ws = make(tmp_path, [{"content": "ok"}], "chat")
    app._write_review("first", [], [])
    app._write_review("second", [], [])
    assert app.artifacts.count("REVIEW.md") == 1
    assert "second" in (ws / "REVIEW.md").read_text()
