"""Permission prompt: unified-diff preview, deny, modify and validation order."""

import io
import json

from rich.console import Console

from agent_framework.application import Application
from agent_framework.console import AgentConsole
from agent_framework.llm.fake import FakeLLMClient
from agent_framework.telemetry.events import TraceWriter


def call(identifier, name, **arguments):
    return {"id": identifier, "name": name, "arguments": json.dumps(arguments)}


def session(tmp_path, monkeypatch, script, answers):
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
        permission_mode="prompt",
        interactive=True,
    )
    lines = iter(answers)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(lines))
    return app, trace, ws


def events(trace):
    lines = trace.path.read_text(encoding="utf-8").splitlines()
    return [json.loads(x) for x in lines]


def patch_script(**arguments):
    return [{"tool_calls": [call("p", "apply_patch", **arguments)]}, {"content": "ok"}]


PATCH = {"path": "a.py", "old": "return 1", "new": "return 2"}
SOURCE = b"def f():\n    return 1\n"


def test_prompt_shows_arguments_and_unified_diff_before_decision(tmp_path, monkeypatch, capsys):
    app, trace, ws = session(tmp_path, monkeypatch, patch_script(**PATCH), ["d"])
    (ws / "a.py").write_bytes(SOURCE)
    app.turn("go")
    out = capsys.readouterr().out
    assert "--- a.py" in out and "+++ a.py" in out and "@@" in out
    assert "-    return 1" in out and "+    return 2" in out
    assert out.count("a.py") >= 2
    assert out.count("return 1") >= 2 and out.count("return 2") >= 2
    assert (ws / "a.py").read_bytes() == SOURCE


def test_deny_changes_nothing_and_reports_permission_denied(tmp_path, monkeypatch, capsys):
    app, trace, ws = session(tmp_path, monkeypatch, patch_script(**PATCH), ["d"])
    (ws / "a.py").write_bytes(SOURCE)
    app.turn("go")
    assert (ws / "a.py").read_bytes() == SOURCE
    result = next(e["data"] for e in events(trace) if e["event"] == "tool_result")
    assert result["ok"] is False and result["error"]["type"] == "permission_denied"


def test_allow_applies_the_patch(tmp_path, monkeypatch, capsys):
    app, trace, ws = session(tmp_path, monkeypatch, patch_script(**PATCH), ["a"])
    (ws / "a.py").write_bytes(SOURCE)
    app.turn("go")
    assert (ws / "a.py").read_bytes() == b"def f():\n    return 2\n"


def test_modify_runs_only_revised_arguments_and_shows_revised_diff(tmp_path, monkeypatch, capsys):
    revised = {"path": "a.py", "old": "return 1", "new": "return 3"}
    app, trace, ws = session(
        tmp_path, monkeypatch, patch_script(**PATCH), ["m", json.dumps(revised)]
    )
    (ws / "a.py").write_bytes(SOURCE)
    app.turn("go")
    out = capsys.readouterr().out
    assert (ws / "a.py").read_bytes() == b"def f():\n    return 3\n"
    assert "Approved operation after modification" in out
    assert "+    return 3" in out
    decisions = [
        e["data"]["decision"] for e in events(trace) if e["event"] == "permission_decision"
    ]
    assert decisions == ["modify"]


def test_invalid_modification_is_not_executed(tmp_path, monkeypatch, capsys):
    bad = {"path": "a.py", "old": "return 1", "new": "return ("}
    app, trace, ws = session(tmp_path, monkeypatch, patch_script(**PATCH), ["m", json.dumps(bad)])
    (ws / "a.py").write_bytes(SOURCE)
    app.turn("go")
    result = next(e["data"] for e in events(trace) if e["event"] == "tool_result")
    assert result["ok"] is False
    assert (ws / "a.py").read_bytes() == SOURCE
    assert "Approved operation" not in capsys.readouterr().out


def test_invalid_call_prints_no_prompt_and_has_no_decision(tmp_path, monkeypatch, capsys):
    app, trace, ws = session(tmp_path, monkeypatch, patch_script(path="a.py", old="", new="x"), [])
    (ws / "a.py").write_bytes(SOURCE)
    app.turn("go")
    assert "Tool: apply_patch" not in capsys.readouterr().out
    assert not [e for e in events(trace) if e["event"] == "permission_decision"]


def test_identical_old_and_new_is_rejected_before_permission(tmp_path, monkeypatch, capsys):
    app, trace, ws = session(
        tmp_path, monkeypatch, patch_script(path="a.py", old="return 1", new="return 1"), []
    )
    (ws / "a.py").write_bytes(SOURCE)
    app.turn("go")
    result = next(e["data"] for e in events(trace) if e["event"] == "tool_result")
    assert result["error"]["type"] == "invalid_arguments"
    assert not [e for e in events(trace) if e["event"] == "permission_decision"]


def test_move_prompt_shows_exact_arguments_without_diff(tmp_path, monkeypatch, capsys):
    script = [
        {"tool_calls": [call("m", "move_path", path="a.txt", destination="b.txt")]},
        {"content": "ok"},
    ]
    app, trace, ws = session(tmp_path, monkeypatch, script, ["d"])
    (ws / "a.txt").write_bytes(b"x\n")
    app.turn("go")
    out = capsys.readouterr().out
    assert '"destination": "b.txt"' in out and "---" not in out
    assert (ws / "a.txt").exists() and not (ws / "b.txt").exists()
