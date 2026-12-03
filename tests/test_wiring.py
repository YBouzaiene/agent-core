"""The supplied shell is testable without solving the student boundaries."""

import json

import pytest
from typer.testing import CliRunner

from agent_framework.application import Application, build_client
from agent_framework.cli import app
from agent_framework.config import AgentConfig
from agent_framework.llm.base import LLMError, Response, Usage


class RecordingTrace:
    def __init__(self, path):
        self.path = path
        self.events = []

    def write(self, event, data):
        self.events.append((event, data))
        return {"event": event, "data": data}


def test_provided_run_writes_public_result(tmp_path) -> None:
    trace = RecordingTrace(tmp_path / "trace.jsonl")
    application = Application(tmp_path, object(), trace)

    def turn(text):
        assert text == "task text"
        application.usage = Usage(7, 2)
        return Response("answer", usage=application.usage)

    application.turn = turn
    task = tmp_path / "task.md"
    task.write_text("task text")
    output = tmp_path / "result.json"
    assert application.run(task, output) == 0
    result = json.loads(output.read_text())
    assert result["schema_version"] == 1
    assert result["answer"] == "answer"
    assert result["usage"] == {"prompt_tokens": 7, "completion_tokens": 2}
    assert trace.events[-1] == ("session_end", {"status": "success"})


def test_provided_run_reports_transport_failure(tmp_path) -> None:
    trace = RecordingTrace(tmp_path / "trace.jsonl")
    application = Application(tmp_path, object(), trace)

    def turn(text):
        raise LLMError("offline endpoint")

    application.turn = turn
    task = tmp_path / "task.md"
    task.write_text("task text")
    output = tmp_path / "result.json"
    assert application.run(task, output) == 1
    assert json.loads(output.read_text())["status"] == "error"
    assert trace.events[-1] == ("session_end", {"status": "error"})


def test_cli_rejects_missing_workspace_before_client_setup(tmp_path) -> None:
    result = CliRunner().invoke(app, ["chat", str(tmp_path / "missing")])
    assert result.exit_code == 2
    assert "workspace directory does not exist" in result.output


def test_factory_rejects_missing_fake_script_without_network(tmp_path) -> None:
    import pytest

    config = AgentConfig(provider="fake", trace_path=tmp_path / "trace.jsonl")
    with pytest.raises(ValueError, match="AGENT_FAKE_SCRIPT"):
        build_client(config)


def test_cli_accepts_runner_options_and_reaches_application(tmp_path, monkeypatch) -> None:
    calls = {}

    class StubApplication:
        def run(self, task, output):
            calls["task"] = task
            calls["output"] = output
            return 0

    monkeypatch.setattr(
        "agent_framework.cli._application", lambda *args, **kwargs: StubApplication()
    )
    task = tmp_path / "task.md"
    task.write_text("task text")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    output = tmp_path / "result.json"
    result = CliRunner().invoke(
        app,
        [
            "run",
            "--workspace",
            str(workspace),
            "--task",
            str(task),
            "--output",
            str(output),
            "--mode",
            "chat",
            "--permission-mode",
            "allow",
            "--max-iterations",
            "3",
        ],
    )

    assert result.exit_code == 0, result.output
    assert calls == {"task": task, "output": output}


@pytest.mark.parametrize("mode", ["bogus"])
def test_cli_rejects_unimplemented_mode(tmp_path, mode) -> None:
    task = tmp_path / "task.md"
    task.write_text("task text")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    result = CliRunner().invoke(
        app,
        [
            "run",
            "--workspace",
            str(workspace),
            "--task",
            str(task),
            "--mode",
            mode,
        ],
    )

    assert result.exit_code == 2
    assert "chat, review, repair, tdd" in result.output.replace("\n", " ")
