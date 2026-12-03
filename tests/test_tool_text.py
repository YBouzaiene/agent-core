"""Offline tests for the supplied Gemma-compatible token adapter."""

from __future__ import annotations

import json
import unittest

try:  # Run here, beside the supplied tool_text.py.
    from tool_text import ToolCallTextParser, parse_tool_call
except ModuleNotFoundError:  # Copied into your tests/ beside your package's copy.
    from agent_framework.llm.tool_text import ToolCallTextParser, parse_tool_call


class ToolCallTextTests(unittest.TestCase):
    def test_withholds_split_marker_and_returns_structured_call(self) -> None:
        parser = ToolCallTextParser()

        visible = parser.feed("Reading next. <|tool_")
        visible += parser.feed('call>call:read_file{path:<|"|>src/agent.py<|"|>}<tool_call|>')
        trailing, calls = parser.finish()

        self.assertEqual(visible + trailing, "Reading next. ")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].name, "read_file")
        self.assertEqual(calls[0].arguments, '{"path":"src/agent.py"}')

    def test_supports_lists_numbers_and_multiple_arguments(self) -> None:
        parsed = parse_tool_call(
            '<|tool_call>call:run_command{arguments:[<|"|>pytest<|"|>,'
            '<|"|>-q<|"|>],timeout:30,purpose:<|"|>verification<|"|>}<tool_call|>'
        )

        self.assertIsNotNone(parsed)
        self.assertEqual(
            parsed.arguments,
            '{"arguments":["pytest","-q"],"purpose":"verification","timeout":30}',
        )

    def test_malformed_call_remains_visible_and_inert(self) -> None:
        value = '<|tool_call>call:read_file{path:<|"|>unterminated}<tool_call|>'
        parser = ToolCallTextParser()

        visible = parser.feed(value)
        trailing, calls = parser.finish()

        self.assertEqual(visible + trailing, value)
        self.assertEqual(calls, [])

    def test_multiple_calls_and_incomplete_tail_survive_finish_and_reset(self) -> None:
        parser = ToolCallTextParser()
        first = '<|tool_call>call:read_file{path:<|"|>a.py<|"|>}<tool_call|>'
        second = '<|tool_call>call:list_files{path:<|"|>src<|"|>}<tool_call|>'

        visible = parser.feed("before " + first + " between " + second + " <|tool_")
        tail, calls = parser.finish()

        self.assertEqual(visible + tail, "before  between  <|tool_")
        self.assertEqual([call.name for call in calls], ["read_file", "list_files"])
        self.assertEqual(calls[0].arguments, '{"path":"a.py"}')
        self.assertEqual(calls[1].arguments, '{"path":"src"}')

        # finish() resets both the carry buffer and the accumulated call list.
        visible_again = parser.feed("ordinary text")
        tail_again, calls_again = parser.finish()
        self.assertEqual(visible_again + tail_again, "ordinary text")
        self.assertEqual(calls_again, [])

    def test_text_inside_a_string_value_is_never_taken_for_a_key(self) -> None:
        content = "hello, key: value\nreturn {name: value}"
        parsed = parse_tool_call(
            '<|tool_call>call:write_file{path:<|"|>a.py<|"|>,'
            f'content:<|"|>{content}<|"|>}}<tool_call|>'
        )

        self.assertIsNotNone(parsed)
        self.assertEqual(json.loads(parsed.arguments), {"path": "a.py", "content": content})
