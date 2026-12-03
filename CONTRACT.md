# Agent public contract (version 1)

This is the public contract your agent must meet. It describes observable CLI,
result, and trace data only; private Python modules and model prompt wording
are not part of the contract.

You may change the supplied project’s internal architecture and use other
libraries. The [assessment protocol](ASSESSMENT-PROTOCOL.md) specifies configuration,
tool names and JSON shapes, model transports, and review/test evidence. The
assignment requirements in Artemis cover testing, fixtures and submission.

Emit `schema_version: 1` in every result and trace event, as shown below.

## CLI v1

```text
agent chat WORKSPACE
agent run --workspace WORKSPACE --task TASK.md --output RESULT.json
  [--mode chat|review|repair|tdd]
  [--permission-mode prompt|allow|deny]
  [--max-iterations N]
```

`run` is a black-box interface. Exit code `0` means a successful task result;
exit code `1` means any other result status (see Result v1); exit code `2` means
invalid usage or configuration, detected before a session starts. The
assessment runner terminates the process if the task timeout expires.

`--permission-mode` overrides `AGENT_PERMISSION_MODE`; the default for both
`chat` and `run` is `prompt`. `run` never reads permission decisions from stdin,
so in `prompt` mode it denies every risky call. Graded runs pass
`--permission-mode` explicitly.

## Interactive chat v1

`agent chat WORKSPACE` starts a line-oriented REPL that reads one user turn per
line from stdin. The session ends cleanly on `/exit` or EOF, writing
`session_end`.

Required slash commands: `/help`, `/status`, `/reset`, `/trace`, `/exit`.

`/status` writes a single JSON object to stdout containing at least the keys
`workspace`, `model`, `prompt_tokens`, and `completion_tokens`. These are the
machine-readable status fields; additional keys are allowed. `/trace` writes
the trace file path to stdout. An ordinary (non-slash) line produces exactly
one `user_turn` trace event.

`/reset` begins clean conversation/usage state within the same session and trace.
As later features are introduced, it also clears their session-owned state
(Week 4 undo stack, Week 5 plan/summaries/controllers) and returns to ordinary
chat. It does not restore or discard edits on disk; use `/undo` before reset
for conflict-free recovery. Compaction is different: it shortens history but
does not reset consumed usage.

The input prompt string, colours, splash screens, panel borders, spinner
output, and the wording of error or status messages are explicitly not part
of the contract. An assessment harness must not depend on them; it must
instead synchronise on model-produced content or on the JSON keys above.

### Risky-tool permission prompt

When `prompt` permission mode (the default) is active in `chat` and the model
proposes a call to a risky tool, the agent obtains a decision from the user
before any side effect occurs.

Before reading the decision, the agent writes the proposed tool's name and its
arguments as JSON to stdout. A harness may rely on the argument values
appearing there; it must not rely on any surrounding wording, ordering,
indentation, or styling, and it must not require the name and arguments to
appear as one combined JSON object.

The agent then reads one line from stdin. It must accept at least the
decisions `a`/`allow`, `d`/`deny`, and `m`/`modify` (leading/trailing
whitespace ignored, case-insensitive); an implementation may offer further
named decisions beyond these three. Unrecognised input re-prompts rather than
executing the tool, and the default taken on empty input is deny.

On `m`/`modify` the agent reads one further line containing replacement
arguments as a JSON object, revalidates them exactly as it validates
model-proposed arguments, and executes the replacement arguments rather than
the original ones. Invalid replacement JSON, or replacement arguments that
fail validation, must result in no execution.

Whatever the outcome, the decision is taken before any side effect, and exactly
one `permission_decision` trace event records it as `allow`, `deny`, or
`modify`. That event precedes the call's `tool_result` in the trace.

`--permission-mode allow` and `--permission-mode deny` are non-interactive:
neither reads stdin, and `deny` must not execute the tool.

## Result v1

The output path named by `--output` contains one JSON object:

```json
{
  "schema_version": 1,
  "task": "fixture/task.md",
  "status": "success",
  "answer": "final answer text",
  "artifacts": ["REPORT.md"],
  "iterations": 3,
  "usage": {"prompt_tokens": 10, "completion_tokens": 4},
  "duration_seconds": 0.4,
  "trace_path": "agent_trace.jsonl"
}
```

`status` is one of:

| Status | Meaning | Exit code | Introduced |
| --- | --- | --- | --- |
| `success` | The task finished with the required evidence. | 0 | Week 1 |
| `error` | A model or transport failure ended the run. | 1 | Week 1 |
| `max_iterations` | The model/tool cycle limit was reached. | 1 | Week 2 |
| `budget_exceeded` | The next request would exceed the request capacity or the cumulative token budget; it was not sent. | 1 | Week 3 |
| `failure` | A workflow (repair, TDD) ended without the evidence it requires. | 1 | Week 5 |

`answer` is model-produced text and is not an assessment oracle. Artifact paths are workspace-relative and must point to files
inside the submitted workspace. `usage` may be zero when an endpoint gives no
usage data.

## Trace v1

The trace is UTF-8 JSON Lines. A non-interactive run records one session identity
and chronological timestamps. `session_start` precedes user/context/model activity,
and `session_end` is last. Framework mode-entry preparation may precede
`session_start` using the same identity. `task_result.data` contains the final
`status` and `answer`; any additional result fields it repeats must agree with
`result.json`. Every line has this envelope:

