import io
import json

import pytest
from rich.console import Console

from agent_framework.application import Application
from agent_framework.console import AgentConsole
from agent_framework.llm.base import (
    LLMError,
    Response,
    ResponseInterrupted,
    StreamChunk,
    Usage,
)
from agent_framework.llm.fake import FakeLLMClient
from agent_framework.telemetry.events import TraceWriter

SCRIPT = [
    {
        "content": "Remembered blue.",
        "chunks": ["Remembered ", "blue."],
        "usage": {"prompt_tokens": 7, "completion_tokens": 3},
    },
    {
        "content": "The colour is blue.",
        "chunks": ["The colour ", "is blue."],
        "usage": {"prompt_tokens": 5, "completion_tokens": 2},
    },
]


def make_script(tmp_path, entries=SCRIPT):
    path = tmp_path / "script.json"
    path.write_text(json.dumps(entries), encoding="utf-8")
    return path


def make_app(tmp_path, client):
    trace = TraceWriter(tmp_path / "trace.jsonl")
    console = AgentConsole(Console(file=io.StringIO()))
    return Application(tmp_path, client, trace, console=console), trace


def events(trace):
    lines = trace.path.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


def names(trace):
    return [event["event"] for event in events(trace)]


class FailingClient:
    def __init__(self, error):
        self.error = error

    def complete(self, messages, tools):
        raise self.error

    def stream(self, messages, tools):
        raise self.error


class InterruptingClient:
    def stream(self, messages, tools):
        def chunks():
            yield StreamChunk(delta="par", usage=Usage(2, 1))
            raise KeyboardInterrupt

        return chunks()


def test_complete_turn_traces_four_events_in_order(tmp_path):
    app, trace = make_app(tmp_path, FakeLLMClient(make_script(tmp_path)))
    response = app.turn("Remember blue.")
    assert response.content == "Remembered blue."
    assert names(trace) == ["user_turn", "context_assembled", "llm_request", "llm_response"]
    user_turn, assembled, request, reply = (event["data"] for event in events(trace))
    assert user_turn == {"text": "Remember blue."}
    assert [layer["name"] for layer in assembled["layers"]] == [
        "system_policy",
        "course_policy",
        "workspace",
        "user_task",
    ]
    assert all(layer["tokens"] > 0 for layer in assembled["layers"])
    assert assembled["message_count"] == 2
    assert assembled["history_messages"] == 0
    assert request == {"message_count": 2, "tool_count": 13}
    assert reply["content"] == "Remembered blue."
    assert reply["usage"] == {"prompt_tokens": 7, "completion_tokens": 3}
    assert reply["tool_calls"] == []
    assert "interrupted" not in reply


def test_second_request_contains_first_question_and_answer(tmp_path):
    client = FakeLLMClient(make_script(tmp_path))
    app, trace = make_app(tmp_path, client)
    app.turn("First question.")
    app.turn("Follow-up question.")
    second = client.requests[1]
    assert [m["role"] for m in second] == ["system", "user", "assistant", "user"]
    assert [m["content"] for m in second[1:]] == [
        "First question.",
        "Remembered blue.",
        "Follow-up question.",
    ]
    assert [m["role"] for m in second].count("system") == 1
    assembled = [e["data"] for e in events(trace) if e["event"] == "context_assembled"]
    assert assembled[1]["message_count"] == 4
    assert assembled[1]["history_messages"] == 2


def test_usage_accumulates_once_per_response(tmp_path):
    app, _ = make_app(tmp_path, FakeLLMClient(make_script(tmp_path)))
    app.turn("one")
    assert app.usage == Usage(7, 3)
    app.turn("two")
    assert app.usage == Usage(12, 5)


def test_streamed_turn_counts_usage_once_and_keeps_history(tmp_path):
    client = FakeLLMClient(make_script(tmp_path))
    app, trace = make_app(tmp_path, client)
    response = app.turn("Stream please.", stream=True)
    assert response.content == "Remembered blue."
    assert app.usage == Usage(7, 3)
    assert app.history == [
        {"role": "user", "content": "Stream please."},
        {"role": "assistant", "content": "Remembered blue."},
    ]
    assert names(trace)[-1] == "llm_response"


def test_answer_is_kept_exactly_including_indentation_and_fences(tmp_path):
    answer = "  Here:\n```python\ndef f(x):\n    return x\n```\n\n"
    path = make_script(tmp_path, [{"content": answer}])
    app, trace = make_app(tmp_path, FakeLLMClient(path))
    assert app.turn("code please").content == answer
    assert app.history[-1] == {"role": "assistant", "content": answer}
    assert events(trace)[-1]["data"]["content"] == answer


def test_task_text_is_sent_exactly_and_untrimmed(tmp_path):
    client = FakeLLMClient(make_script(tmp_path))
    app, _ = make_app(tmp_path, client)
    app.turn("  padded task\n")
    assert client.requests[0][-1] == {"role": "user", "content": "  padded task\n"}


def test_missing_usage_adds_zero(tmp_path):
    path = make_script(tmp_path, [{"content": "no usage"}])
    app, trace = make_app(tmp_path, FakeLLMClient(path))
    app.turn("q")
    assert app.usage == Usage(0, 0)
    assert events(trace)[-1]["data"]["usage"] == {"prompt_tokens": 0, "completion_tokens": 0}


