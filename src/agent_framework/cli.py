"""Thin Typer adapter for the coding agent."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated

import typer

from agent_framework import repair
from agent_framework.application import Application, build_client
from agent_framework.config import AgentConfig, ConfigurationError, load_config
from agent_framework.llm.base import LLMError
from agent_framework.telemetry.events import TraceWriter

app = typer.Typer(help="Coding agent.")


@app.command()
def chat(workspace: Path) -> None:
    """Start an interactive chat session rooted at WORKSPACE."""

    _application(workspace).chat()


@app.command()
def run(
    workspace: Annotated[Path, typer.Option("--workspace")],
    task: Annotated[Path, typer.Option("--task")],
    output: Annotated[Path, typer.Option("--output")] = Path("result.json"),
    mode: Annotated[str, typer.Option("--mode")] = "chat",
    allow_dirty: Annotated[bool, typer.Option("--allow-dirty")] = False,
    permission_mode: Annotated[str | None, typer.Option("--permission-mode")] = None,
    max_iterations: Annotated[int | None, typer.Option("--max-iterations")] = None,
) -> None:
    """Run one task non-interactively."""

    if mode not in {"chat", "review", "repair", "tdd"}:
        raise typer.BadParameter("--mode must be one of: chat, review, repair, tdd")
    if permission_mode is not None and permission_mode not in {"prompt", "allow", "deny"}:
        raise typer.BadParameter("--permission-mode must be one of: prompt, allow, deny")
    if max_iterations is not None and max_iterations < 1:
        raise typer.BadParameter("--max-iterations must be positive")
    if not task.is_file():
        raise typer.BadParameter(f"task file does not exist: {task}")
    try:
        task.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise typer.BadParameter(f"task file is not readable UTF-8 text: {task}") from error
    if output.is_dir():
        raise typer.BadParameter(f"output path is a directory: {output}")
    trace_path = Path(os.getenv("AGENT_TRACE_PATH", "agent_trace.jsonl"))
    # Resolving catches aliases and symbolic links; samefile also catches hard links.
    same_file = output.resolve() == trace_path.resolve() or (
        output.exists() and trace_path.exists() and os.path.samefile(output, trace_path)
    )
    if same_file:
        raise typer.BadParameter(f"output path is the trace file: {output}")
    if mode == "repair" and not allow_dirty and workspace.is_dir():
        refusal = repair.refusal_message(workspace)
        if refusal is not None:
            typer.echo(refusal)
            typer.echo(refusal, err=True)
            raise typer.Exit(2)
    application = _application(
        workspace,
        permission_mode=permission_mode,
        max_iterations=max_iterations,
        interactive=False,
        workflow=mode,
    )
    raise typer.Exit(application.run(task, output))


def _application(
    workspace: Path,
    *,
    permission_mode: str | None = None,
    max_iterations: int | None = None,
    interactive: bool = True,
    workflow: str = "chat",
) -> Application:
    if not workspace.is_dir():
        raise typer.BadParameter(f"workspace directory does not exist: {workspace}")
    try:
        config: AgentConfig = load_config()
        client = build_client(config)
    except (ConfigurationError, ValueError, LLMError) as error:
        raise typer.BadParameter(str(error)) from error
    return Application(
        workspace,
        client,
        TraceWriter(config.trace_path),
        model_name=config.model or "fake",
        permission_mode=permission_mode or config.permission_mode,
        max_iterations=max_iterations or config.max_iterations,
        interactive=interactive,
        context_budget=config.context_budget,
        response_reserve=config.response_reserve,
        token_budget=config.token_budget,
        workflow=workflow,
    )


if __name__ == "__main__":  # pragma: no cover
    app()
