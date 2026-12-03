"""Task-owned synchronous OpenAI-compatible endpoint simulator.

The simulator deliberately records the complete request body before selecting a
scripted response.  Assessment checks can therefore assert the wire protocol
(``messages``, ``tools`` and native tool calls) independently of the response
text.  It is still an offline simulator: it never interprets a model response
or makes a real network request.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


SYSTEM_MESSAGE_ERROR = "System message must be at the beginning."


def misplaced_system_message(body: object) -> bool:
    """Return whether a chat request has a system message after index 0."""

    messages = body.get("messages") if isinstance(body, dict) else None
    if not isinstance(messages, list):
        return False
    return any(
        isinstance(message, dict) and message.get("role") == "system"
        for message in messages[1:]
    )


@dataclass(frozen=True)
class EndpointSession:
    """Connection details and captured request bodies for one simulator run."""

    base_url: str
    requests: list[dict[str, Any]]


@contextmanager
def openai_endpoint(
    responses: Sequence[dict[str, Any]] | Path,
    *,
    log_path: Path | None = None,
    on_request: Callable[[int, dict[str, Any]], None] | None = None,
) -> Iterator[EndpointSession]:
    """Serve scripted complete or streaming chat-completion responses locally."""

    scripted = _load_responses(responses)
    requests: list[dict[str, Any]] = []
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 - standard-library hook name
            length = int(self.headers.get("Content-Length", "0"))
            try:
                body = json.loads(self.rfile.read(length))
            except (json.JSONDecodeError, UnicodeDecodeError):
                self.send_error(400, "request body must be JSON")
                return
            if misplaced_system_message(body):
                # Real single-system chat templates (e.g. vLLM serving Qwen)
                # reject this; record the request, but keep the script aligned.
                with lock:
                    requests.append(body)
                    _append_log(log_path, body)
                self._send_json_error(400, SYSTEM_MESSAGE_ERROR)
                return
            with lock:
                requests.append(body)
                _append_log(log_path, body)
                response = scripted.pop(0) if scripted else None
                request_index = len(requests) - 1
            if on_request is not None:
                on_request(request_index, body)
            if response is None:
                self.send_error(500, "endpoint script exhausted")
                return
            if bool(body.get("stream")) != bool(response.get("stream")):
                self.send_error(400, "scripted response has wrong streaming mode")
                return
            if response.get("stream"):
                self._send_stream(response)
            else:
                self._send_complete(response)

        def log_message(self, _format: str, *args: object) -> None:
            return

        def _send_json_error(self, status: int, message: str) -> None:
            encoded = json.dumps(
                {
                    "error": {
                        "message": message,
                        "type": "BadRequestError",
                        "param": None,
                        "code": status,
                    }
                }
            ).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def _send_complete(self, response: dict[str, Any]) -> None:
            payload = _completion_with_calls(
                response.get("content", ""),
                response.get("tool_calls"),
                response.get("usage"),
            )
            encoded = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def _send_stream(self, response: dict[str, Any]) -> None:
            chunks = response.get("chunks")
            if chunks is None:
                fragments = response.get("fragments", [])
                chunks = [{"content": fragment} for fragment in fragments]
            if not isinstance(chunks, list) or any(
                not isinstance(chunk, dict) for chunk in chunks
            ):
                self.send_error(500, "stream chunks must be objects")
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            for chunk in chunks:
                try:
                    delay = float(chunk.get("delay_seconds", 0))
                    if not 0 <= delay <= 5:
                        raise ValueError(
                            "stream chunk delay must be between 0 and 5 seconds"
                        )
                    time.sleep(delay)
                    payload = _chunk(
                        content=chunk.get("content", ""),
                        tool_calls=chunk.get("tool_calls"),
                    )
                except (TypeError, ValueError) as exc:
                    self.send_error(500, str(exc))
                    return
                try:
                    self.wfile.write(_sse(payload))
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    return  # An interrupted generation intentionally closes the stream.
            try:
                self.wfile.write(_sse(_usage_chunk()))
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        yield EndpointSession(f"http://{host}:{port}/v1", requests)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def endpoint_environment(session: EndpointSession) -> dict[str, str]:
    """Return canonical agent configuration for a simulator session."""

    return {
        "AGENT_LLM_PROVIDER": "openai-compatible",
        "AGENT_MAX_RETRIES": "0",
        "OPENAI_API_KEY": "assessment-key",
        "OPENAI_BASE_URL": session.base_url,
        "OPENAI_MODEL": "gemma-assessment",
    }


def _load_responses(value: Sequence[dict[str, Any]] | Path) -> list[dict[str, Any]]:
    loaded = (
        json.loads(value.read_text(encoding="utf-8"))
        if isinstance(value, Path)
        else value
    )
    if not isinstance(loaded, Sequence) or isinstance(loaded, (str, bytes)):
        raise TypeError("endpoint script must be a sequence")
    if any(not isinstance(item, dict) for item in loaded):
        raise TypeError("endpoint responses must be objects")
    return [dict(item) for item in loaded]


def _append_log(path: Path | None, body: dict[str, Any]) -> None:
    if path is None:
        return
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(body, sort_keys=True) + "\n")


def _completion_with_calls(
    content: str,
    tool_calls: Sequence[dict[str, Any]] | None = None,
    usage: dict[str, int] | None = None,
) -> dict[str, Any]:
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if tool_calls:
        message["tool_calls"] = [_tool_call_payload(call) for call in tool_calls]
    return {
        "id": "assessment-completion",
        "object": "chat.completion",
        "created": 0,
        "model": "gemma-assessment",
        "choices": [
            {
                "index": 0,
                "message": message,
                "finish_reason": "stop",
            }
        ],
        "usage": (
            {**usage, "total_tokens": sum(usage.values())}
            if usage
            else {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
        ),
    }


def _chunk(
    content: str = "",
    tool_calls: Sequence[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if not isinstance(content, str):
        raise TypeError("stream chunk content must be a string")
    delta: dict[str, Any] = {"content": content}
    if tool_calls:
        delta["tool_calls"] = [
            {
                "index": int(call.get("index", index)),
                **_tool_call_payload(call),
            }
            for index, call in enumerate(tool_calls)
        ]
    return {
        "id": "assessment-stream",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": "gemma-assessment",
        "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
    }


def _tool_call_payload(call: dict[str, Any]) -> dict[str, Any]:
    """Normalize a concise script call into OpenAI's function-call shape."""

    if not isinstance(call, dict):
        raise TypeError("tool call must be an object")
    call_id = call.get("id")
    name = call.get("name")
    arguments = call.get("arguments", "")
    if not all(isinstance(value, str) for value in (call_id, name, arguments)):
        raise ValueError("tool call id, name and arguments must be strings")
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


def _usage_chunk() -> dict[str, Any]:
    return {
        "id": "assessment-stream",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": "gemma-assessment",
        "choices": [],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }


def _sse(payload: dict[str, Any]) -> bytes:
    return f"data: {json.dumps(payload)}\n\n".encode()
