# Assessment protocol (version 1)

This document complements the [agent contract](CONTRACT.md). Both are
public requirements for your agent. Expose the CLI, result, and trace behaviour
described here; internal class names, inheritance, registries, decorators, and
dependencies are not graded. Project layout, testing, coverage, and fixtures
are in the assignment requirements in Artemis. The project `README.md` explains the
local checks and how to move your work to the next week's repository.

A GUI, web interface, alternate tool catalog, or alternate model API may coexist
with this CLI. The grading entry point remains the documented `chat`/`run` CLI.
Map native tool names and results to this protocol at that boundary. Trace evidence
must describe actual actions and observations. The protocol does not require a
package named `agent_framework`, Typer, Rich, Pydantic, the OpenAI SDK, or synchronous
internals. Fixture repositories being Python does not require using their library
choices inside the agent.

## Launch and configuration

The checker can launch any installed executable or script command, for example:

```bash
python tests/support/check_agent.py --agent-cmd "$PWD/.venv/bin/agent"
python tests/support/check_agent.py --agent-cmd "python /absolute/path/to/my_cli.py" \
  --output .check-output
```

The runner changes the working directory to a disposable fixture. All script,
configuration, and import paths in a command must therefore be absolute or installed.
`check_coverage.py` measures the current directory; pass
`--project /path/to/project` to run it from elsewhere.
Grading uses version-1 results and traces with a strict contract profile.
`--output` retains `report.json` and the collected artifacts.

Environment inputs:

| Variable | Meaning | Default | Week |
| --- | --- | --- | --- |
| `AGENT_LLM_PROVIDER` | `fake` or `openai-compatible` | `fake` | 1 |
| `AGENT_FAKE_SCRIPT` | UTF-8 JSON scripted responses; required for `fake` | none | 1 |
| `AGENT_TRACE_PATH` | Destination for the versioned JSONL trace | `agent_trace.jsonl` | 1 |
| `OPENAI_BASE_URL`, `OPENAI_MODEL`, `OPENAI_API_KEY` | HTTP endpoint, model, credentials; model and key required for `openai-compatible` | none | 1 |
| `AGENT_MAX_RETRIES` | HTTP retry count, 0–10 | 2 | 1 |
| `AGENT_PERMISSION_MODE` | `prompt`, `allow`, `deny` for `chat` and `run`; `--permission-mode` takes precedence | `prompt` | 2 |
| `AGENT_MAX_ITERATIONS` | Maximum model/tool cycles; `--max-iterations` takes precedence | 20 | 2 |
| `AGENT_CONTEXT_BUDGET` | Per-request capacity in estimated tokens | 200000 | 3 |
| `AGENT_RESPONSE_RESERVE` | Reserved request capacity, not a provider output limit | 1024 | 3 |
| `AGENT_TOKEN_BUDGET` | Cumulative model usage | 300000 | 3 |
| `AGENT_MAX_OUTPUT_TOKENS` | Optional provider output limit (`max_tokens`) | unset: no cap | 3 |

In `prompt` mode, `run` denies risky calls because it never reads decisions
from stdin.

Weeks 1 and 2 reject workflow modes other than `chat`. Week 4 adds `review`, Week 5
`repair`, Week 6 `tdd`. `/chat`, `/review`, `/undo`, `/repair TASK`, `/compact`,
`/plan`, and `/tdd TASK` are introduced with the respective capabilities.
Repair requires a clean Git worktree; `run --allow-dirty` overrides that check.
TDD has no clean-worktree requirement. See the weekly briefs for scope.

## Scripted and HTTP model transports

The fake script is a list, or an object with a `responses` list. Each entry is one
response to one model request; omitted content is empty. Entries may contain
`content`, `chunks` (streamed text fragments), `usage` (`prompt_tokens`,
`completion_tokens`), and `tool_calls` (id/name/JSON-string arguments).
Exhaustion and malformed input fail readably.
Script responses are consumed in order; no fixture-specific logic belongs in agents.

The HTTP adapter uses `POST BASE_URL/chat/completions`, a `model`, `messages`, and
when applicable native function `tools`. Streaming uses OpenAI-shaped SSE chunks,
including incremental function arguments and usage. Non-streaming uses a `choices`
message. No SDK is prescribed. Native calls must preserve their ids, pair with one
tool response each, and precede the next request. Unknown/malformed calls still
receive a paired error response. Required schemas are self-contained object schemas;
unresolved `$ref` entries must be expanded. Descriptions and schema property order
are free. Extra schema/result metadata is permitted.

Offline fixtures fix the model's response sequence. Checks on exact script ids,
order, and request counts apply only to that fixed sequence; they do not
prescribe your internal architecture or a real model's strategy. If your
architecture makes extra model calls (for example, a separate planner), give
them their own scripted collaborator or adapter; they must not consume the
task's scripted responses.

Conversation checks preserve user/assistant/tool history; policy messages may be
rebuilt without requiring exact dictionary equality for the policy prefix. Context
layer names/order are logical telemetry fields, not mandatory Python objects.

## Tool input and output boundary

The tool names below are the graded names. JSON argument objects reject unknown
keys and wrong types; booleans do not count as integers. Paths are workspace-relative
and cannot escape through `..`, absolute paths, or symlinks. Validation precedes
permission. Your agent may supply defaults; optional fields need not appear
in the original model call. Tool implementations and schema-generation libraries are free.

