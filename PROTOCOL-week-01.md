# Exercise 1 command, model, and trace protocol

This is the exact observable interface that the Exercise 1 checks use: the
supplied fixture checker (`tests/support/check_agent.py`), the checks in
Artemis, and your own fixtures. Your internal classes, library
choices, prompt wording, and terminal styling are not part of this protocol.
The assignment in Artemis lists the required behaviours, tests, and fixtures.

## Commands, settings, and exit codes

```text
agent chat WORKSPACE
agent run --workspace WORKSPACE --task TASK.md --output RESULT.json
          [--mode chat] [--permission-mode prompt|allow|deny]
          [--max-iterations POSITIVE_INTEGER]
```

`WORKSPACE` must be an existing directory and `TASK.md` an existing file. The
last three options must be accepted and validated; they have no effect on
Exercise 1's single-request turn. Other workflow modes are rejected.

All relative paths, including workspace, task, fake script, trace, and output,
resolve from the process's current working directory. `--workspace` does not
change that directory. Exercise 1 may read the explicitly named task and
response script and write result/trace files; it must not discover or read
other workspace contents. The workspace identifies the setting of the
conversation only.

| Environment variable | Meaning | Default |
| --- | --- | --- |
| `AGENT_LLM_PROVIDER` | `fake` or `openai-compatible` | `fake` |
| `AGENT_FAKE_SCRIPT` | Path to the response JSON; required for `fake` | none |
| `AGENT_TRACE_PATH` | Trace destination | `agent_trace.jsonl` |
| `OPENAI_BASE_URL` | Optional HTTP API base URL; tests always supply a local endpoint | client default |
| `OPENAI_MODEL`, `OPENAI_API_KEY` | Required for `openai-compatible` | none |
| `AGENT_MAX_RETRIES` | HTTP retries per model request, whole number 0–10 | 2 |

Write `AGENT_MAX_RETRIES` as a whole number such as `2`; `one`, `-1`, and `11`
are invalid, and other spellings such as `2.0` need not be accepted. With the
supplied SDK, pass it as `max_retries`: the SDK repeats a failed HTTP request
within the same model request, so a retry adds no `llm_request` event and no
iteration.

Exit codes are **0** for a successful run or a normally closed chat, **1** for a
`run` that ends with any non-success status, and **2** for invalid arguments,
configuration, or fake-script file. Invalid arguments include a task file that
cannot be read as UTF-8 text and an `--output` path that is an existing
directory. `--output` and the trace destination must be different files;
otherwise startup fails with exit 2. Invalid startup prints a readable error
without a raw traceback and creates no result and no trace session. Validate
startup inputs before starting the session. Invalid startup must leave any
existing result or trace files untouched. An unusable trace destination (for
example a directory) is not part of this validation and is not checked.

With the supplied OpenAI SDK, an unset `OPENAI_BASE_URL` uses
`https://api.openai.com/v1`. A configured base URL includes its API prefix, for
example `https://endpoint.example/v1`; append `chat/completions` with one slash.
Do not add a second `/v1`. Keep real endpoint settings out of offline tests.

| Chat command | Required behaviour |
| --- | --- |
| `/help` | List `/help`, `/status`, `/reset`, `/trace`, and `/exit`. |
| `/status` | Print one JSON object with at least `workspace`, `model`, `prompt_tokens`, and `completion_tokens`. |
| `/reset` | Clear conversation history and usage; keep the session and trace. |
| `/trace` | Print the current trace file path. |
| `/exit` or end of input | Close the session cleanly and record `session_end`. |

Blank lines and all slash commands make no model request. Unknown slash commands
print a readable error and leave chat usable. `/reset` does not rewind the fake
response script: each model request consumes the next entry in the same session.

## Fake model input

`AGENT_FAKE_SCRIPT` names a UTF-8 JSON file. Accept either a nonempty list or an
object containing a nonempty `responses` list:

```json
[
  {"content":"Remembered blue.","usage":{"prompt_tokens":7,"completion_tokens":3}},
  {"content":"The colour is blue.","chunks":["The colour ","is blue."],
   "usage":{"prompt_tokens":5,"completion_tokens":2}}
]
```

Alternatively, wrap a nonempty response list in an object:

```json
{"responses":[{"content":"Hello.","usage":{"prompt_tokens":7,"completion_tokens":3}}]}
```

