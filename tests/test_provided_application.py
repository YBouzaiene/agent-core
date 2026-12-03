"""Exercise the supplied lifecycle with stand-ins for unfinished student boundaries."""

import json
from types import SimpleNamespace

import pytest

from agent_framework.application import Application, build_client
from agent_framework.config import AgentConfig
from agent_framework.llm.base import LLMError, Response, ResponseInterrupted, ToolCall, Usage


class RecordingTrace:
    def __init__(self, path):
        self.path = path
        self.events = []

    def write(self, event, data):
        self.events.append((event, data))
        return {"event": event, "data": data}


@pytest.mark.parametrize("provider", ["fake", "openai-compatible"])
def test_factory_selects_provider_without_exercising_client_todos(tmp_path, monkeypatch, provider):
    seen = []
    client = object()

    def construct(value):
        seen.append(value)
        return client

    monkeypatch.setattr("agent_framework.application.FakeLLMClient", construct)
    monkeypatch.setattr("agent_framework.application.OpenAICompatibleClient", construct)
    config = AgentConfig(provider=provider, fake_script=tmp_path / "script.json")
    assert build_client(config) is client
    assert seen == [config.fake_script if provider == "fake" else config]


@pytest.mark.parametrize("interrupted", [False, True])
def test_response_recording_accumulates_usage_and_marks_only_partial_responses(
    tmp_path, interrupted
):
    trace = RecordingTrace(tmp_path / "trace")
    application = Application(tmp_path, object(), trace)
    application.usage = Usage(5, 2)
    response = Response("prefix", [ToolCall("call-1", "read_file", "{}")], Usage(3, 1))
    application._record_response(response, interrupted=interrupted)
    assert application.usage == Usage(8, 3)
    expected = {
        "content": "prefix",
        "usage": {"prompt_tokens": 3, "completion_tokens": 1},
        "tool_calls": ["call-1"],
    }
    if interrupted:
        expected["interrupted"] = True
    assert trace.events == [("llm_response", expected)]


def test_chat_commands_do_not_call_turn_and_reset_keeps_session(tmp_path, monkeypatch, capsys):
    trace = RecordingTrace(tmp_path / "trace")
    console = object()
    application = Application(tmp_path, object(), trace, console=console, model_name="test-model")
    assert application.console is console
    application.history = [{"role": "user", "content": "old question"}]
    application.usage = Usage(5, 2)
    inputs = iter(["", "/unknown", "/help", "/status", "/reset", "/status", "/trace", "/exit"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(inputs))
    monkeypatch.setattr(
        application, "turn", lambda *args, **kwargs: pytest.fail("command sent to model")
    )
    application.chat()
    output = capsys.readouterr().out
    assert "Unknown command: /unknown" in output
    assert (
        "Commands: /help /status /reset /undo /review /chat /repair TASK /plan "
        "/compact /tdd TASK /trace /exit" in output
    )
    assert str(trace.path) in output
    decoder = json.JSONDecoder()
    first = decoder.raw_decode(output[output.index("{") :])[0]
    last = decoder.raw_decode(output[output.rindex("{") :])[0]
    assert first["model"] == "test-model" and first["context_messages"] == 1
    assert first["prompt_tokens"] == 5 and first["completion_tokens"] == 2
    assert last["context_messages"] == 0 and last["prompt_tokens"] == last["completion_tokens"] == 0
    assert application.history == [] and application.usage == Usage()
    assert trace.events == [
        ("session_start", {"mode": "chat"}),
        ("session_end", {"status": "success"}),
    ]


@pytest.mark.parametrize(
    "failure", [None, ResponseInterrupted(Response("prefix")), LLMError("offline")]
)
def test_chat_continues_after_turn_or_handled_failure(tmp_path, monkeypatch, capsys, failure):
    trace = RecordingTrace(tmp_path / "trace")
    application = Application(tmp_path, SimpleNamespace(), trace)
    calls = []

    def turn(text, *, stream=False):
        calls.append((text, stream))
        if failure:
            raise failure
        return Response("answer")

    monkeypatch.setattr(application, "turn", turn)
    # Whitespace is stripped only to recognise commands; messages are sent as typed.
    inputs = iter([" question ", " /help ", "/exit"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(inputs))
    application.chat()
    output = capsys.readouterr().out
    assert calls == [(" question ", True)] and "Commands:" in output
    status = "error" if isinstance(failure, LLMError) else "success"
    assert trace.events[-1] == ("session_end", {"status": status})
    if isinstance(failure, LLMError):
        assert (
            "error",
            {"message": "offline"},
        ) in trace.events and "Model error: offline" in output
    elif isinstance(failure, ResponseInterrupted):
        assert "Response interrupted" in output


@pytest.mark.parametrize("error,status", [(EOFError, "success"), (KeyboardInterrupt, "error")])
def test_input_termination_closes_session(tmp_path, monkeypatch, error, status):
    def read(prompt):
        raise error

    monkeypatch.setattr("builtins.input", read)
    trace = RecordingTrace(tmp_path / "trace")
    Application(tmp_path, object(), trace).chat()
    assert trace.events == [
        ("session_start", {"mode": "chat"}),
        ("session_end", {"status": status}),
    ]
