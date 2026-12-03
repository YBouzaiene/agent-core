"""Review mode: no editing tools offered, edits fail before permission, workflow traced."""

import io
import json

from rich.console import Console

from agent_framework.application import Application
from agent_framework.console import AgentConsole
from agent_framework.llm.fake import FakeLLMClient
from agent_framework.telemetry.events import TraceWriter

EDITING = {"apply_patch", "write_file", "move_path", "remove_path"}


def call(identifier, name, **arguments):
    return {"id": identifier, "name": name, "arguments": json.dumps(arguments)}


def make(tmp_path, script, workflow):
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
        permission_mode="allow",
        interactive=False,
        workflow=workflow,
    )
    return app, client, trace, ws


def events(trace):
    lines = trace.path.read_text(encoding="utf-8").splitlines()
    return [json.loads(x) for x in lines]


def edit_script():
    return [
        {"tool_calls": [call("r", "read_file", path="a.txt")]},
        {"tool_calls": [call("e", "apply_patch", path="a.txt", old="one", new="two")]},
        {"content": "done"},
    ]


def test_review_offers_no_editing_tools_on_every_request(tmp_path):
    app, client, trace, ws = make(tmp_path, edit_script(), "review")
    (ws / "a.txt").write_bytes(b"one\n")
    app.turn("review")
    assert len(client.tool_requests) == 3
    for tools in client.tool_requests:
        names = {t["function"]["name"] for t in tools}
        assert not names & EDITING
        assert {"read_file", "git_status", "git_diff", "run_command"} <= names


def test_edit_in_review_fails_without_decision_and_keeps_bytes(tmp_path):
    app, _, trace, ws = make(tmp_path, edit_script(), "review")
    (ws / "a.txt").write_bytes(b"one\r\n")
    app.turn("review")
    assert (ws / "a.txt").read_bytes() == b"one\r\n"
    done = [e["data"] for e in events(trace) if e["event"] == "tool_result"]
    edit = next(d for d in done if d["id"] == "e")
    assert edit["ok"] is False and edit["error"]["type"] == "mode_denied"
    assert not [e for e in events(trace) if e["event"] == "permission_decision"]


def test_same_edit_in_chat_mode_succeeds(tmp_path):
    app, client, trace, ws = make(tmp_path, edit_script(), "chat")
    (ws / "a.txt").write_bytes(b"one\n")
    app.turn("edit")
    assert (ws / "a.txt").read_bytes() == b"two\n"
    names = {t["function"]["name"] for t in client.tool_requests[0]}
    assert EDITING <= names


def test_run_records_workflow_in_session_start(tmp_path):
    app, _, trace, ws = make(tmp_path, [{"content": "ok"}], "review")
    task = tmp_path / "task.md"
    task.write_text("review it")
    app.run(task, tmp_path / "result.json")
    start = next(e["data"] for e in events(trace) if e["event"] == "session_start")
    assert start == {"mode": "run", "workflow": "review"}