Each request consumes one entry. A `run` response uses `content`, which defaults
to `""`, regardless of `chunks`. A chat stream uses the ordered `chunks` when
they are a list. Omitted or null `chunks` means stream `content`; `chunks: []`
means no text fragments, even if `content` is nonempty. Empty strings are valid
and need not be displayed. Do not require joined chunks to equal `content`;
the supplied examples make them agree for clarity.

| Response field/value | Valid? | Meaning |
| --- | --- | --- |
| `content` omitted or `""` | Yes | Empty non-streaming answer. |
| `content: null` or a number | No | Content must be a string. |
| `chunks` omitted or `null` | Yes | Stream the content. |
| `chunks: []` or `["", "hello"]` | Yes | Zero fragments, or the listed fragments. |
| `chunks: "hello"` or `[1]` | No | Chunks must be a list of strings when supplied. |
| `usage` omitted or `{}` | Yes | Unspecified counters are zero. |
| `usage: null` | No | Supplied usage must be an object. |
| Counter `0` or `7` | Yes | Nonnegative JSON integer. |
| Counter `-1`, `true`, `"7"`, or `7.0` | No | Negative, boolean, string, and floating-point values are invalid. |

Exercise 1 uses no tool calls. The empty `tool_calls` and zero `tool_count`
fields in the protocol preserve the format for later exercises; no tool
implementation is required now.

Reject missing files, invalid JSON, empty lists, wrong root shapes, non-object
entries, non-string content/chunks, and invalid usage values at startup. Do not
start a trace session or write a task result for invalid startup. Exhaustion during
a later turn is a model error: report it, preserve completed evidence, and allow
chat to continue accepting commands.

## HTTP model input and output

Send `POST BASE_URL/chat/completions`, with the configured model and an ordered
`messages` array. Supply the API key using `Authorization: Bearer KEY`. The model
must receive policy before workspace metadata, completed conversation history, and
the current user message. Each message uses `role` and `content`; user/assistant
content is preserved. Each request contains at most one system message, and only
as the first message; other framework text goes in user messages. The course
endpoint and the simulator reject anything else. There are no tools in
Exercise 1.

For `run`, request a non-streaming response:

```json
{"model":"example-model","messages":[
  {"role":"system","content":"Your policy text."},
  {"role":"user","content":"The task text."}
],"stream":false}
```

Omitting `stream` is equivalent to `false`. Read the answer from
`choices[0].message.content`, and usage from the top-level `usage` object.
For example, a complete response body is:

```json
{"choices":[{"message":{"role":"assistant","content":"Hello."}}],
 "usage":{"prompt_tokens":7,"completion_tokens":3}}
```

For chat, use `stream:true` and request final usage with
`stream_options: {"include_usage": true}`. SSE (Server-Sent Events) carries
successive records in a single HTTP response. Each `data:` record ends with a
blank line; text arrives under `choices[].delta.content`. For example:

```text
data: {"choices":[{"delta":{"content":"Hel"}}]}

data: {"choices":[{"delta":{"content":"lo."}}]}

data: {"choices":[],"usage":{"prompt_tokens":7,"completion_tokens":3}}

data: [DONE]

```

Append fragments in order and display them as they arrive. The final usage
record is a snapshot for the whole response, not an increment per fragment:
add it once. `[DONE]` ends the stream; a stream that closes without it may be
treated as ended (the supplied SDK does this) or as a model error. Using the
supplied SDK to parse HTTP and SSE is acceptable; you do not need to implement
an SSE parser yourself. Missing usage adds zero to the totals: it means nothing
was reported, not that no tokens were used. Constructing/configuring a client
makes no request.

Turn HTTP failures, transport exceptions, and responses that cannot be read (for
example a body that is not JSON) into readable model errors. A failed
`run` exits 1 and writes an error result and a closed trace session. Chat reports
the error and remains able to accept another turn or command; `/exit` still exits
0. Never erase earlier completed turns or known usage after a later failure.

## Context and conversation evidence

The four required logical layers are:

1. `system_policy`: global behaviour and boundaries.
2. `course_policy`: this assignment's constraints.
3. `workspace`: metadata identifying the workspace, not its file contents.
4. `user_task`: the current user turn or task text.

Completed conversation history precedes the current user message in the actual
model request. Send the policy and workspace layers together as the one
leading system message (joining or rebuilding their text is fine). Report each
required layer once in the listed order, with a positive integer token estimate.
Token estimation may be approximate and must not be confused with model-reported
usage. Additional named layers are allowed. The tests inspect captured HTTP
requests as well as trace counts; claiming to retain history is insufficient.

