import io
import json

import pytest
from rich.console import Console

from agent_framework.application import Application, IterationLimitReached
from agent_framework.console import AgentConsole
from agent_framework.llm.base import LLMError, ToolCall, Usage
from agent_framework.llm.fake import FakeLLMClient, FakeScriptError
from agent_framework.telemetry.events import TraceWriter


def call(identifier, name, **arguments):
    return {"id": identifier, "name": name, "arguments": json.dumps(arguments)}


def make(tmp_path, script, mode="allow", max_iterations=20, interactive=False):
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
        max_iterations=max_iterations,
        interactive=interactive,
    )
    return app, client, trace, ws


def events(trace):
    lines = trace.path.read_text(encoding="utf-8").splitlines()
    return [json.loads(x) for x in lines]


def results(trace):
    return {e["data"]["id"]: e["data"] for e in events(trace) if e["event"] == "tool_result"}


def tool_messages(client, request):
    return [m for m in client.requests[request] if m["role"] == "tool"]


def decisions(trace):
    return [e["data"]["decision"] for e in events(trace) if e["event"] == "permission_decision"]


def test_fake_script_tool_calls_complete_and_stream(tmp_path):
    entry = {"content": "hi", "tool_calls": [call("c1", "read_file", path="a")]}
    path = tmp_path / "s.json"
    path.write_text(json.dumps([entry, entry]))
    client = FakeLLMClient(path)
    first = client.complete([], [{"x": 1}])
    assert first.content == "hi"
    assert first.tool_calls == [ToolCall("c1", "read_file", '{"path": "a"}')]
    chunks = list(client.stream([], []))
    assert chunks[-1].tool_calls == first.tool_calls
    assert client.tool_requests[0] == [{"x": 1}]


@pytest.mark.parametrize(
    "bad",
    [
        {"id": 1, "name": "n", "arguments": "{}"},
        {"id": "i", "name": None, "arguments": "{}"},
        {"id": "i", "name": "n", "arguments": {}},
    ],
)
def test_fake_script_rejects_non_string_call_fields(tmp_path, bad):
    path = tmp_path / "s.json"
    path.write_text(json.dumps([{"tool_calls": [bad]}]))
    with pytest.raises(FakeScriptError):
        FakeLLMClient(path)


def test_read_then_answer_pairs_every_call_with_one_tool_message(tmp_path):
    script = [
        {
            "tool_calls": [call("r1", "read_file", path="a.txt")],
            "usage": {"prompt_tokens": 3, "completion_tokens": 1},
        },
        {"content": "done", "usage": {"prompt_tokens": 5, "completion_tokens": 2}},
    ]
    app, client, trace, ws = make(tmp_path, script)
    (ws / "a.txt").write_text("hello\n")
    response = app.turn("read it")
    assert response.content == "done"
    assert app.usage == Usage(8, 3) and app.iterations == 2
    second = client.requests[1]
    assert [m["role"] for m in second] == ["system", "user", "assistant", "tool"]
    assert second[2]["content"] is None and second[2]["tool_calls"][0]["id"] == "r1"
    assert second[3]["tool_call_id"] == "r1"
    assert json.loads(second[3]["content"]) == {
        "ok": True,
        "result": {"path": "a.txt", "content": "hello\n"},
    }
    assert [m["role"] for m in app.history] == ["user", "assistant", "tool", "assistant"]
    assert [e["event"] for e in events(trace)] == [
        "user_turn",
        "context_assembled",
        "llm_request",
        "llm_response",
        "tool_call",
        "tool_result",
        "llm_request",
        "llm_response",
    ]
    requests = [e["data"] for e in events(trace) if e["event"] == "llm_request"]
    assert all(r["tool_count"] == 13 for r in requests)
    assert [r["message_count"] for r in requests] == [2, 4]
    names = [t["function"]["name"] for t in client.tool_requests[0]]
    assert names == [
        "read_file",
        "list_files",
        "write_file",
        "search_text",
        "list_symbols",
        "view_symbol",
        "run_command",
        "apply_patch",
        "move_path",
        "remove_path",
        "git_status",
        "git_diff",
        "update_plan",
    ]


