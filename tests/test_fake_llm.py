import json

import pytest

from agent_framework.llm.base import Usage
from agent_framework.llm.fake import FakeLLMClient, FakeScriptError


def write(tmp_path, payload):
    path = tmp_path / "script.json"
    path.write_text(payload if isinstance(payload, str) else json.dumps(payload), encoding="utf-8")
    return path


ENTRIES = [
    {
        "content": "one",
        "chunks": ["o", "ne"],
        "usage": {"prompt_tokens": 7, "completion_tokens": 3},
    },
    {"content": "two", "usage": {"prompt_tokens": 5, "completion_tokens": 2}},
]


def test_responses_come_in_order_in_both_formats(tmp_path):
    for payload in (ENTRIES, {"responses": ENTRIES}):
        client = FakeLLMClient(write(tmp_path, payload))
        first = client.complete([], [])
        second = client.complete([], [])
        assert (first.content, first.usage) == ("one", Usage(7, 3))
        assert (second.content, second.usage) == ("two", Usage(5, 2))


def test_missing_content_and_usage_default_to_empty_and_zero(tmp_path):
    response = FakeLLMClient(write(tmp_path, [{}])).complete([], [])
    assert response.content == ""
    assert response.usage == Usage(0, 0)


def test_partial_usage_fills_missing_counter_with_zero(tmp_path):
    client = FakeLLMClient(write(tmp_path, [{"usage": {"prompt_tokens": 4}}]))
    assert client.complete([], []).usage == Usage(4, 0)


def test_stream_yields_chunks_then_usage(tmp_path):
    client = FakeLLMClient(write(tmp_path, ENTRIES))
    chunks = list(client.stream([], []))
    assert [chunk.delta for chunk in chunks] == ["o", "ne", ""]
    assert [chunk.usage for chunk in chunks] == [None, None, Usage(7, 3)]


def test_stream_uses_content_when_chunks_missing_or_null(tmp_path):
    client = FakeLLMClient(
        write(tmp_path, [{"content": "abc"}, {"content": "xyz", "chunks": None}])
    )
    assert [c.delta for c in client.stream([], [])] == ["abc", ""]
    assert [c.delta for c in client.stream([], [])] == ["xyz", ""]


def test_empty_chunk_list_streams_no_text_even_with_content(tmp_path):
    client = FakeLLMClient(
        write(tmp_path, [{"content": "ignored", "chunks": [], "usage": {"prompt_tokens": 1}}])
    )
    chunks = list(client.stream([], []))
    assert len(chunks) == 1
    assert chunks[0].delta == "" and chunks[0].usage == Usage(1, 0)


def test_empty_string_chunks_are_valid(tmp_path):
    client = FakeLLMClient(write(tmp_path, [{"chunks": ["", "hello"]}]))
    assert [c.delta for c in client.stream([], [])] == ["", "hello", ""]


def test_complete_ignores_chunks(tmp_path):
    client = FakeLLMClient(write(tmp_path, [{"content": "whole", "chunks": ["a", "b"]}]))
    assert client.complete([], []).content == "whole"


def test_exhaustion_is_a_model_error_for_complete_and_stream(tmp_path):
    client = FakeLLMClient(write(tmp_path, [{"content": "only"}]))
    client.complete([], [])
    with pytest.raises(FakeScriptError, match="exhausted"):
        client.complete([], [])
    with pytest.raises(FakeScriptError, match="exhausted"):
        client.stream([], [])


def test_each_request_consumes_one_entry_and_is_recorded(tmp_path):
    client = FakeLLMClient(write(tmp_path, ENTRIES))
    messages = [{"role": "user", "content": "q"}]
    client.stream(messages, [])  # consumed even if never iterated
    assert client.complete(messages, []).content == "two"
    messages[0]["content"] = "changed later"
    assert client.requests[0] == [{"role": "user", "content": "q"}]
    assert len(client.requests) == 2


@pytest.mark.parametrize(
    "payload",
    [
        "not json",
        "[]",
        '{"responses": []}',
        "{}",
        '"text"',
        "[1]",
        '["x"]',
        '[{"content": null}]',
        '[{"content": 5}]',
        '[{"chunks": "hello"}]',
        '[{"chunks": [1]}]',
        '[{"usage": null}]',
        '[{"usage": {"prompt_tokens": -1}}]',
        '[{"usage": {"prompt_tokens": true}}]',
        '[{"usage": {"completion_tokens": "7"}}]',
        '[{"usage": {"completion_tokens": 7.0}}]',
        '[{"content": "ok"}, 3]',
    ],
)
def test_malformed_scripts_are_rejected_at_construction(tmp_path, payload):
    with pytest.raises(FakeScriptError):
        FakeLLMClient(write(tmp_path, payload))


def test_missing_file_is_rejected(tmp_path):
    with pytest.raises(FakeScriptError, match="cannot read"):
        FakeLLMClient(tmp_path / "nope.json")


def test_non_utf8_file_is_rejected(tmp_path):
    path = tmp_path / "bad.json"
    path.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(FakeScriptError):
        FakeLLMClient(path)
