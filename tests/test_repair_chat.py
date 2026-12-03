"""Chat /repair: refusal on a dirty worktree, task_result, return to ordinary chat."""

from tests.test_chat_review_commands import feed, git_repo
from tests.test_review_mode import events, make


def results(trace):
    return [e["data"] for e in events(trace) if e["event"] == "task_result"]


def test_dirty_worktree_is_refused_and_chat_continues(tmp_path, monkeypatch, capsys):
    app, client, trace, ws = make(tmp_path, [{"content": "later answer"}], "chat")
    (ws / "a.txt").write_text("one\n")
    git_repo(ws)
    (ws / "a.txt").write_text("changed\n")
    feed(monkeypatch, ["/repair fix a.txt", "hello"])
    app.chat()
    out = capsys.readouterr().out
    assert "dirty" in out
    assert len(client.requests) == 1
    assert client.requests[0][-1]["content"] == "hello"
    assert results(trace) == []
    assert (ws / "a.txt").read_text() == "changed\n"
    assert app.workflow == "chat"


def test_clean_repair_records_task_result_and_returns_to_chat(tmp_path, monkeypatch):
    app, client, trace, ws = make(
        tmp_path, [{"content": "repaired"}, {"content": "repaired"}, {"content": "plain"}], "chat"
    )
    (ws / "a.txt").write_text("one\n")
    git_repo(ws)
    feed(monkeypatch, ["/repair the threshold is wrong", "next"])
    app.chat()
    assert results(trace) == [{"status": "failure", "answer": "repaired"}]
    assert client.requests[0][-1]["content"] == "the threshold is wrong"
    assert app.workflow == "chat"
    assert len(client.requests) == 3


def test_repair_without_text_prints_usage(tmp_path, monkeypatch, capsys):
    app, client, trace, ws = make(tmp_path, [{"content": "x"}], "chat")
    feed(monkeypatch, ["/repair", "/repair   "])
    app.chat()
    assert capsys.readouterr().out.count("Usage: /repair TASK") == 2
    assert client.requests == []
    assert results(trace) == []


def test_non_git_folder_is_refused_in_chat(tmp_path, monkeypatch, capsys):
    app, client, trace, _ = make(tmp_path, [{"content": "x"}], "chat")
    feed(monkeypatch, ["/repair fix it"])
    app.chat()
    assert "not usable" in capsys.readouterr().out
    assert client.requests == []


def test_failed_repair_returns_to_chat_with_error_status(tmp_path, monkeypatch):
    app, client, trace, ws = make(tmp_path, [{"content": "a"}, {"content": "b"}], "chat")
    (ws / "a.txt").write_text("one\n")
    git_repo(ws)
    feed(monkeypatch, ["/repair fix it", "/repair again"])
    app.chat()
    statuses = [r["status"] for r in results(trace)]
    assert statuses == ["failure", "error"]
    assert results(trace)[0]["answer"] == "b"
    assert results(trace)[1]["answer"] == ""
    assert app.workflow == "chat"
    session_end = [e for e in events(trace) if e["event"] == "session_end"][-1]
    assert session_end["data"]["status"] == "error"
