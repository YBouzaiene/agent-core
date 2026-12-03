import json

from agent_framework.orchestrator.context import ContextBuilder
from agent_framework.telemetry.events import TraceWriter


def test_configuration_loads_a_supplied_fake_script(tmp_path, monkeypatch) -> None:
    from agent_framework.config import load_config

    script = tmp_path / "script.json"
    script.write_text('[{"content": "hello"}]', encoding="utf-8")
    monkeypatch.setenv("AGENT_LLM_PROVIDER", "fake")
    monkeypatch.setenv("AGENT_FAKE_SCRIPT", str(script))

    assert load_config().fake_script == script


def test_context_preserves_history_without_mutating_it(tmp_path) -> None:
    history = [
        {"role": "user", "content": "remember blue"},
        {"role": "assistant", "content": "remembered"},
    ]
    original_history = [message.copy() for message in history]

    result = ContextBuilder().build(tmp_path, "what colour?", history)

    assert [layer.name for layer in result.layers] == [
        "system_policy",
        "course_policy",
        "workspace",
        "user_task",
    ]
    assert result.messages[0]["role"] == "system"
    assert [message["role"] for message in result.messages].count("system") == 1
    assert result.messages[-3:-1] == history
    assert result.messages[-1] == {"role": "user", "content": "what colour?"}
    assert len(history) == 2

    # The builder must hand back copies, not references: mutating a returned
    # history message must not affect the caller's list or its dicts.
    result.messages[-3]["content"] = "mutated"
    result.messages[-3]["new_key"] = "should not leak upstream"
    assert history == original_history


def test_trace_has_versioned_envelopes_and_one_session(tmp_path) -> None:
    path = tmp_path / "trace.jsonl"
    writer = TraceWriter(path)
    writer.write("session_start", {"mode": "chat"})
    writer.write("session_end", {"status": "success"})
    events = [json.loads(line) for line in path.read_text().splitlines()]
    assert [event["event"] for event in events] == ["session_start", "session_end"]
    assert all(event["schema_version"] == 1 for event in events)
    assert events[0]["session_id"] == events[1]["session_id"] == writer.session_id
    assert events[0]["data"] == {"mode": "chat"}
    assert all(event["ts"] for event in events)


def test_fake_llm_is_incomplete(tmp_path) -> None:
    from agent_framework.llm.fake import FakeLLMClient

    script = tmp_path / "script.json"
    script.write_text('{"responses": [{"content": "hello"}]}', encoding="utf-8")
    assert FakeLLMClient(script).complete([], []).content == "hello"


def test_real_client_construction_does_not_make_a_request() -> None:
    from agent_framework.config import AgentConfig
    from agent_framework.llm.openai_compatible import OpenAICompatibleClient

    config = AgentConfig(
        provider="openai-compatible",
        model="course-model",
        api_key="not-used-during-construction",
    )

    assert OpenAICompatibleClient(config).model == "course-model"


def test_turn_sends_prior_response_and_counts_usage_once(tmp_path) -> None:
    from agent_framework.application import Application
    from agent_framework.llm.base import Response, Usage

    class RecordingClient:
        def __init__(self):
            self.requests = []

        def complete(self, messages, tools):
            assert [t["function"]["name"] for t in tools] == [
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
            self.requests.append([message.copy() for message in messages])
            return Response(content="response evidence", usage=Usage(3, 2))

    class RecordingTrace:
        def write(self, event, data):
            return {"event": event, "data": data}

    client = RecordingClient()
    application = Application(tmp_path, client, RecordingTrace())
    application.turn("first question")
    application.turn("follow up")
    assert {"role": "assistant", "content": "response evidence"} in client.requests[1]
    assert application.usage == Usage(6, 4)
