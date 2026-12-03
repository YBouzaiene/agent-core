"""Chat-level tests: /undo after patch, move and removal, conflicts and /reset."""

import io
import json
import stat

from rich.console import Console

from agent_framework.application import Application
from agent_framework.console import AgentConsole
from agent_framework.llm.fake import FakeLLMClient
from agent_framework.telemetry.events import TraceWriter


def call(identifier, name, **arguments):
    return {"id": identifier, "name": name, "arguments": json.dumps(arguments)}


def session(tmp_path, monkeypatch, script, inputs, mode="allow"):
    path = tmp_path / "script.json"
    path.write_text(json.dumps(script), encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    trace = TraceWriter(tmp_path / "trace.jsonl")
    app = Application(
        ws,
        FakeLLMClient(path),
        trace,
        console=AgentConsole(Console(file=io.StringIO())),
        permission_mode=mode,
        interactive=False,
    )
    lines = iter(inputs)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(lines))
    return app, trace, ws


def undo_events(trace):
    lines = trace.path.read_text(encoding="utf-8").splitlines()
    return [json.loads(x)["data"] for x in lines if json.loads(x)["event"] == "undo"]


def patch_script(old="first", new="second"):
    return [
        {"tool_calls": [call("p", "apply_patch", path="a.txt", old=old, new=new)]},
        {"content": "done"},
    ]


def test_undo_restores_patched_bytes_and_mode(tmp_path, monkeypatch, capsys):
    app, trace, ws = session(tmp_path, monkeypatch, patch_script(), ["edit", "/undo", "/exit"])
    (ws / "a.txt").write_bytes(b"first\r\n")
    (ws / "a.txt").chmod(0o751)
    app.chat()
    assert (ws / "a.txt").read_bytes() == b"first\r\n"
    assert stat.S_IMODE((ws / "a.txt").stat().st_mode) == 0o751
    assert undo_events(trace) == [{"restored": True}]


def test_later_write_is_reported_as_conflict(tmp_path, monkeypatch, capsys):
    app, trace, ws = session(tmp_path, monkeypatch, patch_script(), ["edit", "/undo", "/exit"])
    (ws / "a.txt").write_bytes(b"first\n")
    original = app._run_call

    def run_then_overwrite(tool_call):
        message = original(tool_call)
        (ws / "a.txt").write_bytes(b"later\n")
        return message

    app._run_call = run_then_overwrite
    app.chat()
    assert (ws / "a.txt").read_bytes() == b"later\n"
    assert "conflict" in capsys.readouterr().out.lower()
    assert undo_events(trace) == []


def test_move_undo_conflicts_when_source_is_reoccupied(tmp_path, monkeypatch, capsys):
    script = [
        {"tool_calls": [call("m", "move_path", path="a.txt", destination="b.txt")]},
        {"content": "done"},
    ]
    app, trace, ws = session(tmp_path, monkeypatch, script, ["move", "/exit"])
    (ws / "a.txt").write_bytes(b"x\n")
    app.chat()
    (ws / "a.txt").write_bytes(b"new\n")
    assert app.undo.undo().restored is False
    assert (ws / "a.txt").read_bytes() == b"new\n"
    assert (ws / "b.txt").read_bytes() == b"x\n"


def test_move_undo_restores_source(tmp_path, monkeypatch, capsys):
    script = [
        {"tool_calls": [call("m", "move_path", path="a.txt", destination="b.txt")]},
        {"content": "done"},
    ]
    app, trace, ws = session(tmp_path, monkeypatch, script, ["move", "/undo", "/exit"])
    (ws / "a.txt").write_bytes(b"x\n")
    app.chat()
    assert (ws / "a.txt").read_bytes() == b"x\n"
    assert not (ws / "b.txt").exists()
    assert undo_events(trace) == [{"restored": True}]


def test_removal_undo_restores_bytes_and_mode(tmp_path, monkeypatch, capsys):
    script = [{"tool_calls": [call("r", "remove_path", path="a.txt")]}, {"content": "done"}]
    app, trace, ws = session(tmp_path, monkeypatch, script, ["remove", "/undo", "/exit"])
    (ws / "a.txt").write_bytes(b"data\n")
    (ws / "a.txt").chmod(0o640)
    app.chat()
    assert (ws / "a.txt").read_bytes() == b"data\n"
    assert stat.S_IMODE((ws / "a.txt").stat().st_mode) == 0o640


def test_reset_clears_undo_stack_but_not_files(tmp_path, monkeypatch, capsys):
    app, trace, ws = session(
        tmp_path, monkeypatch, patch_script(), ["edit", "/reset", "/undo", "/exit"]
    )
    (ws / "a.txt").write_bytes(b"first\n")
    app.chat()
    assert (ws / "a.txt").read_bytes() == b"second\n"
    assert "Nothing to undo" in capsys.readouterr().out
    assert undo_events(trace) == []


def test_denied_call_records_nothing(tmp_path, monkeypatch, capsys):
    app, trace, ws = session(tmp_path, monkeypatch, patch_script(), ["edit", "/exit"], mode="deny")
    (ws / "a.txt").write_bytes(b"first\n")
    app.chat()
    assert app.undo.changes == []
    assert (ws / "a.txt").read_bytes() == b"first\n"


def test_failed_call_records_nothing(tmp_path, monkeypatch, capsys):
    app, trace, ws = session(tmp_path, monkeypatch, patch_script(old="absent"), ["edit", "/exit"])
    (ws / "a.txt").write_bytes(b"first\n")
    app.chat()
    assert app.undo.changes == []
    assert (ws / "a.txt").read_bytes() == b"first\n"