def test_response_text_is_kept_next_to_calls(tmp_path):
    script = [{"content": "looking", "tool_calls": [call("l", "list_files")]}, {"content": "ok"}]
    app, client, _, _ = make(tmp_path, script)
    app.turn("go")
    assert client.requests[1][2]["content"] == "looking"


def test_mixed_batch_runs_in_order_and_recovers(tmp_path):
    script = [
        {
            "tool_calls": [
                {"id": "bad-json", "name": "read_file", "arguments": "{oops"},
                call("unknown", "nope"),
                call("missing", "write_file", path="x.txt"),
                call("escape", "read_file", path="../x"),
                call("good", "write_file", path="ok.txt", content="fine\n"),
                call("list", "list_files"),
            ]
        },
        {"content": "done"},
    ]
    app, client, trace, ws = make(tmp_path, script)
    app.turn("batch")
    messages = tool_messages(client, 1)
    ids = [m["tool_call_id"] for m in messages]
    assert ids == ["bad-json", "unknown", "missing", "escape", "good", "list"]
    payloads = [json.loads(m["content"]) for m in messages]
    assert [p["ok"] for p in payloads] == [False, False, False, False, True, True]
    assert [p["error"]["type"] for p in payloads[:4]] == [
        "invalid_arguments",
        "unknown_tool",
        "invalid_arguments",
        "invalid_arguments",
    ]
    assert (ws / "ok.txt").read_text() == "fine\n"
    assert not (ws / "x.txt").exists()
    decided = [e["data"]["id"] for e in events(trace) if e["event"] == "permission_decision"]
    assert decided == ["good"]
    assert payloads[5]["result"] == ["ok.txt"]


def test_tool_result_trace_matches_the_model_message(tmp_path):
    script = [{"tool_calls": [call("r", "read_file", path="big.txt")]}, {"content": "ok"}]
    app, client, trace, ws = make(tmp_path, script)
    (ws / "big.txt").write_text("y" * 30000)
    app.turn("read")
    message = tool_messages(client, 1)[0]["content"]
    data = results(trace)["r"]
    assert data["content"] == message and len(message) <= 12000
    assert json.loads(message)["truncated"] is True
    assert data["arguments"] == {"path": "big.txt"} and data["tool"] == "read_file"


def test_tool_error_from_a_failing_tool_is_reported(tmp_path):
    script = [{"tool_calls": [call("r", "read_file", path="missing.txt")]}, {"content": "ok"}]
    app, client, trace, _ = make(tmp_path, script)
    app.turn("read")
    data = results(trace)["r"]
    assert data["ok"] is False and data["error"]["type"] == "tool_error"
    assert json.loads(tool_messages(client, 1)[0]["content"])["error"]["type"] == "tool_error"


def test_deny_mode_does_not_write_and_reports_permission_denied(tmp_path):
    script = [
        {"tool_calls": [call("w", "write_file", path="n.txt", content="x")]},
        {"content": "ok"},
    ]
    app, client, trace, ws = make(tmp_path, script, mode="deny")
    app.turn("write")
    assert not (ws / "n.txt").exists()
    decision = next(e["data"] for e in events(trace) if e["event"] == "permission_decision")
    assert decision["decision"] == "deny" and decision["id"] == "w"
    assert decision["tool"] == "write_file"
    content = json.loads(tool_messages(client, 1)[0]["content"])
    assert content["error"]["type"] == "permission_denied"
    assert results(trace)["w"]["error"]["type"] == "permission_denied"


def test_prompt_mode_in_run_denies_without_stdin(tmp_path, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *a: pytest.fail("stdin was read"))
    script = [
        {"tool_calls": [call("w", "write_file", path="n.txt", content="x")]},
        {"content": "ok"},
    ]
    app, _, _, ws = make(tmp_path, script, mode="prompt", interactive=False)
    app.turn("write")
    assert not (ws / "n.txt").exists()


