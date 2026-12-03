"""Tests for supplied model types and rendering; no student TODOs are exercised."""

import pytest
from rich.console import Console

from agent_framework.console import AgentConsole
from agent_framework.llm.base import (
    LLMError,
    Response,
    ResponseInterrupted,
    StreamChunk,
    ToolCall,
    Usage,
)


def test_usage_addition_preserves_inputs_and_exposes_total():
    first, second = Usage(3, 2), Usage(5, 1)
    combined = first + second
    assert combined == Usage(8, 3)
    assert combined.total_tokens == 11
    assert first == Usage(3, 2) and second == Usage(5, 1)


@pytest.mark.parametrize("content", ["answer", ""])
def test_plain_response_serializes_without_tool_calls(content):
    response = Response(content, usage=Usage(2, 1))
    assert response.as_assistant_message() == {"role": "assistant", "content": content}


def test_tool_call_and_response_serialization():
    # These helpers are supplied for later weeks, even though Week 1 has no tools.
    call = ToolCall("call-1", "read_file", '{"path":"notes.txt"}')
    payload = {
        "id": "call-1",
        "type": "function",
        "function": {"name": "read_file", "arguments": '{"path":"notes.txt"}'},
    }
    assert call.as_message_payload() == payload
    assert Response("answer", [call]).as_assistant_message() == {
        "role": "assistant",
        "content": "answer",
        "tool_calls": [payload],
    }


def test_errors_retain_optional_partial_response():
    partial = Response("received", usage=Usage(2, 1))
    assert LLMError("offline").response is None
    error = LLMError("offline", partial)
    assert str(error) == "offline" and error.response is partial
    interrupted = ResponseInterrupted(partial)
    assert str(interrupted) == "model response interrupted"
    assert interrupted.response is partial


def test_renderer_joins_fragments_and_uses_final_usage_snapshot():
    console = Console(record=True, force_terminal=False)
    call = ToolCall("call-1", "read_file", "{}")
    response = AgentConsole(console).render_stream(
        iter(
            [
                StreamChunk(delta="hello ", usage=Usage(1, 1)),
                StreamChunk(delta="world"),
                StreamChunk(usage=Usage(4, 2), tool_calls=[call]),
            ]
        )
    )
    assert response == Response("hello world", [call], Usage(4, 2))
    assert "hello world" in console.export_text()


def test_renderer_closes_a_completed_generator():
    closed = []

    def chunks():
        try:
            yield StreamChunk(delta="done")
        finally:
            closed.append(True)

    response = AgentConsole(Console(force_terminal=False)).render_stream(chunks())
    assert response == Response("done")
    assert closed == [True]


def test_renderer_preserves_interrupted_prefix_and_closes_generator():
    closed = []

    def chunks():
        try:
            yield StreamChunk(delta="prefix", usage=Usage(2, 1))
            raise KeyboardInterrupt
        finally:
            closed.append(True)

    with pytest.raises(ResponseInterrupted) as caught:
        AgentConsole(Console(force_terminal=False)).render_stream(chunks())
    assert caught.value.response == Response("prefix", usage=Usage(2, 1))
    assert closed == [True]
