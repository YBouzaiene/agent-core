"""Student-owned OpenAI-compatible provider adapter."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import openai
from openai import OpenAI

from agent_framework.config import AgentConfig
from agent_framework.llm.base import (
    LLMError,
    Message,
    Response,
    StreamChunk,
    ToolCall,
    Usage,
)
from agent_framework.llm.tool_text import ParsedToolCall, ToolCallTextParser


def _usage(raw: Any) -> Usage:
    """Translate the SDK usage object; a missing object or counter counts as zero."""

    if raw is None:
        return Usage()
    return Usage(raw.prompt_tokens or 0, raw.completion_tokens or 0)


def _complete_calls(raw_calls: Any) -> list[ToolCall]:
    """Translate the tool calls of a complete (non-streamed) reply."""

    return [
        ToolCall(call.id or "", call.function.name or "", call.function.arguments or "")
        for call in (raw_calls or [])
    ]


class _CallAssembler:
    """Join streamed tool-call fragments by their index."""

    def __init__(self) -> None:
        self._parts: dict[int, dict[str, str]] = {}

    def add(self, fragments: Any) -> None:
        for position, fragment in enumerate(fragments or []):
            index = fragment.index if fragment.index is not None else position
            part = self._parts.setdefault(index, {"id": "", "name": "", "arguments": ""})
            if fragment.id:
                part["id"] = fragment.id
            function = fragment.function
            if function is not None:
                if function.name:
                    part["name"] = function.name
                if function.arguments:
                    part["arguments"] += function.arguments

    def calls(self) -> list[ToolCall]:
        return [
            ToolCall(part["id"], part["name"], part["arguments"])
            for _, part in sorted(self._parts.items())
        ]


class OpenAICompatibleClient:
    def __init__(self, config: AgentConfig) -> None:
        """Configure the synchronous SDK without making a request."""

        self._text_calls = 0
        self.model = config.model or ""
        self.max_output_tokens = config.max_output_tokens
        try:
            self._client = OpenAI(
                api_key=config.api_key,
                base_url=config.base_url,
                max_retries=config.max_retries,
            )
        except openai.OpenAIError as error:
            raise LLMError(f"cannot configure the model client: {error}") from error

    def _text_tool_calls(self, parsed: list[ParsedToolCall]) -> list[ToolCall]:
        """Give calls written as text ids that stay unique for the whole session."""

        calls = []
        for item in parsed:
            self._text_calls += 1
            calls.append(ToolCall(f"text-call-{self._text_calls}", item.name, item.arguments))
        return calls

    def _arguments(self, messages: list[Message], tools: list[dict[str, Any]]) -> dict[str, Any]:
        arguments: dict[str, Any] = {"model": self.model, "messages": messages}
        if tools:
            arguments["tools"] = tools
        if self.max_output_tokens is not None:
            arguments["max_tokens"] = self.max_output_tokens
        return arguments

    def complete(self, messages: list[Message], tools: list[dict[str, Any]]) -> Response:
        """Request one non-streaming response and translate it."""

        try:
            completion = self._client.chat.completions.create(**self._arguments(messages, tools))
            message = completion.choices[0].message
            content = message.content or ""
            calls = _complete_calls(getattr(message, "tool_calls", None))
            usage = _usage(completion.usage)
            if not calls:
                parser = ToolCallTextParser()
                visible = parser.feed(content)
                trailing, parsed = parser.finish()
                content = visible + trailing
                calls = self._text_tool_calls(parsed)
        except Exception as error:
            raise LLMError(f"model request failed: {error}") from error
        return Response(content=content, tool_calls=calls, usage=usage)

    def stream(self, messages: list[Message], tools: list[dict[str, Any]]) -> Iterator[StreamChunk]:
        """Request a streamed response and yield it through the stable types."""

        text = ""
        usage = Usage()
        assembler = _CallAssembler()
        parser = ToolCallTextParser()
        native = False
        try:
            events = self._client.chat.completions.create(
                **self._arguments(messages, tools),
                stream=True,
                stream_options={"include_usage": True},
            )
            for event in events:
                if event.choices:
                    delta = event.choices[0].delta
                    if delta.content:
                        safe = parser.feed(delta.content)
                        text += safe
                        if safe:
                            yield StreamChunk(delta=safe)
                    native = native or bool(getattr(delta, "tool_calls", None))
                    assembler.add(getattr(delta, "tool_calls", None))
                if event.usage is not None:
                    usage = _usage(event.usage)
            trailing, parsed = parser.finish()
            if trailing:
                text += trailing
                yield StreamChunk(delta=trailing)
            calls = assembler.calls() if native else self._text_tool_calls(parsed)
            if usage != Usage() or calls:
                yield StreamChunk(usage=usage, tool_calls=calls or None)
        except Exception as error:
            partial = (
                Response(content=text, tool_calls=assembler.calls(), usage=usage) if text else None
            )
            raise LLMError(f"model request failed: {error}", partial) from error