```json
{
  "schema_version": 1,
  "ts": "2026-09-19T10:00:00.000Z",
  "session_id": "opaque-id",
  "event": "tool_result",
  "data": {}
}
```

The stable event names are `session_start`, `session_end`, `user_turn`,
`context_assembled`, `llm_request`, `llm_response`, `tool_call`,
`permission_decision`, `tool_result`, `patch_result`, `undo`, `state_transition`,
`compaction`, `plan_update`, `task_result`, and `error`. Mode/workflow implementations
may additionally emit events such as `mode_changed`, `workflow_feedback`,
`workflow_notice` or `git_diff_observation`. Additional event names use the same
envelope and cannot replace the required lifecycle/model/tool evidence.

`session_start.data.mode` is the interface, `chat` or `run`. A `run` session also
records the requested workflow as `workflow` (`chat`, `review`, `repair` or `tdd`).
Further fields, such as `workspace` or `provider`, are optional.

`context_assembled.data.layers` records named layers with positive integer token
estimates. The required Week 1 layers appear once each in the precedence order
`system_policy`, `course_policy`, `workspace`, `user_task`. Later capabilities may
add layers, such as repository or mode instructions, without removing or
reordering those required layers. `message_count` is the number of assembled
messages; `history_messages` counts the prior conversation messages included at
assembly, including a retained summary when applicable. Both are non-negative
integers, not token counts.

Model request format: each request contains at most one system message, and
only as the first message; other framework text goes in user messages. The
course endpoint and the simulator reject anything else (HTTP 400, "System
message must be at the beginning."). Several policy layers may therefore share
the one leading system message; repository instructions, workflow feedback and
retained summaries are user-role data.

For a model tool call, `tool_call.data` contains an id, name, and JSON-encoded
arguments. The following `tool_result.data` carries the same id and an `ok`
boolean. A model response that proposes calls is represented in the conversation
as one assistant message with `tool_calls`, followed by one `role: "tool"`
message per call in the same order before the next model request. Framework
observations use `origin: "framework"` and must not be mistaken for model calls.

When a `tool_call` requires authorization, its `permission_decision` event
carries the same `id` and precedes that call's `tool_result`. The decision
itself is taken before the side effect; the trace records it afterwards, so
the checkable ordering is against `tool_result`, not against execution. A call
rejected by argument validation or by an unknown-tool lookup produces no
`permission_decision` at all: validation precedes authorization precedes
execution, and that absence is the observable evidence that a malformed call
cannot reach a side effect.

Model `tool_result` events also retain `content`: the bounded JSON string sent
to the model, and `arguments`: the final normalized arguments used for invocation.
They expose observations such as command exit codes directly, so nobody has to
infer success from private state names. Failed calls still have
exactly one result; `ok=true` for command execution does not mean exit code zero.
When a result is too large, the envelope must make the loss in `content` explicit
rather than silently dropping data. Terminal display may be shortened further,
and that shortening must not change what the model receives.

`plan_update.data.value.items` is the public plan shape. `patch_result.data.value`
is the structured mutation result. These values are deliberately checked
semantically; assessment scripts must not require one exact sentence, source
format, or number of exploratory commands.

The `update_plan` tool and `/plan` display are available in ordinary chat. Repair
and TDD deliberately hide `update_plan` because their controllers already expose
enforced workflow progress. A Week 5 plan is chat evidence, separate from
repair progress; a plan does not prove that its steps were completed.

In TDD, an existing focused failing check may establish initial red. A nonzero exit
code establishes only that the command failed; whether the failure demonstrates the
requested behavior requires model judgment and independent behavioral evidence. After
green, a reasoned no-refactor decision can finish directly from the green/refactor
checkpoint. If the agent changes implementation code during refactoring, it must rerun
the exact recorded check before continuing. Each task states its required number of
TDD cycles; there is no universal minimum cycle count.

## How scripted checks are read

A task driven by a fake-model script may check the order and ids of its own
scripted calls, because those responses are fixed. Other checks look at the
final outcome: executable checks, workspace changes, safety, and protocol
validity. Passing a scripted task shows that your agent handles that response
sequence; it does not show that a real model would solve the task.

## Resource limits

`AGENT_MAX_ITERATIONS` (default 20) bounds model/tool cycles.
`AGENT_TOKEN_BUDGET` (default 300000) is cumulative model consumption;
`AGENT_CONTEXT_BUDGET` (default 200000) is capacity for a single request.
`AGENT_RESPONSE_RESERVE` (default 1024) is preflight context accounting only: it is reserved
capacity within `AGENT_CONTEXT_BUDGET`, not a provider `max_tokens` setting, and is
never sent to the provider. The
optional `AGENT_MAX_OUTPUT_TOKENS` is what is passed to the provider as
`max_tokens`; when unset there is no output cap. Include tool schemas as well
as messages when estimating capacity. Compaction does not refund consumed
tokens. A transport failure may leave usage unknown; retain the known total
without inventing usage.

Permission authorizes an action; it is not operating-system isolation. File tools
enforce workspace-relative path rules, but arbitrary approved subprocesses can
write files, invoke Git, and use the network. Disposable assessment workspaces do
not by themselves isolate malicious student code from the host.