def test_allow_mode_writes_and_orders_events(tmp_path):
    script = [
        {"tool_calls": [call("w", "write_file", path="n.txt", content="x")]},
        {"content": "ok"},
    ]
    app, _, trace, ws = make(tmp_path, script)
    app.turn("write")
    assert (ws / "n.txt").read_text() == "x"
    names = [e["event"] for e in events(trace)]
    assert (
        names.index("tool_call") < names.index("permission_decision") < names.index("tool_result")
    )
    assert names.count("permission_decision") == 1


def prompt_app(tmp_path, monkeypatch, answers, script):
    iterator = iter(answers)
    monkeypatch.setattr("builtins.input", lambda *a: next(iterator))
    return make(tmp_path, script, mode="prompt", interactive=True)


WRITE_ORIG = [
    {"tool_calls": [call("w", "write_file", path="orig.txt", content="old")]},
    {"content": "ok"},
]


def test_prompt_allow_executes(tmp_path, monkeypatch):
    app, _, trace, ws = prompt_app(tmp_path, monkeypatch, ["a"], WRITE_ORIG)
    app.turn("write")
    assert (ws / "orig.txt").read_text() == "old"
    assert decisions(trace) == ["allow"]


def test_prompt_modify_runs_only_the_replacement(tmp_path, monkeypatch):
    replacement = json.dumps({"path": "new.txt", "content": "new"})
    app, _, trace, ws = prompt_app(tmp_path, monkeypatch, ["m", replacement], WRITE_ORIG)
    app.turn("write")
    assert not (ws / "orig.txt").exists()
    assert (ws / "new.txt").read_text() == "new"
    assert results(trace)["w"]["arguments"] == {"path": "new.txt", "content": "new"}
    assert decisions(trace) == ["modify"]


@pytest.mark.parametrize(
    "replacement",
    [
        "{not json",
        '{"path": "m.txt", "content": 42}',
        '{"path": "m.txt"}',
        '{"path": "../esc.txt", "content": "x"}',
        "[1]",
    ],
)
def test_invalid_modification_runs_nothing(tmp_path, monkeypatch, replacement):
    app, client, trace, ws = prompt_app(tmp_path, monkeypatch, ["m", replacement], WRITE_ORIG)
    app.turn("write")
    assert list(ws.iterdir()) == []
    assert not (tmp_path / "esc.txt").exists()
    assert results(trace)["w"]["ok"] is False
    assert json.loads(tool_messages(client, 1)[0]["content"])["ok"] is False
    assert decisions(trace) == ["modify"]


def test_empty_prompt_answer_denies(tmp_path, monkeypatch):
    app, _, trace, ws = prompt_app(tmp_path, monkeypatch, [""], WRITE_ORIG)
    app.turn("write")
    assert not (ws / "orig.txt").exists()
    assert results(trace)["w"]["error"]["type"] == "permission_denied"


def loop_script(count):
    return [
        {"tool_calls": [call(f"c{i}", "write_file", path=f"f{i}.txt", content="x")]}
        for i in range(count)
    ]


def test_limit_runs_last_permitted_calls_then_stops(tmp_path):
    app, client, trace, ws = make(tmp_path, loop_script(6), max_iterations=2)
    with pytest.raises(IterationLimitReached):
        app.turn("loop")
    assert sorted(p.name for p in ws.iterdir()) == ["f0.txt", "f1.txt"]
    assert len(client.requests) == 2 and app.iterations == 2
    assert [e["event"] for e in events(trace)].count("llm_request") == 2
    assert len(results(trace)) == 2


