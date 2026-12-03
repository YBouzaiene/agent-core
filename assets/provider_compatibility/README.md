# Supplied provider-compatibility helper

`tool_text.py` is instructor-provided compatibility support for a local
Gemma-compatible endpoint that leaks tool-control tokens inside an otherwise
OpenAI-shaped response. It is not part of the OpenAI protocol, does not provide
an HTTP client, and is not a student assignment to implement a parser.

## Integrating with a streamed response

Copy `tool_text.py` into the existing agent package (for example,
`src/agent_framework/llm/tool_text.py`) and import
`ToolCallTextParser` and `ParsedToolCall` from that module. When processing
content deltas:

1. Create one parser for the response.
2. Pass each content fragment to `feed(fragment)` and append/display only the
   returned safe text. A partial marker is retained rather than exposed.
3. At end of stream, call `finish()`. Append/display its dangling ordinary text.
   Complete parsed calls are returned separately; incomplete blocks stay
   visible and inert, and malformed complete blocks remain visible.
4. Convert each parsed `{name, arguments}` into the agent's ordinary native
   tool-call representation. Send it through the existing schema validation,
   permission, dispatcher and trace path. Do not invoke provider-specific tools
   directly from the adapter.

The adapter only normalizes this one transport artifact. It does not establish
that a tool call is valid, authorized, safe, or useful. The existing public tool
boundary remains responsible for those decisions.

## Run the supplied tests

The helper includes tests of marker parsing and text preservation. After preparing
Week 6, you can run them from your student project root:

```bash
python -m pytest assets/provider_compatibility -q
```

The tests cover split markers, visible-text preservation, JSON argument
normalization, malformed/incomplete blocks, multiple calls, and parser reset
after `finish()`. This optional helper check complements your agent's pytest
suite and system fixtures; it does not replace your own tests of integration
with the HTTP client and normal tool boundary.

The copy under `src/` counts towards the coverage requirement. To bring it
under your own suite, copy `test_tool_text.py` into `tests/` unchanged: beside
the supplied `tool_text.py` it imports that module, and elsewhere it falls back
to `agent_framework.llm.tool_text`. If your copy of the helper lives in another
module, change the fallback import in your copy of the test to that module. The
supplied tests do not cover every line of the helper; add tests for the rest.
