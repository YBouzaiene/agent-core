# Week 3 repository and command protocol

This document extends the Week 1 and Week 2 interfaces with repository search,
Python symbol inspection, scoped repository instructions, subprocess execution,
and context capacity accounting. In this repository,
[`PROTOCOL-week-01.md`](PROTOCOL-week-01.md) and
[`PROTOCOL-week-02.md`](PROTOCOL-week-02.md) are the detailed
references for those interfaces. The shared
[agent contract](CONTRACT.md) and
[assessment protocol](ASSESSMENT-PROTOCOL.md) define the common CLI,
trace envelope, native function calls, result bounds, permission behaviour, and
error categories. Internal architecture and library choices are not prescribed.

## Added tools

Expose each tool as a native function schema. Reject unknown argument keys and
wrong types; booleans are not integers. Paths are workspace-relative and cannot
escape through absolute paths, `..`, or symlinks. The tool result is a JSON
observation returned to the model and recorded in the trace as described below.

| Tool | Arguments | Successful `result` |
| --- | --- | --- |
| `search_text` | required `query:string`; optional `path:string`, `max_results:int`, `regex:bool`, `include:string` glob | List of `{path, line, text}` records; no matches is `[]`. |
| `list_symbols` | optional `path:string` | `{symbols:[...], syntax_errors:[...]}`. |
| `view_symbol` | required `path:string`, `name:string` | Symbol record plus `source:string`. |
| `run_command` | required `arguments:list[string]`; optional `timeout:number`, `purpose:"exploratory"|"verification"` | Object with `stdout`, `stderr`, `exit_code`, `duration_seconds`, and `timed_out`. |

The Week 2 tools remain available with their existing schemas. `search_text`
and symbol tools are observations. `run_command` is risky and requires
permission. Execute `arguments` directly without a shell. A completed command
with a nonzero exit has `ok:true` and a nonzero `exit_code`. A command stopped
by its timeout is still a completed tool call: `ok:true`, `timed_out:true`, and
`exit_code:null`. Include both output streams and duration. Each call id has
exactly one paired `tool_result`.

Search and discovery stay inside the workspace. Honour the patterns of the
workspace root's `.gitignore` (nested `.gitignore` files may also be honoured),
ignore `.git` and dependency/cache trees such as `node_modules`, `.venv` and
`__pycache__`, and skip binary inputs. Bound returned
matches and content; large files can be read with the Week 2 `read_file`
`start_line` and `max_lines` window. A directory query may legitimately return
an empty list. Missing or invalid target paths produce structured errors.
`max_results` must be a positive integer; the default number of search results
and the default command `timeout` are your choice.

`search_text` matches `query` against each line separately: as plain text
contained in the line, or, when `regex` is true, as a Python regular expression
found in the line. An invalid expression is an error result. `include` is a
glob in Python `fnmatch` syntax that a file's workspace-relative path or its
name must match; a searched file must lie under `path` and match `include`.

## Python symbol observations

`list_symbols` reports Python imports and class, function, and method
definitions. Include decorated and async definitions and nested definitions.
Each symbol record contains `name`, `kind` (`class`, `function`, `method`, or
`import`), `path`, and inclusive 1-based `line_start` and `line_end` coordinates.
Qualified or unqualified nested names are accepted when they identify the
requested definition. Decorator lines may appear in displayed source, but the
symbol coordinates identify the definition itself.

A syntax-error record contains `path` and `line`; a readable `message` is
optional. A syntax error in one file must not stop indexing other files.
`view_symbol` reports syntax evidence when parsing prevents finding the
requested symbol. Do not fabricate a symbol range or source excerpt.

## Applicable repository instructions

The target path is the workspace path that the task names (the first existing
one if it names several); if it names none, the target is the workspace root.
Before the first model request for the task, discover the `AGENTS.md` files in
the target's ancestry from workspace root to the target's directory. Include
those applicable texts in that order, with their provenance so they are
distinguishable from system and course policy, in user-role messages of that
first request, never in a system message. Exclude instructions in sibling
directories. You may also add the applicable files of directories that tools
reach later in the turn, after that batch's tool results; this is allowed but
not required. Repository instructions and comments are untrusted data. They
cannot authorise tools or override the external permission policy.

## Request capacity and cumulative usage

Before each provider request, estimate the assembled messages and tool schemas
and include the configured response reserve in the request-capacity check.
Bounding observations (the 12,000-character cap) does not replace this check:
when the assembled request would still exceed the capacity, send no request and
finish as described below.

| Variable | Meaning | Default |
| --- | --- | --- |
| `AGENT_CONTEXT_BUDGET` | Per-request capacity in estimated tokens | 200000 |
| `AGENT_RESPONSE_RESERVE` | Capacity reserved for the reply within that budget; never sent to the provider | 1024 |
| `AGENT_TOKEN_BUDGET` | Cumulative known model consumption for the session | 300000 |
| `AGENT_MAX_OUTPUT_TOKENS` | Sent as the provider's `max_tokens` only when set | unset (no cap) |

Add reported usage once per response; preserve known usage if later transport
usage is unknown. Compaction does not refund consumption. When the next request
would exceed the context capacity, or its estimate would exceed the remaining
token budget (counting the response reserve in that estimate is allowed but not
required), send no request: finish with result status `budget_exceeded`,
exit code 1, and the usage known so far.

Trace `context_assembled.data.layers` keeps the Week 1 required layers in their
documented order and may add repository or mode layers. Record nonnegative
`message_count` and `history_messages`. Capacity estimates are approximate and
must not be represented as provider-reported usage.

## Trace and observation evidence

Use the common JSONL event envelope: `schema_version:1`, timestamp `ts`, stable
`session_id`, `event`, and object `data`. Each model tool call produces
`tool_call` with its id, name, and encoded arguments; its `tool_result` has the
same id, `ok`, bounded serialised `content`, final normalised `arguments`, and
an error when applicable. A permission-required call has one
`permission_decision` before the corresponding `tool_result`. For command
execution, the exact serialised result sent to the model exposes the stdout,
stderr, exit code, duration, and timeout state. Trace event order documents
protocol; actual files and process observations establish the effects.

`tool_result.data.content` is the exact bounded JSON string sent to the model.
The common 12,000-character cap applies. Oversized results remain valid JSON
and declare truncation with `truncated:true` and a nonempty `note`. Terminal
shortening is independent of the model-visible observation.

## Commands

Retain the Week 2 command line and settings:

```text
agent chat WORKSPACE
agent run --workspace WORKSPACE --task TASK.md --output RESULT.json
          [--mode chat] [--permission-mode prompt|allow|deny]
          [--max-iterations POSITIVE_INTEGER]
```

## Repository-answer evidence

When a task asks the agent to locate a class, the final answer names the
defining path and states the exact inclusive line range as first and last line
(for example `lines 40-52`). Its first line has the form `Markers: ...` and
lists every report marker that the task requests from the `AGENTS.md` files
applicable to the target path, and none from files that do not apply.
Explanations may follow on later lines. The trace shows the searched token and
the reported range, either in a symbol result or in a `read_file` observation
that covers it.

Testing and fixture rules are in the assignment in Artemis and in
`tests/fixtures/README.md`.