These are four logical layers, not four model messages. On a first request, the
system message joins the first three layers, followed by one user message:
`message_count: 2`, `history_messages: 0`. After the first completed exchange,
the second request looks like this (policy wording is illustrative):

```json
[
  {"role":"system","content":"Global policy.\nCourse policy.\nWorkspace: /tmp/project"},
  {"role":"user","content":"Remember blue."},
  {"role":"assistant","content":"Saved blue."},
  {"role":"user","content":"Which colour?"}
]
```

Here `message_count` is 4 and `history_messages` is 2. Your application stores
and resends those completed user/assistant messages; the HTTP model does not
retain them automatically. Do not mutate the caller's history when assembling
the new list. A `run` starts fresh: its sole user input is the exact task-file
text, with policy and workspace metadata still included in the system message.

### Token usage

`prompt_tokens` counts tokens in the model's request input, including policy
and resent history. `completion_tokens` counts tokens generated in that response.
The model/provider reports these counters. Per-response usage belongs in
`llm_response`; `/status` shows session totals. For responses `(7, 3)` and
`(5, 2)`, the totals are `(12, 5)`, not `(5, 2)` or `(17, 7)`. Reset sets both
totals to zero. Missing counters contribute zero (they are unreported, not
measured as zero), and a later failure must not
erase earlier known usage. Layer `tokens` in `context_assembled` are approximate
input estimates for debugging; they are not measured usage and must not be added
to the session totals.

The totals therefore count reported usage, which can be less than what was
consumed. A provider reports a streamed response's usage in its last record,
after the text. A response interrupted before that record still had its prompt
processed and part of its reply generated, but it adds zero to the totals.

## Trace events

Every line is a JSON object with `schema_version:1`, `ts` (an ISO-8601 timestamp
with timezone), a nonempty `session_id`, `event`, and an object `data`. Timestamps
are chronological and the session id stays the same through reset. A new process
creates a new session id.

| Event | Required payload |
| --- | --- |
| `session_start` | `mode`: `chat` or `run` |
| `user_turn` | `text`: the ordinary user's text, or the exact task-file text |
| `context_assembled` | `layers`: objects with `name` and positive integer `tokens`; `message_count`: number of messages sent; `history_messages`: number of prior conversation messages included |
| `llm_request` | `message_count`: same count as the assembled context; `tool_count`: 0 |
| `llm_response` | `content`: received text; `usage`: nonnegative `prompt_tokens` and `completion_tokens`; `tool_calls`: []; optional `interrupted`: true for an incomplete response, whose `usage` is what was reported before it stopped (zero if nothing was) |
| `error` | `message`: readable description of a model error |
| `task_result` | `status` and `answer`, matching the result file; any repeated result fields must also agree |
| `session_end` | `status`: `success` or `error` |

For each successful ordinary turn, write `user_turn`, `context_assembled`,
`llm_request`, and `llm_response` in that order. A failed request has an `error`
event; if it produced partial evidence, record that evidence in an interrupted
`llm_response`. Ctrl-C during streaming records the received prefix, omits the
incomplete exchange from future history, and leaves chat usable. Usage not yet
reported by the provider is unknown; do not invent it.

Within each session, `session_start` is first and `session_end` is last.
Append new sessions to an existing JSONL trace rather than overwriting it.
A new process starts with empty history and zero usage; it does not restore
conversation state by reading that trace. In `run`, `task_result` follows
the turn and precedes `session_end`. Chat has no `task_result`. Session status is
`error` if a model error occurred; a handled user interruption alone does not
require an error status. Slash commands are not user turns and cause no model
requests. `/reset` clears history and usage without creating another session.

| Situation | History and usage | Trace/result and termination |
| --- | --- | --- |
| Completed response | Retain both user and assistant messages; add reported usage once. | Record `llm_response`; successful `run` writes a success result and exits 0. |
| Model failure before any response text | Keep earlier completed history and known usage; exclude the failed user message. | Record `error`; `run` writes an error result and exits 1. Chat continues, later records session status `error`, and exits 0 on normal close. |
| Model failure after partial text | Exclude both the unfinished question and partial answer from future history; preserve earlier usage and any usage already reported. | Record the prefix in `llm_response` with `interrupted: true`, then `error`; handle termination as above. |
| Ctrl-C during chat response | Exclude both messages of the incomplete exchange; preserve earlier state and known usage, and add this response's usage once if the provider reported it before the interruption (usually it has not). | Record the received prefix with `interrupted: true`; continue chat. This alone need not make session status `error`. |
| `/reset` | Clear history and usage, keeping the session id and script position. | No model request; continue in the same trace session. |
| `/exit` or EOF | No new turn. | Record `session_end`; chat exits 0 even after a handled model failure. |
| Invalid startup | No session exists. | Readable error, exit 2, no result or new trace output; existing files stay untouched. |

