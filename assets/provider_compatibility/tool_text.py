"""Normalize leaked Gemma tool tokens from compatible endpoints.

This is vendor-specific normalization for locally hosted Gemma-compatible
servers, not part of the OpenAI protocol. It exists only because the course's
local infrastructure leaks these control tokens into otherwise OpenAI-shaped
completions.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

_START = "<|tool_call>"
_END = "<tool_call|>"
_CALL = re.compile(r"<\|tool_call>call:(\w+)\{(.*?)\}<tool_call\|>", re.DOTALL)
_QUOTED = re.compile(r"<\|\"\|>(.*?)<\|\"\|>", re.DOTALL)
# A bare key follows "{" or ","; string values are matched first so that text
# inside them, such as "a, b: c", is never mistaken for a key.
_KEY = re.compile(r'(?P<string>"(?:\\.|[^"\\])*")|(?P<prefix>[{,]\s*)(?P<key>[A-Za-z_]\w*)\s*:')


@dataclass(frozen=True)
class ParsedToolCall:
    """A tool name and JSON arguments recovered from leaked token text."""

    name: str
    arguments: str


class ToolCallTextParser:
    """Incrementally remove complete Gemma tool tokens from streamed text."""

    def __init__(self) -> None:
        self._buffer = ""
        self._calls: list[ParsedToolCall] = []

    def feed(self, fragment: str) -> str:
        """Accept one content fragment and return text safe to display."""

        self._buffer += fragment
        visible: list[str] = []
        while (start := self._buffer.find(_START)) >= 0:
            end = self._buffer.find(_END, start + len(_START))
            if end < 0:
                break
            stop = end + len(_END)
            block = self._buffer[start:stop]
            parsed = parse_tool_call(block)
            visible.append(self._buffer[:start] if parsed else self._buffer[:stop])
            if parsed:
                self._calls.append(parsed)
            self._buffer = self._buffer[stop:]
        # Hold back an unfinished call, or text that may begin a start marker.
        held = start if start >= 0 else len(self._buffer) - _partial_marker_length(self._buffer)
        visible.append(self._buffer[:held])
        self._buffer = self._buffer[held:]
        return "".join(visible)

    def finish(self) -> tuple[str, list[ParsedToolCall]]:
        """Return dangling text and every complete parsed call."""

        trailing = self._buffer
        self._buffer = ""
        calls = self._calls
        self._calls = []
        return trailing, calls


def parse_tool_call(value: str) -> ParsedToolCall | None:
    """Parse one complete Gemma call, returning ``None`` when malformed."""

    match = _CALL.fullmatch(value)
    if match is None:
        return None
    name, body = match.groups()
    try:
        arguments = _arguments_json(body)
    except (json.JSONDecodeError, ValueError):
        return None
    return ParsedToolCall(name, arguments)


def _arguments_json(body: str) -> str:
    protected = _QUOTED.sub(lambda match: json.dumps(match.group(1)), body)
    candidate = _KEY.sub(_quote_key, "{" + protected + "}")
    arguments = json.loads(candidate)
    if not isinstance(arguments, dict):
        raise ValueError("tool arguments must be an object")
    return json.dumps(arguments, separators=(",", ":"), sort_keys=True)


def _quote_key(match: re.Match[str]) -> str:
    if match["string"] is not None:
        return match["string"]
    return f'{match["prefix"]}"{match["key"]}":'


def _partial_marker_length(value: str) -> int:
    maximum = min(len(value), len(_START) - 1)
    for length in range(maximum, 0, -1):
        if value.endswith(_START[:length]):
            return length
    return 0
