"""Full-turn tests for apply_patch: permission, trace events and denial."""

import io
import json

from rich.console import Console

from agent_framework.application import Application
from agent_framework.console import AgentConsole
from agent_framework.llm.fake import FakeLLMClient
from agent_framework.telemetry.events import TraceWriter


def call(identifier, name, **arguments):
    return {"id": identifier, "name": name, "arguments": json.dumps(arguments)}


def make(tmp_path, script, mode="allow"):
    path = tmp_path / "script.json"
    path.write_text(json.dumps(script), encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    client = FakeLLMClient(path)
    trace = TraceWriter(tmp_path / "trace.jsonl")
    app = Application(
        ws,
        client,
        trace,
        console=AgentConsole(Console(file=io.StringIO())),
        permission_mode=mode,
        max_iterations=20,
        interactive=False,
    )
    return app, client, trace, ws


def events(trace):
    lines = trace.path.read_text(encoding="utf-8").splitlines()
    return [json.loads(x) for x in lines]


def names(trace):
    return [e["event"] for e in events(trace)]


def results(trace):
    return {e["data"]["id"]: e["data"] for e in events(trace) if e["event"] == "tool_result"}


def patch(identifier, path, old, new):
    return {"tool_calls": [call(identifier, "apply_patch", path=path, old=old, new=new)]}


def test_successful_patch_orders_events_and_records_patch_result(tmp_path):
    app, _, trace, ws = make(
        tmp_path, [patch("p", "note.txt", "first", "second"), {"content": "ok"}]
    )
    (ws / "note.txt").write_bytes(b"first\r\n")
    app.turn("patch")
    assert (ws / "note.txt").read_bytes() == b"second\r\n"
    order = [
        n
        for n in names(trace)
        if n in {"tool_call", "permission_decision", "tool_result", "patch_result"}
    ]
    assert order == ["tool_call", "permission_decision", "tool_result", "patch_result"]
    patch_event = next(e["data"] for e in events(trace) if e["event"] == "patch_result")
    assert isinstance(patch_event["value"], dict)
    assert patch_event["value"]["path"] == "note.txt"
    assert patch_event["value"]["replacements"] == 1
    assert results(trace)["p"]["ok"] is True


def test_repeated_anchor_fails_without_patch_result(tmp_path):
    app, _, trace, ws = make(tmp_path, [patch("p", "t.txt", "a", "b"), {"content": "ok"}])
    (ws / "t.txt").write_bytes(b"a\na\n")
    app.turn("patch")
    assert (ws / "t.txt").read_bytes() == b"a\na\n"
    assert results(trace)["p"]["ok"] is False
    assert "patch_result" not in names(trace)


def test_deny_mode_leaves_bytes_and_records_no_patch_result(tmp_path):
    app, client, trace, ws = make(
        tmp_path, [patch("p", "t.txt", "first", "second"), {"content": "ok"}], mode="deny"
    )
    (ws / "t.txt").write_bytes(b"first\n")
    app.turn("patch")
    assert (ws / "t.txt").read_bytes() == b"first\n"
    assert results(trace)["p"]["error"]["type"] == "permission_denied"
    assert "patch_result" not in names(trace)
    decision = next(e["data"] for e in events(trace) if e["event"] == "permission_decision")
    assert decision["decision"] == "deny"


def test_invalid_call_gets_no_permission_decision(tmp_path):
    app, _, trace, ws = make(tmp_path, [patch("p", "t.txt", "", "x"), {"content": "ok"}])
    (ws / "t.txt").write_bytes(b"first\n")
    app.turn("patch")
    assert results(trace)["p"]["error"]["type"] == "invalid_arguments"
    assert "permission_decision" not in names(trace)
    assert (ws / "t.txt").read_bytes() == b"first\n"
