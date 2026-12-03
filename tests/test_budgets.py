"""Request capacity and cumulative usage checks, max_tokens and edge branches."""

import io
import json
from types import SimpleNamespace

from rich.console import Console

from agent_framework import instructions, repository, symbols
from agent_framework.application import Application
from agent_framework.config import load_config
from agent_framework.console import AgentConsole
from agent_framework.llm.fake import FakeLLMClient
from agent_framework.llm.openai_compatible import OpenAICompatibleClient
from agent_framework.telemetry.events import TraceWriter


def make(tmp_path, script, **limits):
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
        permission_mode="allow",
        interactive=False,
        **limits,
    )
    return app, client, trace, ws


def run_task(app, tmp_path, text="hello"):
    task = tmp_path / "task.md"
    task.write_text(text)
    code = app.run(task, tmp_path / "result.json")
    return code, json.loads((tmp_path / "result.json").read_text())


def events(trace):
    return [json.loads(x) for x in trace.path.read_text().splitlines()]


def test_context_budget_exceeded_sends_nothing_even_with_large_token_budget(tmp_path):
    app, client, trace, _ = make(
        tmp_path, [{"content": "x"}], context_budget=50, response_reserve=10, token_budget=10**9
    )
    code, result = run_task(app, tmp_path)
    assert code == 1 and result["status"] == "budget_exceeded"
    assert client.requests == []
    assert result["usage"] == {"prompt_tokens": 0, "completion_tokens": 0}
    names = [e["event"] for e in events(trace)]
    assert "llm_request" not in names and "error" in names


def test_reserve_alone_can_exceed_the_context_budget(tmp_path):
    app, client, _, _ = make(
        tmp_path, [{"content": "x"}], context_budget=100000, response_reserve=100000
    )
    code, result = run_task(app, tmp_path)
    assert code == 1 and result["status"] == "budget_exceeded" and client.requests == []


def test_token_budget_exceeded_sends_nothing_even_with_large_context_budget(tmp_path):
    app, client, _, _ = make(
        tmp_path, [{"content": "x"}], context_budget=10**9, response_reserve=0, token_budget=5
    )
    code, result = run_task(app, tmp_path)
    assert code == 1 and result["status"] == "budget_exceeded" and client.requests == []


def test_default_budgets_allow_a_normal_run(tmp_path):
    app, client, _, _ = make(tmp_path, [{"content": "done", "usage": {"prompt_tokens": 3}}])
    code, result = run_task(app, tmp_path)
    assert code == 0 and result["status"] == "success" and len(client.requests) == 1


def test_second_request_is_checked_against_reported_usage_not_estimates(tmp_path):
    script = [
        {
            "tool_calls": [
                {"id": "l", "name": "list_files", "arguments": "{}"},
            ],
            "usage": {"prompt_tokens": 40000, "completion_tokens": 9000},
        },
        {"content": "never sent"},
    ]
    app, client, _, _ = make(tmp_path, script, token_budget=50000)
    code, result = run_task(app, tmp_path)
    assert code == 1 and result["status"] == "budget_exceeded"
    assert len(client.requests) == 1
    assert result["usage"] == {"prompt_tokens": 40000, "completion_tokens": 9000}


def test_reported_usage_exactly_leaving_room_still_sends(tmp_path):
    script = [
        {
            "tool_calls": [{"id": "l", "name": "list_files", "arguments": "{}"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        },
        {"content": "ok", "usage": {"prompt_tokens": 1, "completion_tokens": 1}},
    ]
    app, client, _, _ = make(tmp_path, script, token_budget=100000)
    code, result = run_task(app, tmp_path)
    assert code == 0 and len(client.requests) == 2
    assert result["usage"] == {"prompt_tokens": 2, "completion_tokens": 2}


def test_chat_budget_failure_prints_message_and_keeps_session(tmp_path, monkeypatch, capsys):
    app, client, trace, _ = make(
        tmp_path, [{"content": "x"}], context_budget=10, response_reserve=0
    )
    lines = iter(["hello", "/exit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(lines))
    app.chat()
    assert "Budget exceeded" in capsys.readouterr().out
    assert client.requests == [] and app.history == []
    assert events(trace)[-1]["data"] == {"status": "success"}


def test_max_output_tokens_sent_only_when_set(monkeypatch):
    sent = []

    class Completions:
        def create(self, **kwargs):
            sent.append(kwargs)
            message = SimpleNamespace(content="hi", tool_calls=None)
            return SimpleNamespace(
                choices=[SimpleNamespace(message=message)],
                usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1),
            )

    for cap in (None, 77):
        config = SimpleNamespace(
            model="m", api_key="k", base_url="http://x", max_retries=0, max_output_tokens=cap
        )
        client = OpenAICompatibleClient(config)
        client._client = SimpleNamespace(chat=SimpleNamespace(completions=Completions()))
        client.complete([{"role": "user", "content": "q"}], [])
    assert "max_tokens" not in sent[0] and sent[1]["max_tokens"] == 77


def test_budget_settings_load_from_environment(monkeypatch, tmp_path):
    script = tmp_path / "s.json"
    script.write_text("[]")
    monkeypatch.setenv("AGENT_FAKE_SCRIPT", str(script))
    config = load_config()
    assert (config.context_budget, config.response_reserve) == (200000, 1024)
    assert (config.token_budget, config.max_output_tokens) == (300000, None)
    monkeypatch.setenv("AGENT_CONTEXT_BUDGET", "2000")
    monkeypatch.setenv("AGENT_RESPONSE_RESERVE", "500")
    monkeypatch.setenv("AGENT_TOKEN_BUDGET", "3000")
    monkeypatch.setenv("AGENT_MAX_OUTPUT_TOKENS", "64")
    config = load_config()
    assert (config.context_budget, config.response_reserve) == (2000, 500)
    assert (config.token_budget, config.max_output_tokens) == (3000, 64)


def test_gitignore_pattern_that_cannot_compile_is_dropped(monkeypatch):
    real = repository.re.compile

    def broken(pattern, *args):
        if "BAD" in pattern:
            raise repository.re.error("x")
        return real(pattern, *args)

    monkeypatch.setattr(repository.re, "compile", broken)
    assert [r for r in repository.parse_gitignore("BAD\nok\n")] != []
    assert len(repository.parse_gitignore("BAD\nok\n")) == 1


def test_directory_only_rule_does_not_hide_a_file(tmp_path):
    (tmp_path / ".gitignore").write_text("build/\n")
    (tmp_path / "build").write_text("a file named build\n")
    assert [p for p, _ in repository.iter_files(tmp_path, tmp_path)] == [".gitignore", "build"]


def test_unreadable_gitignore_and_search_file_are_tolerated(tmp_path):
    (tmp_path / ".gitignore").write_bytes(b"\xff\xfe")
    (tmp_path / "a.txt").write_text("hit\n")
    assert repository.search_text(
        tmp_path, tmp_path, "hit", max_results=5, regex=False, include=None
    ) == [{"path": "a.txt", "line": 1, "text": "hit"}]


def test_unparsable_with_null_byte_and_empty_message():
    tree, evidence = symbols.parse_source("n.py", "x = 1\0")
    assert tree is None and evidence.line >= 1 and evidence.message


def test_instruction_target_ignores_nul_and_absolute_words(tmp_path):
    (tmp_path / "AGENTS.md").write_text("R\n")
    assert [i.path for i in instructions.applicable_instructions(tmp_path, "see a\0b /x")] == [
        "AGENTS.md"
    ]
