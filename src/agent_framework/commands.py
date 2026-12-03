"""Direct (shell-free) command execution with a timeout and captured output."""

from __future__ import annotations

import subprocess
from pathlib import Path
from time import monotonic
from typing import Any

DEFAULT_TIMEOUT = 30.0
MAX_TIMEOUT = 600.0
MAX_STREAM_CHARACTERS = 20_000


def _text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    return value


def _clip(value: str) -> str:
    return value[:MAX_STREAM_CHARACTERS]


def run(workspace: Path, arguments: list[str], timeout: float | None) -> dict[str, Any]:
    """Run the argument list without a shell; never raise for a failing command."""

    limit = DEFAULT_TIMEOUT if timeout is None else timeout
    started = monotonic()
    try:
        done = subprocess.run(
            arguments,
            cwd=workspace,
            capture_output=True,
            timeout=limit,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except subprocess.TimeoutExpired as expired:
        return {
            "stdout": _clip(_text(expired.stdout)),
            "stderr": _clip(_text(expired.stderr)),
            "exit_code": None,
            "duration_seconds": round(monotonic() - started, 3),
            "timed_out": True,
        }
    return {
        "stdout": _clip(_text(done.stdout)),
        "stderr": _clip(_text(done.stderr)),
        "exit_code": done.returncode,
        "duration_seconds": round(monotonic() - started, 3),
        "timed_out": False,
    }
