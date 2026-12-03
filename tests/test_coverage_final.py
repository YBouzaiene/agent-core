"""Remaining branches: repair tool observation, early-edit refusal, compaction cut."""

import json

from agent_framework.compaction import _cut
from tests.test_chat_review_commands import feed, git_repo
from tests.test_review_mode import events, make


def call(identifier, name, **arguments):
    return {"id": identifier, "name": name, "arguments": json.dumps(arguments)}


def test_repair_without_state_is_not_failed(tmp_path):
    app, _client, _trace, _ws = make(tmp_path, [{"content": "x"}], "chat")
    app.repair = None
    assert app._repair_failed() is False


def test_cut_without_user_message_in_tail_returns_zero():
    history = [{"role": "assistant", "content": str(i)} for i in range(10)]
    assert _cut(history) == 0


def test_repair_refuses_early_edit_then_observes_diff(tmp_path, monkeypatch):
    script = [
        {"tool_calls": [call("early", "apply_patch", path="a.txt", old="one", new="two")]},
        {"tool_calls": [call("diff", "git_diff")]},
        {"content": "done"},
        {"content": "done"},
    ]
    app, _client, trace, ws = make(tmp_path, script, "chat")
    (ws / "a.txt").write_text("one\n")
    git_repo(ws)
    feed(monkeypatch, ["/repair fix a.txt"])
    app.chat()
    results = {e["data"]["id"]: e["data"] for e in events(trace) if e["event"] == "tool_result"}
    assert results["early"]["ok"] is False
    assert results["early"]["error"]["type"] == "mode_denied"
    assert (ws / "a.txt").read_text() == "one\n"
    observed = [e["data"] for e in events(trace) if e["event"] == "git_diff_observation"]
    assert [o["id"] for o in observed] == ["diff"]
