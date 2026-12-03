"""Chat plan: update_plan, /plan, /reset, and isolation from repair and review."""

import json

from tests.test_chat_review_commands import feed, git_repo
from tests.test_review_mode import events, make

ITEMS = [
    {"step": "Read the check", "status": "completed"},
    {"step": "Fix LEVEL", "status": "in_progress"},
]


def plan_call(identifier="p1", items=None):
    arguments = json.dumps({"items": ITEMS if items is None else items})
    return {"id": identifier, "name": "update_plan", "arguments": arguments}


def plan_events(trace):
    return [e["data"] for e in events(trace) if e["event"] == "plan_update"]


def test_update_plan_stores_items_and_plan_prints_them(tmp_path, monkeypatch, capsys):
    script = [{"tool_calls": [plan_call()]}, {"content": "planned"}]
    app, _client, trace, _ws = make(tmp_path, script, "chat")
    feed(monkeypatch, ["make a plan", "/plan"])
    app.chat()
    out = capsys.readouterr().out
    assert json.dumps(ITEMS) in out
    assert app.plan == ITEMS
    assert plan_events(trace) == [{"id": "p1", "value": {"items": ITEMS}}]


def test_plan_is_empty_without_update(tmp_path, monkeypatch, capsys):
    app, client, trace, _ws = make(tmp_path, [{"content": "x"}], "chat")
    feed(monkeypatch, ["/plan"])
    app.chat()
    assert "[]" in capsys.readouterr().out
    assert client.requests == []
    assert plan_events(trace) == []


def test_each_call_replaces_the_plan(tmp_path, monkeypatch):
    second = [{"step": "Only step", "status": "pending"}]
    script = [
        {"tool_calls": [plan_call("p1")]},
        {"tool_calls": [plan_call("p2", second)]},
        {"content": "done"},
    ]
    app, _client, trace, _ws = make(tmp_path, script, "chat")
    feed(monkeypatch, ["go"])
    app.chat()
    assert app.plan == second
    assert [e["id"] for e in plan_events(trace)] == ["p1", "p2"]


def test_invalid_status_fails_and_keeps_plan(tmp_path, monkeypatch):
    bad = [{"step": "x", "status": "done"}]
    script = [{"tool_calls": [plan_call("p1", bad)]}, {"content": "done"}]
    app, _client, trace, _ws = make(tmp_path, script, "chat")
    feed(monkeypatch, ["go"])
    app.chat()
    assert app.plan == []
    assert plan_events(trace) == []
    failed = [e["data"] for e in events(trace) if e["event"] == "tool_result"]
    assert failed[0]["ok"] is False
    assert failed[0]["error"]["type"] == "invalid_arguments"


def test_reset_clears_the_plan(tmp_path, monkeypatch, capsys):
    script = [{"tool_calls": [plan_call()]}, {"content": "planned"}]
    app, _client, _trace, _ws = make(tmp_path, script, "chat")
    feed(monkeypatch, ["go", "/reset", "/plan"])
    app.chat()
    assert app.plan == []
    assert capsys.readouterr().out.rstrip().splitlines()[-2:][0] == "Conversation reset."


def test_update_plan_is_hidden_and_refused_outside_chat(tmp_path):
    app, _client, _trace, _ws = make(tmp_path, [{"content": "x"}], "chat")
    for workflow in ("repair", "review"):
        app.workflow = workflow
        names = [s["function"]["name"] for s in app._schemas()]
        assert "update_plan" not in names
    app.workflow = "chat"
    assert "update_plan" in [s["function"]["name"] for s in app._schemas()]


def test_update_plan_call_in_repair_is_mode_denied(tmp_path, monkeypatch):
    script = [{"tool_calls": [plan_call()]}, {"content": "a"}, {"content": "b"}]
    app, _client, trace, ws = make(tmp_path, script, "chat")
    (ws / "a.txt").write_text("one\n")
    git_repo(ws)
    feed(monkeypatch, ["/repair fix it"])
    app.chat()
    result = [e["data"] for e in events(trace) if e["event"] == "tool_result"][0]
    assert result["ok"] is False
    assert result["error"]["type"] == "mode_denied"
    assert app.plan == []


def test_repair_leaves_an_existing_plan_untouched(tmp_path, monkeypatch, capsys):
    script = [
        {"tool_calls": [plan_call()]},
        {"content": "planned"},
        {"content": "r"},
        {"content": "r"},
    ]
    app, _client, _trace, ws = make(tmp_path, script, "chat")
    (ws / "a.txt").write_text("one\n")
    git_repo(ws)
    feed(monkeypatch, ["go", "/repair fix it", "/plan"])
    app.chat()
    assert app.plan == ITEMS
    assert app.workflow == "chat"
    assert json.dumps(ITEMS) in capsys.readouterr().out
