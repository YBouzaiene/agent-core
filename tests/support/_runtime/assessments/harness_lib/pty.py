"""Small expect/send helper for interactive CLI assessment on POSIX."""

from __future__ import annotations

import errno
import os
import pty
import select
import signal
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from assessments.harness import AssessmentContext
from assessments.harness_lib.workspace import isolated_workspace


@dataclass(frozen=True)
class PtyStep:
    """Wait for visible text, then send text or terminal control bytes."""

    expect: str | None
    send: str


@dataclass(frozen=True)
class PtyResult:
    """Captured interactive transcript and process outcome."""

    exit_code: int | None
    output: str
    timed_out: bool
    matched_all_steps: bool


def run_isolated_chat(
    context: AssessmentContext,
    script_name: str | None,
    steps: list[PtyStep],
    *,
    inspect: Callable[[Path], bool] | None = None,
    timeout_seconds: float = 12,
    environment: dict[str, str] | None = None,
) -> tuple[PtyResult, bool]:
    """Run task-owned chat steps in a disposable fixture workspace."""

    with isolated_workspace(context.task_dir / "fixture") as workspace:
        values = {
            "AGENT_TRACE_PATH": str(workspace / "trace.jsonl"),
            "AGENT_PERMISSION_MODE": "prompt",
        }
        if script_name is not None:
            values.update(
                {
                    "AGENT_LLM_PROVIDER": "fake",
                    "AGENT_FAKE_SCRIPT": str(
                        context.task_dir / "support" / script_name
                    ),
                }
            )
        values.update(environment or {})
        result = run_pty(
            [*context.agent_command, "chat", str(workspace)],
            steps,
            cwd=workspace,
            environment=values,
            timeout_seconds=timeout_seconds,
        )
        observed = inspect(workspace) if inspect is not None else True
    return result, observed


def run_pty(
    command: tuple[str, ...] | list[str],
    steps: list[PtyStep] | tuple[PtyStep, ...],
    *,
    cwd: Path,
    environment: dict[str, str] | None = None,
    timeout_seconds: float = 20,
    on_step: Callable[[int], None] | None = None,
) -> PtyResult:
    """Drive one terminal process without adding a third-party expect dependency."""

    if os.name != "posix" or not hasattr(pty, "fork"):
        raise RuntimeError("PTY assessment requires a POSIX platform")
    if not command:
        raise ValueError("PTY command must not be empty")
    if timeout_seconds <= 0:
        raise ValueError("PTY timeout must be positive")
    deadline = time.monotonic() + timeout_seconds
    pid, descriptor = pty.fork()
    if pid == 0:
        _exec_child(command, cwd, environment)
    output = bytearray()
    matched = True
    search_from = 0
    status = None
    try:
        for index, step in enumerate(steps):
            if step.expect is not None:
                match_end = _read_until(
                    descriptor,
                    output,
                    step.expect,
                    search_from,
                    deadline,
                )
                if match_end is None:
                    matched = False
                    break
                search_from = match_end
            if on_step is not None:
                on_step(index)
            os.write(descriptor, step.send.encode())
        status, timed_out = _drain(pid, descriptor, output, deadline)
    finally:
        try:
            os.close(descriptor)
        except OSError:
            pass
    exit_code = os.waitstatus_to_exitcode(status) if status is not None else None
    return PtyResult(exit_code, output.decode(errors="replace"), timed_out, matched)


def _exec_child(
    command: tuple[str, ...] | list[str],
    cwd: Path,
    environment: dict[str, str] | None,
) -> None:
    try:
        os.chdir(cwd)
        values = os.environ.copy()
        # The child has a real PTY even when the runner itself uses plain pipes
        # or CI sets TERM=dumb. Live rendering must remain observable here.
        if values.get("TERM") in {None, "", "dumb", "unknown"}:
            values["TERM"] = "xterm-256color"
        values.update(environment or {})
        os.execvpe(command[0], list(command), values)
    except Exception as exc:
        os.write(2, f"could not start PTY command: {exc}\n".encode())
        os._exit(127)


def _read_until(
    descriptor: int,
    output: bytearray,
    expected: str,
    search_from: int,
    deadline: float,
) -> int | None:
    target = expected.encode()
    while True:
        position = output.find(target, search_from)
        if position >= 0:
            return position + len(target)
        if time.monotonic() >= deadline:
            return None
        if not _read_once(descriptor, output, deadline):
            return None


def _read_once(descriptor: int, output: bytearray, deadline: float) -> bool:
    remaining = max(0.0, min(0.1, deadline - time.monotonic()))
    readable, _, _ = select.select([descriptor], [], [], remaining)
    if not readable:
        return True
    try:
        chunk = os.read(descriptor, 4096)
    except OSError as exc:
        if exc.errno == errno.EIO:
            return False
        raise
    if not chunk:
        return False
    output.extend(chunk)
    return True


def _drain(
    pid: int,
    descriptor: int,
    output: bytearray,
    deadline: float,
) -> tuple[int | None, bool]:
    while time.monotonic() < deadline:
        _read_once(descriptor, output, deadline)
        waited, status = os.waitpid(pid, os.WNOHANG)
        if waited:
            while _read_once(descriptor, output, time.monotonic() + 0.01):
                pass
            return status, False
    os.kill(pid, signal.SIGKILL)
    _, status = os.waitpid(pid, 0)
    return status, True
