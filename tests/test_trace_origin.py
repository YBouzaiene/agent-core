"""Trace origin: model tool results are marked origin 'model'."""

import json

from tests.test_review_mode import events, make


def test_model_tool_result_has_model_origin(tmp_path, monkeypatch):
    script = [
        {
            "content": "",
            "tool_calls": [
                {"id": "c1", "name": "list_files", "arguments": json.dumps({})},
            ],
        },
        {"content": "done"},
    ]
    app, _client, trace, _ws = make(tmp_path, script, "chat")
    monkeypatch.setattr("builtins.input", lambda prompt: "")
    app.turn("list files")
    results = [e["data"] for e in events(trace) if e["event"] == "tool_result"]
    assert [r["id"] for r in results] == ["c1"]
    assert results[0]["origin"] == "model"
