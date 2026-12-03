# Week 2 tool and trace protocol

This document adds the Week 2 requirements to the Week 1 command, model,
result, HTTP, and trace protocol, which remains in force
([`PROTOCOL-week-01.md`](PROTOCOL-week-01.md) in this
repository is its detailed reference). It is the exact observable interface
that the Week 2 checks use; internal class names and libraries are free. The
shared [agent contract](CONTRACT.md) and
[assessment protocol](ASSESSMENT-PROTOCOL.md) repeat the core Week 1
rules and give common details; they also describe later weeks' features, which
are not required yet.

## Launch and settings

Keep the Week 1 commands; the run options below now take effect:

```text
agent chat WORKSPACE
agent run --workspace WORKSPACE --task TASK.md --output RESULT.json
          [--mode chat] [--permission-mode prompt|allow|deny]
          [--max-iterations POSITIVE_INTEGER]
```

`--mode` accepts `chat`. `--permission-mode` accepts `prompt`, `allow`, or
`deny`. Both `chat` and `run` take the mode from `AGENT_PERMISSION_MODE`
(default `prompt`); for `run` an explicit `--permission-mode` takes precedence.
`run` never reads decisions from stdin, so in `prompt` mode it denies every
risky call. Graded runs pass `--permission-mode` explicitly.
`--max-iterations` overrides `AGENT_MAX_ITERATIONS` (default 20) and must be a
positive integer. Invalid arguments or configuration produce a readable CLI
error, exit 2, and no started session.

All Week 1 model settings remain available: `AGENT_LLM_PROVIDER`,
`AGENT_FAKE_SCRIPT`, `AGENT_TRACE_PATH`, `OPENAI_BASE_URL`, `OPENAI_MODEL`,
`OPENAI_API_KEY`, and `AGENT_MAX_RETRIES`.

## Native tool calls

Send the registered functions in the OpenAI-compatible `tools` request field
using function schemas with object parameters. `required` lists required
arguments; reject unknown keys and type mismatches. JSON booleans do not count
as integers. Keep the call id when returning the result to the model. For a
response with multiple calls, process calls in listed order and append exactly
one `role: "tool"` message for each id before the next model request.

The Week 2 tools are:

| Name | Arguments | Success observation |
| --- | --- | --- |
| `read_file` | `path:string`; optional `start_line:int` (1-based), `max_lines:int` (positive) | Object with `path` and `content`; line metadata is optional. |
| `list_files` | optional `path:string`, default `.` | Array of workspace-relative file paths. |
| `write_file` | `path:string`, `content:string` | Object with `path`; byte count is optional. |

The tool message sent to the model contains the JSON-encoded envelope
`{"ok":true,"result":...}` with the success observation as `result`, or the
error envelope described under "Errors and permission".

All paths are relative to the selected workspace. Reject absolute paths,
`..` escapes, and symlink escapes before permission or execution. Read and list
are safe. Write is risky. Validation precedes permission, which precedes the
side effect. A validation failure produces a structured error result and no
`permission_decision` event.

### Calls in the model conversation

A response that proposes calls becomes one assistant message with
`tool_calls`, followed by one tool message per call, in the same order. The
assistant message's `content` is the response text, or `null` when the response
has no text:

```json
[
  {"role":"assistant","content":null,"tool_calls":[
    {"id":"call-1","type":"function",
     "function":{"name":"read_file","arguments":"{\"path\":\"notes.txt\"}"}}]},
  {"role":"tool","tool_call_id":"call-1",
   "content":"{\"ok\":true,\"result\":{\"path\":\"notes.txt\",\"content\":\"hello\\n\"}}"}
]
```

`arguments` is the JSON-encoded string proposed by the model. Each later
request in the same turn repeats the earlier user, assistant, and tool messages
unchanged. If a turn fails or is interrupted after some tool exchanges have
completed, keep the user message and those completed assistant and tool messages
in the conversation history; the failed or interrupted response itself does not
enter history. In `chat`, streamed responses deliver calls incrementally under
`choices[].delta.tool_calls`; join the argument fragments of each call before
validating it. Using the supplied SDK for this is acceptable.

In a fake script, a response proposes calls with a `tool_calls` list. Each
entry has `id`, `name`, and a JSON-string `arguments` value; `content` and
`usage` remain optional:

```json
[
  {"tool_calls":[{"id":"call-1","name":"read_file",
                  "arguments":"{\"path\": \"notes.txt\"}"}],
   "usage":{"prompt_tokens":11,"completion_tokens":4}},
  {"content":"The note says hello.",
   "usage":{"prompt_tokens":19,"completion_tokens":5}}
]
```

### Errors and permission

Errors sent to the model use the shared envelope, for example:

```json
{"ok":false,"error":{"type":"invalid_arguments","message":"path escapes workspace"}}
```

Public error types include `unknown_tool`, `invalid_arguments`,
`permission_denied`, and `tool_error`. Error wording is not fixed. Unknown or
invalid calls, including arguments that are not valid JSON, still receive
their paired tool response. A denied call does not execute.

In prompt mode, print the proposed tool name and JSON arguments before reading
one decision line. Accept `a`/`allow`, `d`/`deny`, and `m`/`modify`
case-insensitively after trimming whitespace. Empty input denies; unrecognised
input prompts again. For modify, read one further line containing a JSON object
of replacement arguments, then validate those arguments again. Valid
replacement arguments execute without a further question. Never execute the
original proposal after a modification. If the replacement is not valid
JSON or fails validation, nothing executes and the call receives a failed tool
result.

## Bounded observations

Serialise the complete tool result as JSON and bound the model-visible string
to 12,000 characters. If truncation is needed, keep the envelope valid JSON and
add `truncated: true` and a nonempty `note` to the envelope itself, next to
`ok`; the bounded excerpt may be a string in `result`. Preserve requested
evidence when it fits. The exact string in `tool_result.data.content` is the
observation sent to the model. Terminal display can be shorter and must not
change the model's observation.

## Trace events and evidence

Use the Week 1 JSONL envelope and stable session id. `llm_request.tool_count`
reports the number of tool schemas in the request, and `llm_response.tool_calls`
lists the ids of the proposed calls. Week 2 adds:

| Event | Required data |
| --- | --- |
| `tool_call` | `id`, `name`, and JSON-encoded `arguments` from the model call. |
| `permission_decision` | `id`, `tool`, and `decision` (`allow`, `deny`, or `modify`). A `reason` may be included. |
| `tool_result` | `id`, `tool`, `ok`; `content` (the exact bounded JSON string sent to the model); and final normalised `arguments`. Include `error` on failure. |

For a call that requires permission, the trace event order is `tool_call`,
`permission_decision`, then `tool_result`, followed by the next `llm_request`.
Invalid arguments and unknown tools have no permission event. The decision is
made before invocation. Trace order by itself records protocol events; the
checks establish side effects by inspecting the resulting workspace and by
testing denied and modified calls.

## Result

The Week 1 result JSON envelope remains in force. One iteration is one model
request together with the tool calls it proposes; `iterations` counts them,
and a request that fails also counts. The calls proposed by the last permitted
request still execute and receive their tool results; the run then sends no
further request, uses status `max_iterations`, exits 1, and executes no further
tools. Successful tool calls and model responses contribute to the same trace
session; usage counts are provider-reported, not estimates. The required tests
and fixtures are listed in the assignment in Artemis; the fixture format is in [the fixture guide](tests/fixtures/README.md).
