"""TDD in the application: edit gate, one reminder, failure status and /tdd in chat."""

import json

from tests.test_chat_review_commands import feed
from tests.test_review_mode import call, events, make

CMD = ["python3", "-m", "unittest", "discover", "-s", "tests", "-q"]
IDENTITY = "def limit_value(value):\n    return value\n"
TEST = (
    "import unittest\nfrom src.bounds import limit_value\n\n\n"
    "class T(unittest.TestCase):\n    def test_a(self):\n"
    "        self.assertEqual(limit_value(11), 8)\n"
)


def setup(ws):
    (ws / "src").mkdir(exist_ok=True)
    (ws / "src" / "bounds.py").write_text(IDENTITY)


def cycle():
    return [
        {"tool_calls": [call("t", "write_file", path="tests/test_a.py", content=TEST)]},
        {"tool_calls": [call("r", "run_command", arguments=CMD, purpose="verification")]},
        {
            "tool_calls": [
                call(
                    "i",
                    "apply_patch",
                    path="src/bounds.py",
                    old="return value",
                    new="return min(value, 8)",
                )
            ]
        },
        {"tool_calls": [call("g", "run_command", arguments=CMD, purpose="verification")]},
    ]


def run_task(tmp_path, script, text="Add the limit."):
    app, client, trace, ws = make(tmp_path, script, "tdd")
    setup(ws)
    task = tmp_path / "task.md"
    task.write_text(text, encoding="utf-8")
    output = tmp_path / "result.json"
    code = app.run(task, output)
    return code, json.loads(output.read_text()), app, client, trace, ws


def results(trace):
    return [e["data"] for e in events(trace) if e["event"] == "task_result"]


def test_early_implementation_edit_is_denied_and_the_task_fails(tmp_path):
    patch = call("e", "apply_patch", path="src/bounds.py", old="return value", new="return 8")
    code, result, _app, _client, trace, ws = run_task(
        tmp_path, [{"tool_calls": [patch]}, {"content": "done"}]
    )
    errors = [e["data"] for e in events(trace) if e["event"] == "tool_result"]
    assert errors[0]["error"]["type"] == "mode_denied"
    assert (ws / "src" / "bounds.py").read_text() == IDENTITY
    assert code == 1 and result["status"] == "failure"


def test_complete_cycle_succeeds(tmp_path):
    code, result, app, _client, _trace, ws = run_task(tmp_path, [*cycle(), {"content": "done"}])
    assert code == 0 and result["status"] == "success"
    assert "min(value, 8)" in (ws / "src" / "bounds.py").read_text()
    assert app.tdd.cycles == 1


def test_missing_cycle_is_reminded_once_then_fails(tmp_path):
    script = [*cycle(), {"content": "done"}, {"content": "done again"}]
    code, result, _app, client, _trace, _ws = run_task(tmp_path, script, "Use two cycles.")
    assert code == 1 and result["status"] == "failure"
    assert len(client.requests) == 6
    assert "1 test-first cycle(s) remain" in client.requests[-1][-1]["content"]


def test_chat_tdd_without_text_prints_usage(tmp_path, monkeypatch, capsys):
    app, client, trace, _ws = make(tmp_path, [{"content": "x"}], "chat")
    feed(monkeypatch, ["/tdd", "/tdd   "])
    app.chat()
    assert capsys.readouterr().out.count("Usage: /tdd TASK") == 2
    assert client.requests == [] and results(trace) == []


def test_chat_tdd_failure_then_ordinary_chat(tmp_path, monkeypatch):
    app, client, trace, _ws = make(tmp_path, [{"content": "x"}, {"content": "plain"}], "chat")
    feed(monkeypatch, ["/tdd add the limit", "hello"])
    app.chat()
    assert results(trace) == [{"status": "failure", "answer": "x"}]
    assert app.workflow == "chat" and app.tdd is None
    assert client.requests[-1][-1]["content"] == "hello"


def test_chat_tdd_success(tmp_path, monkeypatch):
    script = [*cycle(), {"content": "all done"}, {"content": "plain"}]
    app, client, trace, ws = make(tmp_path, script, "chat")
    setup(ws)
    feed(monkeypatch, ["/tdd add the limit", "hello"])
    app.chat()
    assert results(trace) == [{"status": "success", "answer": "all done"}]
    assert app.workflow == "chat"


def test_chat_tdd_model_error_ends_the_session_with_error(tmp_path, monkeypatch):
    app, _client, trace, _ws = make(tmp_path, [{"content": "x"}], "chat")
    feed(monkeypatch, ["/tdd first task", "/tdd second task"])
    app.chat()
    statuses = [item["status"] for item in results(trace)]
    assert statuses == ["failure", "error"]
    end = [e["data"] for e in events(trace) if e["event"] == "session_end"][-1]
    assert end["status"] == "error"
