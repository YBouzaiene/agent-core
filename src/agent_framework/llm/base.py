"""Stable types at the language-model boundary."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, TypedDict


class FunctionCall(TypedDict):
    name: str
    arguments: str


class ToolCallMessage(TypedDict):
    id: str
    type: Literal["function"]
    function: FunctionCall


class Message(TypedDict, total=False):
    role: Literal["system", "user", "assistant", "tool"]
    content: str | None
    tool_calls: list[ToolCallMessage]
    tool_call_id: str


@dataclass(frozen=True)
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            self.prompt_tokens + other.prompt_tokens,
            self.completion_tokens + other.completion_tokens,
        )

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str

    def as_message_payload(self) -> ToolCallMessage:
        return {
            "id": self.id,
            "type": "function",
            "function": {"name": self.name, "arguments": self.arguments},
        }


@dataclass(frozen=True)
class Response:
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)

    def as_assistant_message(self) -> Message:
        # Content is null only for a tool-call message without text; keep "" otherwise.
        content = self.content if self.content or not self.tool_calls else None
        message: Message = {"role": "assistant", "content": content}
        if self.tool_calls:
            message["tool_calls"] = [call.as_message_payload() for call in self.tool_calls]
        return message


@dataclass(frozen=True)
class StreamChunk:
    delta: str = ""
    usage: Usage | None = None
    tool_calls: list[ToolCall] | None = None


class LLMError(Exception):
    """Provider-independent model failure, optionally with partial evidence."""

    def __init__(self, message: str, response: Response | None = None) -> None:
        super().__init__(message)
        self.response = response


class ResponseInterrupted(Exception):
    """A user interrupted a streamed response."""

    def __init__(self, response: Response) -> None:
        super().__init__("model response interrupted")
        self.response = response


class LLMClient(Protocol):
    def complete(self, messages: list[Message], tools: list[dict[str, Any]]) -> Response:
        """Return one complete response."""

    def stream(self, messages: list[Message], tools: list[dict[str, Any]]) -> Iterator[StreamChunk]:
        """Yield response deltas and a final usage snapshot."""
