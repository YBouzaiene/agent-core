"""Tests for supplied CLI validation, provider validation, and trace readers."""

import json
import subprocess
import sys
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from agent_framework.cli import _application, app
from agent_framework.config import AgentConfig, ConfigurationError, _validate_provider
from agent_framework.llm.base import LLMError
from agent_framework.telemetry.events import TraceWriter


@pytest.mark.parametrize(
    "arguments,detail",
    [
        (["--permission-mode", "other"], "permission-mode"),
        (["--max-iterations", "0"], "must be positive"),
        ([], "task file does not exist"),
    ],
)
def test_cli_rejects_invalid_options_or_missing_task(tmp_path, arguments, detail):
    task = tmp_path / "task.md"
    if arguments:
        task.write_text("task")
    result = CliRunner().invoke(
        app, ["run", "--workspace", str(tmp_path), "--task", str(task), *arguments]
    )
    assert result.exit_code == 2 and detail in result.output


@pytest.mark.parametrize("problem", ["non-utf8-task", "output-directory", "output-is-trace"])
def test_cli_rejects_unusable_task_or_output_before_configuration(tmp_path, monkeypatch, problem):
    monkeypatch.setattr(
        "agent_framework.cli._application", lambda _: pytest.fail("session started")
    )
    task, output, trace = tmp_path / "task.md", tmp_path / "result.json", tmp_path / "trace"
    task.write_text("task")
    if problem == "non-utf8-task":
        task.write_bytes(b"\xff task")
        detail = "not readable UTF-8"
    elif problem == "output-directory":
        output.mkdir()
        detail = "is a directory"
    else:
        output = trace
        detail = "is the trace file"
    result = CliRunner().invoke(
        app,
        ["run", "--workspace", str(tmp_path), "--task", str(task), "--output", str(output)],
        env={"AGENT_TRACE_PATH": str(trace)},
    )
    assert result.exit_code == 2 and detail in result.output


def test_cli_chat_delegates_to_application_without_configuring_model(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(
        "agent_framework.cli._application",
        lambda workspace: SimpleNamespace(chat=lambda: calls.append(workspace)),
    )
    result = CliRunner().invoke(app, ["chat", str(tmp_path)])
    assert result.exit_code == 0 and calls == [tmp_path]


@pytest.mark.parametrize("model", [None, "configured-model"])
def test_cli_constructs_application_using_supplied_configuration(tmp_path, monkeypatch, model):
    config = AgentConfig(trace_path=tmp_path / "trace", model=model)
    client = object()
    monkeypatch.setattr("agent_framework.cli.load_config", lambda: config)
    monkeypatch.setattr(
        "agent_framework.cli.build_client",
        lambda value: client if value is config else pytest.fail("wrong config"),
    )
    application = _application(tmp_path)
    assert application.client is client and application.workspace == tmp_path.resolve()
    assert application.trace.path == config.trace_path
    assert application.model_name == (model or "fake")


@pytest.mark.parametrize(
    "error", [ConfigurationError("bad config"), ValueError("bad script"), LLMError("bad model")]
)
def test_cli_translates_startup_errors_without_traceback(tmp_path, monkeypatch, error):
    def load():
        raise error

    monkeypatch.setattr("agent_framework.cli.load_config", load)
    result = CliRunner().invoke(app, ["chat", str(tmp_path)])
    assert result.exit_code == 2 and str(error) in result.output
    assert "Traceback" not in result.output


def test_module_entrypoint_supports_help_without_exercising_todos():
    result = subprocess.run(
        [sys.executable, "-m", "agent_framework.cli", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0 and "chat" in result.stdout and "run" in result.stdout


@pytest.mark.parametrize("missing", ["model", "api_key", "both"])
def test_supplied_http_validator_names_missing_fields(missing):
    config = AgentConfig(
        provider="openai-compatible",
        model=None if missing in {"model", "both"} else "m",
        api_key=None if missing in {"api_key", "both"} else "k",
    )
    with pytest.raises(ConfigurationError) as caught:
        _validate_provider(config)
    assert ("OPENAI_MODEL" in str(caught.value)) == (missing in {"model", "both"})
    assert ("OPENAI_API_KEY" in str(caught.value)) == (missing in {"api_key", "both"})


def test_supplied_provider_validator_accepts_valid_settings(tmp_path):
    script = tmp_path / "script.json"
    # This validator checks existence; the TODO client validates the contents.
    script.write_text("[]")
    _validate_provider(AgentConfig(fake_script=script))
    _validate_provider(AgentConfig(provider="openai-compatible", model="m", api_key="k"))


@pytest.mark.parametrize("script,detail", [(None, "required"), ("missing.json", "does not exist")])
def test_supplied_fake_validator_rejects_missing_script(tmp_path, script, detail):
    config = AgentConfig(fake_script=tmp_path / script if script else None)
    with pytest.raises(ConfigurationError, match=detail):
        _validate_provider(config)


def test_supplied_trace_tail_handles_missing_file_and_returns_last_events(tmp_path):
    path = tmp_path / "trace"
    writer = TraceWriter(path)
    assert writer.tail() == []
    events = [{"event": "first"}, {"event": "second"}]
    path.write_text("".join(json.dumps(event) + "\n" for event in events))
    assert writer.tail() == events
    assert writer.tail(1) == [events[-1]]
