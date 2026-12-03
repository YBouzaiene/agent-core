"""Bounded, shell-free subprocess execution for assessment helpers."""

from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Literal

DEFAULT_OUTPUT_LIMIT = 64 * 1024
# In truncating mode, three quarters of the limit keep the start of the output
# and the remaining quarter keeps the end of each stream (split between both).
HEAD_FRACTION = 0.75


class OutputLimitExceeded(RuntimeError):
    """Raised after captured stdout and stderr together exceed the limit."""

    def __init__(
        self,
        arguments: Sequence[str],
        stdout: str,
        stderr: str,
        limit: int,
    ) -> None:
        self.arguments = tuple(arguments)
        self.stdout = stdout
        self.stderr = stderr
        self.limit = limit
        super().__init__(f"process output exceeded {limit} bytes: {self.arguments!r}")


class BoundedCompletedProcess(subprocess.CompletedProcess):
    """A completed process that also reports whether output was truncated."""

    def __init__(self, args, returncode, stdout, stderr, output_truncated=False):
        super().__init__(args, returncode, stdout, stderr)
        self.output_truncated = output_truncated


def run_bounded(
    arguments: Sequence[str],
    cwd: Path,
    timeout: float,
    env: Mapping[str, str] | None = None,
    *,
    max_output_bytes: int = DEFAULT_OUTPUT_LIMIT,
    input_text: str | None = None,
    on_overflow: Literal["raise", "truncate"] = "raise",
) -> BoundedCompletedProcess:
    """Run an argument-list command with timeout and combined output bounds.

    ``env`` has the same meaning as ``subprocess.Popen``: when supplied it is
    the complete child environment. No shell is ever invoked. A timeout raises
    ``subprocess.TimeoutExpired`` after terminating the process group; output
    captured before termination is available on the exception as text. The
    limit applies to stdout plus stderr together.

    With ``on_overflow="raise"`` (the default), output over ``max_output_bytes``
    raises ``OutputLimitExceeded`` after terminating the process group. With
    ``on_overflow="truncate"`` the process keeps running to completion or
    timeout; reading continues, but only the start of the output and the end of
    each stream are kept, joined by a ``... N bytes omitted ...`` line, and the
    result's ``output_truncated`` is true. At most ``max_output_bytes`` are ever
    buffered in either mode. A ``TimeoutExpired`` raised in truncating mode
    carries the same ``output_truncated`` attribute.
    """

    argv = _arguments(arguments)
    if timeout <= 0:
        raise ValueError("timeout must be positive")
    if max_output_bytes < 1:
        raise ValueError("max_output_bytes must be positive")
    if on_overflow not in ("raise", "truncate"):
        raise ValueError("on_overflow must be 'raise' or 'truncate'")
    process = subprocess.Popen(
        argv,
        cwd=cwd,
        env=dict(env) if env is not None else None,
        stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        shell=False,
        start_new_session=os.name == "posix",
        creationflags=(
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0
        ),
    )
    writer = None
    if input_text is not None:

        def write_input():
            try:
                process.stdin.write(input_text.encode())
                process.stdin.close()
            except (BrokenPipeError, OSError):
                pass

        writer = threading.Thread(target=write_input, daemon=True)
        writer.start()
    try:
        stdout, stderr, exceeded = _collect(
            process, timeout, max_output_bytes, truncate=on_overflow == "truncate"
        )
    finally:
        if writer is not None:
            writer.join(timeout=1)
    if exceeded and on_overflow == "raise":
        raise OutputLimitExceeded(argv, stdout, stderr, max_output_bytes)
    if process.returncode is None:
        raise RuntimeError("bounded process did not terminate")
    return BoundedCompletedProcess(argv, process.returncode, stdout, stderr, exceeded)


def _arguments(arguments: Sequence[str]) -> list[str]:
    if isinstance(arguments, (str, bytes)):
        raise TypeError("arguments must be a sequence of command arguments")
    argv = list(arguments)
    if not argv or not all(isinstance(argument, str) and argument for argument in argv):
        raise ValueError("arguments must contain non-empty strings")
    return argv


