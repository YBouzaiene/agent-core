"""Subprocess execution and machine-readable evidence loading."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from assessments.harness_lib.process import run_bounded


def execute(
    command: list[str],
    cwd: Path,
    environment: dict[str, str],
    timeout: float,
    input_text: str | None = None,
) -> tuple[int | None, bool, str, str, bool]:
    """Run one agent command and preserve timeout output.

    Output beyond the bound is dropped from the middle rather than ending the
    agent, so a verbose agent still finishes and writes its evidence. The last
    element reports whether output was truncated.
    """

    try:
        completed = run_bounded(
            command,
            cwd=cwd,
            env=environment,
            timeout=timeout,
            input_text=input_text,
            on_overflow="truncate",
        )
    except subprocess.TimeoutExpired as exc:
        truncated = bool(getattr(exc, "output_truncated", False))
        return None, True, _text(exc.stdout), _text(exc.stderr), truncated
    except OSError as exc:
        return None, False, "", f"could not start agent: {exc}\n", False
    return (
        completed.returncode,
        False,
        completed.stdout,
        completed.stderr,
        completed.output_truncated,
    )


def load_object(path: Path) -> dict[str, Any] | None:
    """Load a JSON object, returning none for missing or invalid input."""

    try:
        if path.stat().st_size > 1_000_000:
            return None
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    """Load a complete JSONL object sequence or return an empty sequence."""

    try:
        if path.stat().st_size > 16_000_000:
            return []
        lines = path.read_text(encoding="utf-8").splitlines()
        values = [json.loads(line) for line in lines]
    except (OSError, json.JSONDecodeError):
        return []
    return values if all(isinstance(value, dict) for value in values) else []


def _text(value: bytes | str | None) -> str:
    if value is None:
        return ""
    return value.decode(errors="replace") if isinstance(value, bytes) else value
