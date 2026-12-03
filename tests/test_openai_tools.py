import json

from agent_framework.llm.base import ToolCall, Usage
from tests.test_openai_client import QUESTION, make_client, server  # noqa: F401


def fragment(index, call_id=None, name=None, arguments=None):
    function = {}
    if name is not None:
        function["name"] = name
    if arguments is not None:
        function["arguments"] = arguments
    entry = {"index": index, "function": function}
    if call_id is not None:
        entry["id"] = call_id
    return {"choices": [{"delta": {"tool_calls": [entry]}}]}


USAGE = {"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 3}}


def test_complete_reads_tool_calls(server):  # noqa: F811
    message = {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": "c1",
                "type": "function",
                "function": {"name": "read_file", "arguments": '{"path": "a"}'},
            }
        ],
    }
    server.plans.append({"json": {"choices": [{"message": message}]}})
    response = make_client(server.base_url).complete(QUESTION, [])
    assert response.tool_calls == [ToolCall("c1", "read_file", '{"path": "a"}')]
    assert response.content == ""


def test_stream_joins_argument_fragments_by_index(server):  # noqa: F811
    server.plans.append(
        {
            "sse": [
                fragment(0, "a", "read_file", '{"path": '),
                fragment(1, "b", "list_files", "{}"),
                fragment(0, None, None, '"x.txt"}'),
                USAGE,
                "[DONE]",
            ]
        }
    )
    chunks = list(make_client(server.base_url).stream(QUESTION, []))
    assert chunks[-1].usage == Usage(7, 3)
    assert chunks[-1].tool_calls == [
        ToolCall("a", "read_file", '{"path": "x.txt"}'),
        ToolCall("b", "list_files", "{}"),
    ]


def test_stream_sends_tool_schemas_and_text_with_calls(server):  # noqa: F811
    text = {"choices": [{"delta": {"content": "hi"}}]}
    server.plans.append({"sse": [text, fragment(0, "a", "list_files", "{}"), USAGE, "[DONE]"]})
    tools = [{"type": "function", "function": {"name": "list_files", "parameters": {}}}]
    chunks = list(make_client(server.base_url).stream(QUESTION, tools))
    assert server.requests[0]["body"]["tools"] == tools
    assert chunks[0].delta == "hi"
    assert chunks[-1].tool_calls == [ToolCall("a", "list_files", "{}")]
    json.dumps(server.requests[0]["body"])