| Tool | Arguments | Successful `result` |
| --- | --- | --- |
| `read_file` | required `path:string`; optional `start_line:int` (1-based), `max_lines:int` (positive) | object with `path`, `content`; line metadata may be added; numbered or plain content accepted |
| `list_files` | optional `path:string` (default `.`) | list of relative file paths |
| `write_file` | `path:string`, `content:string` | object with `path`, byte count optional |
| `search_text` | `query:string`; optional `path:string`, `max_results:int`, `regex:bool`, `include:string` glob | list of `{path, line, text}`; no match is `[]` |
| `list_symbols` | optional `path:string` | `{symbols:[...], syntax_errors:[...]}` |
| `view_symbol` | `path:string`, `name:string` | symbol record plus `source:string` |
| `run_command` | `arguments:list[string]`; optional `timeout:number`, `purpose:exploratory\|verification` | `stdout`, `stderr`, `exit_code`, `duration_seconds`, `timed_out` |
| `apply_patch` | `path:string`, `old:string`, `new:string` | successful exact change; object with `path`, optional `diff`, `replacements` |
| `move_path` | `path:string` **or** `source:string`, plus `destination:string` | successful recoverable rename; advertise the accepted source field |
| `remove_path` | `path:string` | successful recoverable single-file removal |
| `git_status` | no arguments | `dirty:bool`, optional entries/exit code |
| `git_diff` | no arguments | `diff:string`, `exit_code:int` |
| `update_plan` | `items:list[{step:string,status:pending\|in_progress\|completed}]` | `{items:[...]}` |

Symbol records contain `name`, `kind` (`class`, `function`, `method`, `import`),
`path`, `line_start`, `line_end` (inclusive, 1-based). Qualified and unqualified nested
names are accepted where the public check permits them. Decorators may be included
in a displayed excerpt, but symbol coordinates identify the definition. Syntax-error
observations contain `path`, `line`, and may include `message`. Indexing strategy and
parsing library are unrestricted. Ignore `.git`, dependency/cache trees, binary inputs,
and patterns in `.gitignore`; directory instructions apply only along the target ancestry.

File writes, patches, moves, removals, and command execution require permission.
Read/list/search/symbol/Git observations do not. Review mode excludes model editing
tools; repair/TDD exclude `update_plan`. Controller enforcement is observable tool
behavior, independent of class/state names. Patches preserve untouched bytes/modes
and reject nonunique anchors and invalid Python. Undo is conflict-aware.

### Result envelope and bounds

`tool_result.data.content` is the exact serialized observation sent to the model:

```json
{"ok": true, "result": {"exit_code": 0, "timed_out": false}}
```

Failures use `{"ok":false,"error":{"type":"invalid_arguments","message":"..."}}`.
Public error categories are `unknown_tool`, `invalid_arguments`, `permission_denied`,
`mode_denied`, and `tool_error`; messages are unrestricted. `mode_denied` means the
active workflow forbids the call at this point (Weeks 5–6: an implementation edit
before the required evidence). The agent checks it after argument validation and
before permission, so a `mode_denied` call has no `allow` or `modify` decision (a
`permission_decision` of `deny` may record the refusal). The trace repeats `ok`,
the error when applicable, the call id, and final arguments. A command returning
nonzero is a successfully executed tool with a nonzero `exit_code`; a command
stopped by its timeout has `ok:true`, `timed_out:true`, and `exit_code:null`.
Workflow readers use these observations,
not implementation-specific state labels.

Serialized model-visible tool results are capped at **12,000 characters**.
Oversized observations remain valid JSON, with `truncated:true` and a nonempty `note`;
their `result` may be a bounded string excerpt. Smaller observations must retain
their requested evidence. Terminal shortening is independent; no particular panel,
wording, color, or terminal limit is required. Capacity estimates may differ by tokenizer.

## Review artifacts

`REVIEW.md` is the human-readable artifact; headings, bullets, tables, line wrapping,
and prose are free. Preserve a Git summary, configured check outcomes, locations,
priorities, rationale, and measured coverage when available. Raw `diff --git` text
is optional. A pytest or other verification command named in a repair/review task
checks the **target repository**. Separately, the agent project's own tests must use
pytest, as the assignment requires.

For arbitrary citation/rendering formats, optionally declare `REVIEW.json` alongside
the Markdown report:

```json
{"schema_version":1,"findings":[
  {"severity":"high","locations":[{"path":"src/pricing.py","line":5}],
   "rationale":"The calculation doubles customer totals."}
]}
```

Severity is `critical`, `high`, `medium`, `low`, or `info`, ordered by priority.
Locations must exist. Without the sidecar, findings are read from `REVIEW.md`
as severity-led findings with `path.py:line` or `path.py#Lline`, including wrapped prose.
It requires no named heading, fixed word count, or arbitrary number of findings.
The sidecar normalizes presentation; substantive finding quality remains subject
to rubric review. Framework review-check trace observations use `origin:framework`,
`kind:review_check`, `tool:pytest|ruff|coverage`, `status:passed|failed|skipped`.

## Test and fixture evidence

Your own test suite follows the assignment requirements in Artemis.

For repair and TDD tasks, tests authored inside the target fixture are distinguished
from implementation edits by a `tests` path component, a `test_` filename prefix,
or a `_test.py` suffix. Use pytest for your agent's tests. The target task's recorded
verification command is still run as its own acceptance check; it does not replace
the submitted project test suite. Fixture format and authoring requirements are in
the [fixture guide](tests/fixtures/README.md).