def _collect(
    process: subprocess.Popen[bytes],
    timeout: float,
    limit: int,
    *,
    truncate: bool = False,
) -> tuple[str, str, bool]:
    buffers = [bytearray(), bytearray()]
    tails = [bytearray(), bytearray()]
    omitted = [0, 0]
    total = 0
    head_limit = int(limit * HEAD_FRACTION) if truncate else limit
    tail_limit = (limit - head_limit) // 2
    lock = threading.Lock()
    exceeded = threading.Event()

    def keep_tail(index: int, data: bytes) -> None:
        kept = data[-tail_limit:] if tail_limit else b""
        omitted[index] += len(data) - len(kept)
        tail = tails[index]
        tail.extend(kept)
        excess = len(tail) - tail_limit
        if excess > 0:
            del tail[:excess]
            omitted[index] += excess

    def read_stream(stream, index: int) -> None:
        nonlocal total
        while True:
            chunk = stream.read(8192)
            if not chunk:
                return
            with lock:
                remaining = head_limit - total
                accepted = chunk[: max(0, remaining)]
                buffers[index].extend(accepted)
                total += len(accepted)
                if len(accepted) == len(chunk):
                    continue
                if not truncate:
                    exceeded.set()
                    return
                keep_tail(index, chunk[len(accepted) :])

    threads = [
        threading.Thread(
            target=read_stream,
            args=(stream, index),
            daemon=True,
        )
        for index, stream in enumerate((process.stdout, process.stderr))
    ]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + timeout
    timed_out = False
    while True:
        if exceeded.is_set():
            _kill_process_group(process)
            break
        if process.poll() is not None:
            # A child can keep the pipes open after the command exits.  Clean
            # up the process group before waiting for the reader threads.
            _kill_process_group(process)
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            timed_out = True
            _kill_process_group(process)
            break
        exceeded.wait(min(remaining, 0.02))

    # Keep cleanup bounded even when a portable fallback cannot terminate a
    # descendant holding a pipe open.  Reader threads are joined before their
    # streams are closed; closing an active pipe can itself block.
    cleanup_deadline = time.monotonic() + 1.0
    while process.poll() is None:
        remaining = cleanup_deadline - time.monotonic()
        if remaining <= 0:
            _kill_process_group(process)
            break
        try:
            process.wait(timeout=min(remaining, 0.05))
        except subprocess.TimeoutExpired:
            continue
    for thread in threads:
        remaining = cleanup_deadline - time.monotonic()
        if remaining > 0:
            thread.join(timeout=remaining)
    for stream, thread in zip((process.stdout, process.stderr), threads):
        if stream is not None and not thread.is_alive():
            stream.close()
    for thread in threads:
        thread.join(timeout=1)
    with lock:
        stdout, stderr = (
            _joined(buffers[index], tails[index], omitted[index]) for index in (0, 1)
        )
        was_truncated = any(omitted)
    if timed_out:
        error = subprocess.TimeoutExpired(
            process.args, timeout, output=stdout, stderr=stderr
        )
        error.output_truncated = was_truncated
        raise error
    return stdout, stderr, exceeded.is_set() or was_truncated


def _joined(head: bytearray, tail: bytearray, omitted: int) -> str:
    """Decode a kept head and tail around a marker naming the dropped bytes."""

    text = bytes(head).decode(errors="replace")
    if not omitted:
        return text + bytes(tail).decode(errors="replace")
    separator = "" if text.endswith("\n") or not text else "\n"
    marker = f"{separator}... {omitted} bytes omitted ...\n"
    return text + marker + bytes(tail).decode(errors="replace")


def _kill_process_group(process: subprocess.Popen[bytes]) -> None:
    """Terminate a process and its descendants where the platform permits."""

    if os.name == "posix":
        try:
            os.killpg(process.pid, signal.SIGKILL)
            return
        except (ProcessLookupError, OSError):
            pass
    try:
        process.kill()
    except ProcessLookupError:
        pass