## Result file

`run` writes one UTF-8 JSON object to `--output`:

```json
{
  "schema_version": 1,
  "task": "tests/examples/question.md",
  "status": "success",
  "answer": "The model's completed answer.",
  "artifacts": [],
  "iterations": 1,
  "usage": {"prompt_tokens": 7, "completion_tokens": 3},
  "duration_seconds": 0.1,
  "trace_path": "agent_trace.jsonl"
}
```

All nine fields are required:
`schema_version`, `task`, `status`, `answer`, `artifacts`, `iterations`, `usage`,
`duration_seconds`, and `trace_path`. An Exercise 1 run makes one request, so
`iterations` is 1. `status` is `success` or `error`; `answer` is a string and
`artifacts` is an empty list. For a model failure, `status` is `error`, `answer`
describes the failure, and the exit code is 1. Usage is model-reported
consumption accumulated for the run, never an estimate from the context
builder. Duration is a finite, nonnegative number. The trace path identifies the
written trace; paths may be absolute or relative to the run's working directory.

### Code answers

On success, `answer` is the model's completed response exactly as received:
same characters, indentation, line breaks and code fences. When a task asks for
code, the checker takes the last fenced Python block in `answer` (or the whole
answer if there is none), completes the task's function stub if the block holds
only a body, and runs the task's tests on it. Your agent must not reformat,
trim or summarise the answer. The checker extracts and executes the code;
your Exercise 1 agent only returns the response.

Exact preservation applies to the decoded `answer` string, not the literal bytes
of the JSON file. For example, a line break may be encoded as `\n` and a quote
as `\"`; different valid JSON encodings are fine if decoding reproduces the
same response string. Never remove fences or indentation before serialising it.

## Worked example: one `run`

This is the `run` demonstration from `README.md`, recorded from a correct
agent. Text marked `…` is shortened; policy wording and layer token estimates
are the agent's own and will differ in yours.

```bash
AGENT_LLM_PROVIDER=fake AGENT_FAKE_SCRIPT=tests/examples/fake-responses.json \
  agent run --workspace "$PWD/.local-workspace" \
    --task tests/examples/question.md --output result.json
```

The task file holds `Remember that the colour is blue.` and a line break. The
model request contains one system message and the exact task text:

```json
[
  {"role":"system","content":"You are a coding agent. …\n\nWorkspace: /home/me/project/.local-workspace"},
  {"role":"user","content":"Remember that the colour is blue.\n"}
]
```

The fake model returns the first script entry. The agent prints
`Remembered blue.`, exits 0, and appends one session to `agent_trace.jsonl`
(event name, then `data`; each line also has `schema_version`, `ts`, and
`session_id`):

```text
session_start      {"mode":"run"}
user_turn          {"text":"Remember that the colour is blue.\n"}
context_assembled  {"layers":[{"name":"system_policy","tokens":19}, …,
                    {"name":"user_task","tokens":9}],"message_count":2,"history_messages":0}
llm_request        {"message_count":2,"tool_count":0}
llm_response       {"content":"Remembered blue.","tool_calls":[],
                    "usage":{"prompt_tokens":7,"completion_tokens":3}}
task_result        {"status":"success","answer":"Remembered blue.", …}
session_end        {"status":"success"}
```

`result.json` repeats the answer and the run's usage totals, which here are the
one response's usage:

```json
{"schema_version":1,"task":"tests/examples/question.md","status":"success",
 "answer":"Remembered blue.","artifacts":[],"iterations":1,
 "usage":{"prompt_tokens":7,"completion_tokens":3},
 "duration_seconds":0.001,"trace_path":"agent_trace.jsonl"}
```

## Runnable fixtures

A response script contains model responses only. A runnable fixture adds the
task, workspace, and expected observations around it; the
[fixture guide](tests/fixtures/README.md) gives its directory format. The local
fixture checker and Artemis run the same definitions. Fixtures supply
deterministic responses; they test your program's behaviour, not whether a real
model would answer the example question well.
