"""Small error branches: denied review batch, failed review turn, unparsable sources."""

from pathlib import Path

from agent_framework import application as app_module
from agent_framework.instructions import find_target
from agent_framework.symbols import parse_source
from tests.test_chat_review_commands import feed, git_repo
from tests.test_review_mode import events, make


def test_denied_batch_skips_every_check_and_review_still_completes(tmp_path, monkeypatch):
    app, _, trace, ws = make(
        tmp_path, [{"content": "Verdict: the change preserves behaviour."}], "chat"
    )
    (ws / "a.txt").write_text("one\n")
    git_repo(ws)
    app.permissions.mode = "deny"
    feed(monkeypatch, ["/review"])
    app.chat()
    results = [
        e["data"] for e in events(trace) if e["event"] == "tool_result" and e["data"].get("kind")
    ]
    assert results and all(r["status"] == "skipped" for r in results)
    assert "did not run" in (ws / "REVIEW.md").read_text()


def test_failed_model_in_review_ends_session_with_error(tmp_path, monkeypatch):
    app, _, trace, ws = make(tmp_path, [{"content": "x"}], "chat")
    (ws / "a.txt").write_text("one\n")
    git_repo(ws)

    def boom(*args, **kwargs):
        raise app_module.LLMError("down")

    monkeypatch.setattr(app, "turn", boom)
    feed(monkeypatch, ["/review"])
    app.chat()
    end = [e["data"] for e in events(trace) if e["event"] == "session_end"][-1]
    assert end["status"] == "error"
    assert (ws / "REVIEW.md").exists()


def test_parse_source_reports_null_bytes_as_evidence():
    tree, evidence = parse_source("a.py", "x = 1\0\n")
    assert tree is None
    assert evidence.line >= 1


def test_find_target_skips_unresolvable_words(tmp_path, monkeypatch):
    (tmp_path / "a.txt").write_text("x")
    real = Path.resolve

    def picky(self, *args, **kwargs):
        if self.name == "bad.txt":
            raise OSError("cannot resolve")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", picky)
    assert find_target(tmp_path, "see bad.txt then a.txt") == (tmp_path / "a.txt").resolve()


def test_parse_source_reports_value_error_as_evidence(monkeypatch):
    def boom(text):
        raise ValueError("bad source")

    monkeypatch.setattr("agent_framework.symbols.ast.parse", boom)
    tree, evidence = parse_source("a.py", "x = 1\n")
    assert tree is None
    assert evidence.line == 1
    assert "bad source" in evidence.message
