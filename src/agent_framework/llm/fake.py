"""Student-owned deterministic model adapter."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, StrictInt, StrictStr, ValidationError

from agent_framework.llm.base import (
    LLMError,
    Message,
    Response,
    StreamChunk,
    ToolCall,
    Usage,
)


class FakeScriptError(LLMError):
    """The fake script is absent, malformed, or exhausted."""


class _ScriptUsage(BaseModel):
    prompt_tokens: StrictInt = Field(default=0, ge=0)
    completion_tokens: StrictInt = Field(default=0, ge=0)


class _ScriptCall(BaseModel):
    id: StrictStr
    name: StrictStr
    arguments: StrictStr


class _ScriptEntry(BaseModel):
    content: StrictStr = ""
    chunks: list[StrictStr] | None = None
    usage: _ScriptUsage = Field(default_factory=_ScriptUsage)
    tool_calls: list[_ScriptCall] = Field(default_factory=list)

    def as_usage(self) -> Usage:
        return Usage(self.usage.prompt_tokens, self.usage.completion_tokens)

    def as_calls(self) -> list[ToolCall]:
        return [ToolCall(call.id, call.name, call.arguments) for call in self.tool_calls]


class FakeLLMClient:
    def __init__(self, script_path: Path) -> None:
        """Load and validate a non-empty external response script."""

        try:
            raw = json.loads(Path(script_path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise FakeScriptError(f"cannot read fake script {script_path}: {error}") from error
        if isinstance(raw, dict):
            raw = raw.get("responses")
        if not isinstance(raw, list) or not raw:
            raise FakeScriptError("fake script must be a non-empty list of responses")
        try:
            self._entries = [_ScriptEntry.model_validate(item) for item in raw]
        except ValidationError as error:
            raise FakeScriptError(f"invalid fake script entry: {error}") from error
        self._next = 0
        self.requests: list[list[Message]] = []
        self.tool_requests: list[list[dict[str, Any]]] = []

    def _consume(self, messages: list[Message], tools: list[dict[str, Any]]) -> _ScriptEntry:
        self.requests.append([message.copy() for message in messages])
        self.tool_requests.append(list(tools))
        if self._next >= len(self._entries):
            raise FakeScriptError("fake script exhausted: no response left for this request")
        entry = self._entries[self._next]
        self._next += 1
        return entry

    def complete(self, messages: list[Message], tools: list[dict[str, Any]]) -> Response:
        entry = self._consume(messages, tools)
        return Response(content=entry.content, tool_calls=entry.as_calls(), usage=entry.as_usage())

    def stream(self, messages: list[Message], tools: list[dict[str, Any]]) -> Iterator[StreamChunk]:
        entry = self._consume(messages, tools)
        return self._chunks(entry)

    @staticmethod
    def _chunks(entry: _ScriptEntry) -> Iterator[StreamChunk]:
        texts = [entry.content] if entry.chunks is None else entry.chunks
        for text in texts:
            yield StreamChunk(delta=text)
        calls = entry.as_calls()
        yield StreamChunk(usage=entry.as_usage(), tool_calls=calls or None)