def test_error_before_any_text_keeps_history_and_usage(tmp_path):
    client = FakeLLMClient(make_script(tmp_path, [SCRIPT[0]]))
    app, trace = make_app(tmp_path, client)
    app.turn("first")
    saved_history = [m.copy() for m in app.history]
    with pytest.raises(LLMError):
        app.turn("second")
    assert app.history == saved_history
    assert app.usage == Usage(7, 3)
    assert names(trace)[-3:] == ["user_turn", "context_assembled", "llm_request"]
    assert names(trace).count("llm_response") == 1


def test_error_after_partial_text_traces_interrupted_response(tmp_path):
    partial = Response(content="part", usage=Usage(2, 1))
    app, trace = make_app(tmp_path, FailingClient(LLMError("lost", partial)))
    with pytest.raises(LLMError):
        app.turn("question")
    last = events(trace)[-1]
    assert last["event"] == "llm_response"
    assert last["data"]["content"] == "part"
    assert last["data"]["interrupted"] is True
    assert app.usage == Usage(2, 1)
    assert app.history == []


def test_ctrl_c_during_stream_keeps_prefix_in_trace_not_in_history(tmp_path):
    app, trace = make_app(tmp_path, InterruptingClient())
    with pytest.raises(ResponseInterrupted) as caught:
        app.turn("question", stream=True)
    assert caught.value.response.content == "par"
    last = events(trace)[-1]
    assert last["event"] == "llm_response"
    assert last["data"]["content"] == "par"
    assert last["data"]["interrupted"] is True
    assert last["data"]["usage"] == {"prompt_tokens": 2, "completion_tokens": 1}
    assert app.usage == Usage(2, 1)
    assert app.history == []


def test_failed_question_is_not_resent_after_a_failure(tmp_path):
    client = FakeLLMClient(make_script(tmp_path, [SCRIPT[0], SCRIPT[1]]))
    app, _ = make_app(tmp_path, client)
    app.turn("kept question")
    app.client = FailingClient(LLMError("down"))
    with pytest.raises(LLMError):
        app.turn("lost question")
    app.client = client
    app.turn("later question")
    contents = [m["content"] for m in client.requests[1]]
    assert "lost question" not in contents
    assert contents[1:] == ["kept question", "Remembered blue.", "later question"]


def test_turn_does_not_modify_the_history_list_while_building(tmp_path):
    client = FakeLLMClient(make_script(tmp_path))
    app, _ = make_app(tmp_path, client)
    app.turn("a")
    before = [m.copy() for m in app.history]
    client.requests[0].append({"role": "user", "content": "tamper"})
    assert app.history == before


def test_llm_request_event_never_contains_message_content(tmp_path):
    app, trace = make_app(tmp_path, FakeLLMClient(make_script(tmp_path)))
    app.turn("secret question text")
    request = next(e for e in events(trace) if e["event"] == "llm_request")
    assert set(request["data"]) == {"message_count", "tool_count"}


def feed(monkeypatch, lines):
    iterator = iter(lines)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(iterator))


def test_chat_reset_clears_state_but_keeps_session_and_script_position(tmp_path, monkeypatch):
    client = FakeLLMClient(make_script(tmp_path))
    app, trace = make_app(tmp_path, client)
    feed(monkeypatch, ["Q1", "/reset", "Q2", "/exit"])
    app.chat()
    assert [m["content"] for m in client.requests[1]][1:] == ["Q2"]
    assert app.usage == Usage(5, 2)
    assert app.history[-1]["content"] == "The colour is blue."
    session_ids = {event["session_id"] for event in events(trace)}
    assert len(session_ids) == 1
    assert names(trace)[0] == "session_start"
    assert names(trace)[-1] == "session_end"


def test_chat_continues_after_model_error_and_keeps_earlier_evidence(tmp_path, monkeypatch):
    client = FakeLLMClient(make_script(tmp_path, [SCRIPT[0]]))
    app, trace = make_app(tmp_path, client)
    feed(monkeypatch, ["Q1", "Q2", "/exit"])
    app.chat()
    assert app.usage == Usage(7, 3)
    assert len(app.history) == 2
    assert "error" in names(trace)
    assert events(trace)[-1]["data"] == {"status": "error"}


def test_run_failure_writes_error_result_and_exit_code_one(tmp_path):
    task = tmp_path / "task.md"
    task.write_text("Do it.\n", encoding="utf-8")
    output = tmp_path / "result.json"
    app, trace = make_app(tmp_path, FailingClient(LLMError("endpoint down")))
    assert app.run(task, output) == 1
    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["status"] == "error"
    assert "endpoint down" in result["answer"]
    assert result["usage"] == {"prompt_tokens": 0, "completion_tokens": 0}
    assert names(trace)[-3:] == ["error", "task_result", "session_end"]


def test_run_success_result_and_trace_agree(tmp_path):
    task = tmp_path / "task.md"
    task.write_text("Remember that the colour is blue.\n", encoding="utf-8")
    output = tmp_path / "result.json"
    app, trace = make_app(tmp_path, FakeLLMClient(make_script(tmp_path)))
    assert app.run(task, output) == 0
    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["answer"] == "Remembered blue."
    assert result["usage"] == {"prompt_tokens": 7, "completion_tokens": 3}
    task_result = next(e for e in events(trace) if e["event"] == "task_result")["data"]
    assert task_result["answer"] == result["answer"]
    assert task_result["usage"] == result["usage"]
    user_turn = next(e for e in events(trace) if e["event"] == "user_turn")["data"]
    assert user_turn["text"] == "Remember that the colour is blue.\n"
