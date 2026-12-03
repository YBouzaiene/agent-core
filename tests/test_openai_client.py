import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from agent_framework.config import AgentConfig
from agent_framework.llm.base import LLMError, Usage
from agent_framework.llm.openai_compatible import OpenAICompatibleClient


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length))
        self.server.requests.append(
            {
                "path": self.path,
                "authorization": self.headers.get("Authorization"),
                "body": body,
            }
        )
        plan = self.server.plans.pop(0)
        if "sse" in plan:
            records = [r if isinstance(r, str) else json.dumps(r) for r in plan["sse"]]
            payload = "".join(f"data: {record}\n\n" for record in records).encode()
            content_type = "text/event-stream"
        else:
            raw = plan["text"] if "text" in plan else json.dumps(plan["json"])
            payload = raw.encode()
            content_type = "application/json"
        self.send_response(plan.get("status", 200))
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    httpd.requests = []
    httpd.plans = []
    httpd.base_url = f"http://127.0.0.1:{httpd.server_address[1]}/v1"
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()


def make_client(base_url, **overrides):
    values = {
        "provider": "openai-compatible",
        "model": "course-model",
        "api_key": "test-key",
        "base_url": base_url,
        "max_retries": 0,
    }
    values.update(overrides)
    return OpenAICompatibleClient(AgentConfig(**values))


def reply(content, usage=None):
    body = {"choices": [{"message": {"role": "assistant", "content": content}}]}
    if usage is not None:
        body["usage"] = usage
    return {"json": body}


def text_event(text):
    return {"choices": [{"delta": {"content": text}}]}


USAGE_EVENT = {"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 3}}
QUESTION = [{"role": "user", "content": "Name one framework."}]


def test_construction_makes_no_request_and_keeps_the_model(server):
    client = make_client(server.base_url)
    assert client.model == "course-model"
    assert server.requests == []


def test_construction_without_a_key_is_a_model_error(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    config = AgentConfig(provider="openai-compatible", model="m")
    with pytest.raises(LLMError, match="cannot configure"):
        OpenAICompatibleClient(config)


def test_complete_sends_the_documented_request(server):
    server.plans.append(reply("pytest", {"prompt_tokens": 7, "completion_tokens": 3}))
    client = make_client(server.base_url)
    response = client.complete(QUESTION, [])
    request = server.requests[0]
    assert request["path"] == "/v1/chat/completions"
    assert request["authorization"] == "Bearer test-key"
    assert request["body"]["model"] == "course-model"
    assert request["body"]["messages"] == QUESTION
    assert not request["body"].get("stream")
    assert "tools" not in request["body"]
    assert response.content == "pytest"
    assert response.usage == Usage(7, 3)
    assert response.tool_calls == []


def test_complete_keeps_the_answer_exactly(server):
    answer = "  def f():\n    return 1\n\n```"
    server.plans.append(reply(answer, {"prompt_tokens": 1, "completion_tokens": 1}))
    assert make_client(server.base_url).complete(QUESTION, []).content == answer


def test_complete_sends_the_whole_history_in_order(server):
    server.plans.append(reply("ok"))
    history = [
        {"role": "system", "content": "policy"},
        {"role": "user", "content": "Q1"},
        {"role": "assistant", "content": "A1"},
        {"role": "user", "content": "Q2"},
    ]
    make_client(server.base_url).complete(history, [])
    assert server.requests[0]["body"]["messages"] == history


def test_complete_missing_usage_and_empty_content_are_zero_and_empty(server):
    server.plans.append(
        {"json": {"choices": [{"message": {"role": "assistant", "content": None}}]}}
    )
    response = make_client(server.base_url).complete(QUESTION, [])
    assert response.content == ""
    assert response.usage == Usage(0, 0)


def test_complete_forwards_tools_when_given(server):
    server.plans.append(reply("ok"))
    tools = [{"type": "function", "function": {"name": "t", "parameters": {}}}]
    make_client(server.base_url).complete(QUESTION, tools)
    assert server.requests[0]["body"]["tools"] == tools


@pytest.mark.parametrize(
    "plan",
    [
        {"status": 500, "text": '{"error": {"message": "boom"}}'},
        {"status": 401, "text": '{"error": {"message": "bad key"}}'},
        {"text": "this is not json"},
        {"json": {"choices": []}},
    ],
)
def test_complete_failures_become_model_errors(server, plan):
    server.plans.append(plan)
    with pytest.raises(LLMError, match="model request failed"):
        make_client(server.base_url).complete(QUESTION, [])


def free_port_url():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return f"http://127.0.0.1:{port}/v1"


def test_unreachable_endpoint_is_a_model_error_for_complete_and_stream(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    client = make_client(free_port_url())
    with pytest.raises(LLMError):
        client.complete(QUESTION, [])
    with pytest.raises(LLMError):
        list(client.stream(QUESTION, []))


def test_stream_requests_streaming_with_usage_and_yields_fragments(server):
    server.plans.append({"sse": [text_event("Hel"), text_event("lo."), USAGE_EVENT, "[DONE]"]})
    chunks = list(make_client(server.base_url).stream(QUESTION, []))
    body = server.requests[0]["body"]
    assert body["stream"] is True
    assert body["stream_options"] == {"include_usage": True}
    assert body["messages"] == QUESTION
    assert "tools" not in body
    assert [c.delta for c in chunks] == ["Hel", "lo.", ""]
    assert [c.usage for c in chunks] == [None, None, Usage(7, 3)]
    assert sum(1 for c in chunks if c.usage is not None) == 1


def test_stream_without_a_usage_record_reports_none(server):
    server.plans.append({"sse": [text_event("Hi"), "[DONE]"]})
    chunks = list(make_client(server.base_url).stream(QUESTION, []))
    assert [c.delta for c in chunks] == ["Hi"]
    assert all(c.usage is None for c in chunks)


def test_stream_http_error_before_any_text_carries_no_partial_response(server):
    server.plans.append({"status": 500, "text": '{"error": {"message": "boom"}}'})
    with pytest.raises(LLMError) as caught:
        list(make_client(server.base_url).stream(QUESTION, []))
    assert caught.value.response is None


def chunk(text, usage=None):
    delta = SimpleNamespace(content=text)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)], usage=usage)