def test_run_reports_max_iterations_and_exit_code_one(tmp_path):
    app, _, trace, _ = make(tmp_path, loop_script(6), max_iterations=3)
    task = tmp_path / "task.md"
    task.write_text("loop")
    out = tmp_path / "result.json"
    assert app.run(task, out) == 1
    result = json.loads(out.read_text())
    assert result["status"] == "max_iterations" and result["iterations"] == 3
    trace_events = events(trace)
    assert trace_events[-1]["data"] == {"status": "max_iterations"}
    task_result = next(e for e in trace_events if e["event"] == "task_result")
    assert task_result["data"]["status"] == "max_iterations"


def test_run_success_counts_iterations(tmp_path):
    script = [{"tool_calls": [call("l", "list_files")]}, {"content": "fin"}]
    app, _, _, _ = make(tmp_path, script)
    task = tmp_path / "task.md"
    task.write_text("go")
    out = tmp_path / "result.json"
    assert app.run(task, out) == 0
    result = json.loads(out.read_text())
    assert result["status"] == "success" and result["iterations"] == 2
    assert result["answer"] == "fin"


def test_limit_counts_each_chat_turn_from_zero(tmp_path):
    script = [
        {"tool_calls": [call("a", "list_files")]},
        {"content": "one"},
        {"tool_calls": [call("b", "list_files")]},
        {"content": "two"},
    ]
    app, _, _, _ = make(tmp_path, script, max_iterations=2)
    assert app.turn("first").content == "one"
    assert app.turn("second").content == "two"


def test_model_failure_after_a_tool_exchange_keeps_completed_messages(tmp_path):
    app, _, trace, _ = make(tmp_path, [{"tool_calls": [call("l", "list_files")]}])
    with pytest.raises(FakeScriptError):
        app.turn("go")
    assert [m["role"] for m in app.history] == ["user", "assistant", "tool"]
    assert [e["event"] for e in events(trace)].count("llm_request") == 2


def test_request_failure_before_any_exchange_keeps_nothing(tmp_path):
    app, _, _, _ = make(tmp_path, [{"content": "ok"}])
    app.turn("one")
    with pytest.raises(LLMError):
        app.turn("two")
    assert [m["content"] for m in app.history] == ["one", "ok"]


def test_streamed_turn_with_tool_calls(tmp_path):
    script = [
        {"tool_calls": [call("l", "list_files")], "chunks": ["so", "me"]},
        {"content": "end"},
    ]
    app, client, _, _ = make(tmp_path, script)
    assert app.turn("go", stream=True).content == "end"
    assert tool_messages(client, 1)[0]["tool_call_id"] == "l"


def test_chat_reports_iteration_limit_and_continues(tmp_path, monkeypatch, capsys):
    app, _, trace, _ = make(tmp_path, loop_script(4), max_iterations=1)
    lines = iter(["loop", "/exit"])
    monkeypatch.setattr("builtins.input", lambda *a: next(lines))
    app.chat()
    assert "Iteration limit reached" in capsys.readouterr().out
    assert events(trace)[-1]["data"] == {"status": "success"}


def test_iteration_limit_keeps_completed_exchanges_in_history(tmp_path):
    app, _, _, _ = make(tmp_path, loop_script(3), max_iterations=1)
    with pytest.raises(IterationLimitReached):
        app.turn("loop")
    assert [m["role"] for m in app.history] == ["user", "assistant", "tool"]


def test_failure_while_running_calls_drops_the_unpaired_assistant_message(tmp_path):
    app, _, _, _ = make(tmp_path, loop_script(3))

    def boom(call):
        raise LLMError("interrupted during a tool call")

    app._run_call = boom
    with pytest.raises(LLMError):
        app.turn("go")
    assert app.history == []


def test_prompt_modify_without_preview(tmp_path, monkeypatch):
    replacement = json.dumps({"path": "new.txt", "content": "new"})
    app, _, trace, ws = prompt_app(tmp_path, monkeypatch, ["m", replacement], WRITE_ORIG)
    monkeypatch.setattr(app, "_shows_preview", lambda: False)
    app.turn("write")
    assert (ws / "new.txt").read_text() == "new"
    assert decisions(trace) == ["modify"]
