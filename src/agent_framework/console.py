"""Small terminal renderer for streamed Markdown."""

from __future__ import annotations

from collections.abc import Iterator

from rich.console import Console
from rich.live import Live
from rich.markdown import Markdown

from agent_framework.llm.base import Response, ResponseInterrupted, StreamChunk, ToolCall, Usage


class AgentConsole:
    def __init__(self, console: Console | None = None) -> None:
        self.console = console or Console()

    def render_stream(self, chunks: Iterator[StreamChunk]) -> Response:
        text = ""
        usage = Usage()
        tool_calls: list[ToolCall] = []
        try:
            with Live(Markdown(""), console=self.console, refresh_per_second=12) as live:
                for chunk in chunks:
                    text += chunk.delta
                    usage = chunk.usage or usage
                    tool_calls = chunk.tool_calls or tool_calls
                    live.update(Markdown(text))
        except KeyboardInterrupt as error:
            raise ResponseInterrupted(Response(text, tool_calls, usage)) from error
        finally:
            close = getattr(chunks, "close", None)
            if callable(close):
                close()
        return Response(text, tool_calls, usage)