def inject(client, create):
    completions = SimpleNamespace(create=create)
    client._client = SimpleNamespace(chat=SimpleNamespace(completions=completions))


def test_stream_failure_after_text_attaches_the_received_text(server):
    client = make_client(server.base_url)

    def create(**kwargs):
        def events():
            yield chunk("par")
            yield chunk("tial")
            raise ConnectionError("link dropped")

        return events()

    inject(client, create)
    received = []
    with pytest.raises(LLMError, match="link dropped") as caught:
        for item in client.stream(QUESTION, []):
            received.append(item.delta)
    assert received == ["par", "tial"]
    assert caught.value.response.content == "partial"
    assert caught.value.response.usage == Usage(0, 0)


def test_stream_ignores_role_only_chunks_and_zero_fills_counters(server):
    client = make_client(server.base_url)
    usage = SimpleNamespace(prompt_tokens=None, completion_tokens=5)

    def create(**kwargs):
        return iter(
            [
                chunk(None),
                chunk("x"),
                SimpleNamespace(choices=[], usage=usage),
            ]
        )

    inject(client, create)
    chunks = list(client.stream(QUESTION, []))
    assert [c.delta for c in chunks] == ["x", ""]
    assert chunks[-1].usage == Usage(0, 5)


def test_stream_failure_after_usage_keeps_the_usage_in_the_partial_response(server):
    client = make_client(server.base_url)
    usage = SimpleNamespace(prompt_tokens=4, completion_tokens=2)

    def create(**kwargs):
        def events():
            yield chunk("a", usage)
            raise ConnectionError("cut")

        return events()

    inject(client, create)
    with pytest.raises(LLMError) as caught:
        list(client.stream(QUESTION, []))
    assert caught.value.response.usage == Usage(4, 2)


def test_closing_the_stream_early_is_not_turned_into_an_error(server):
    server.plans.append({"sse": [text_event("Hel"), text_event("lo."), USAGE_EVENT, "[DONE]"]})
    stream = make_client(server.base_url).stream(QUESTION, [])
    assert next(stream).delta == "Hel"
    stream.close()


def test_stream_forwards_tools_when_given(server):
    server.plans.append({"sse": [text_event("ok"), "[DONE]"]})
    tools = [{"type": "function", "function": {"name": "t", "parameters": {}}}]
    list(make_client(server.base_url).stream(QUESTION, tools))
    assert server.requests[0]["body"]["tools"] == tools


def test_retries_happen_inside_one_model_request(server):
    server.plans.append({"status": 500, "text": '{"error": {"message": "boom"}}'})
    server.plans.append(reply("recovered", {"prompt_tokens": 4, "completion_tokens": 2}))
    client = make_client(server.base_url, max_retries=1)
    response = client.complete(QUESTION, [])
    assert response.content == "recovered"
    assert response.usage == Usage(4, 2)
    assert len(server.requests) == 2
