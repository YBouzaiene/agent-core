"""Gemma text tool calls at the HTTP client: complete and streamed replies."""

from agent_framework.llm.base import ToolCall
from agent_framework.llm.tool_text import ToolCallTextParser, parse_tool_call
from tests.test_openai_client import make_client, reply, server, text_event  # noqa: F401

VALID = '<|tool_call>call:read_file{path:<|"|>target.txt<|"|>}<tool_call|>'
MALFORMED = "<|tool_call>call:read_file{path:broken}<tool_call|>"
INCOMPLETE = '<|tool_call>call:read_file{path:<|"|>target.txt'
ARGS = '{"path":"target.txt"}'


def stream_plan(*texts):
    return {"sse": [text_event(t) for t in texts] + ["[DONE]"]}


def test_complete_reply_valid_call_is_converted(server):  # noqa: F811
    server.plans.append(reply("Inspecting. " + VALID))
    response = make_client(server.base_url).complete([], [])
    assert response.content == "Inspecting. "
    assert response.tool_calls == [ToolCall("text-call-1", "read_file", ARGS)]


def test_complete_reply_malformed_and_incomplete_stay_text(server):  # noqa: F811
    client = make_client(server.base_url)
    server.plans.append(reply("a " + MALFORMED))
    first = client.complete([], [])
    server.plans.append(reply("b " + INCOMPLETE))
    second = client.complete([], [])
    assert (first.content, first.tool_calls) == ("a " + MALFORMED, [])
    assert (second.content, second.tool_calls) == ("b " + INCOMPLETE, [])


def test_ids_stay_unique_across_replies(server):  # noqa: F811
    client = make_client(server.base_url)
    server.plans.append(reply(VALID))
    server.plans.append(reply(VALID))
    ids = [client.complete([], []).tool_calls[0].id for _ in range(2)]
    assert ids == ["text-call-1", "text-call-2"]


def test_native_call_takes_precedence_in_complete(server):  # noqa: F811
    body = {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": VALID,
                    "tool_calls": [
                        {
                            "id": "n1",
                            "type": "function",
                            "function": {"name": "list_files", "arguments": "{}"},
                        }
                    ],
                }
            }
        ]
    }
    server.plans.append({"json": body})
    response = make_client(server.base_url).complete([], [])
    assert response.tool_calls == [ToolCall("n1", "list_files", "{}")]
    assert response.content == VALID


def test_stream_split_markers_become_one_call(server):  # noqa: F811
    parts = (
        "Inspecting. <|too",
        'l_call>call:read_file{path:<|"|>tar',
        'get.txt<|"|>}<tool_call|>',
    )
    server.plans.append(stream_plan(*parts))
    chunks = list(make_client(server.base_url).stream([], []))
    text = "".join(c.delta for c in chunks)
    calls = [call for c in chunks if c.tool_calls for call in c.tool_calls]
    assert text == "Inspecting. "
    assert calls == [ToolCall("text-call-1", "read_file", ARGS)]


def test_stream_malformed_and_incomplete_stay_visible(server):  # noqa: F811
    client = make_client(server.base_url)
    server.plans.append(stream_plan("x " + MALFORMED))
    first = list(client.stream([], []))
    server.plans.append(stream_plan("y <|tool_", 'call>call:read_file{path:<|"|>target.txt'))
    second = list(client.stream([], []))
    assert "".join(c.delta for c in first) == "x " + MALFORMED
    assert "".join(c.delta for c in second) == "y " + INCOMPLETE
    assert not any(c.tool_calls for c in first + second)


def test_stream_native_call_takes_precedence(server):  # noqa: F811
    native = {
        "choices": [
            {
                "delta": {
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "n1",
                            "function": {"name": "list_files", "arguments": "{}"},
                        }
                    ]
                }
            }
        ]
    }
    server.plans.append({"sse": [text_event(VALID), native, "[DONE]"]})
    chunks = list(make_client(server.base_url).stream([], []))
    calls = [call for c in chunks if c.tool_calls for call in c.tool_calls]
    assert calls == [ToolCall("n1", "list_files", "{}")]


def test_parser_edge_cases():
    parser = ToolCallTextParser()
    assert parser.feed("a <|tool_call>") == "a "
    assert parser.finish() == ("<|tool_call>", [])
    assert parse_tool_call(VALID).arguments == ARGS
    two = '<|tool_call>call:f{a:<|"|>x<|"|>, b:<|"|>y<|"|>}<tool_call|>'
    assert parse_tool_call(two).arguments == '{"a":"x","b":"y"}'
    assert parse_tool_call("<|tool_call>call:f{}<tool_call|>").arguments == "{}"


def test_block_without_call_syntax_is_malformed():
    assert parse_tool_call("<|tool_call>nonsense<tool_call|>") is None
    assert parse_tool_call("<|tool_call>call:f{a:}<tool_call|>") is None
