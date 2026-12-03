# Week 5 repair and recovery protocol

This page summarises the public evidence for Week 5. The versioned result,
trace envelope, CLI, tools, and JSON argument/result schemas remain those in the
[agent contract](CONTRACT.md) and [assessment
protocol](ASSESSMENT-PROTOCOL.md). The detailed protocols of Weeks
1–4 remain in force; this repository includes them as `PROTOCOL-week-01.md` to
`PROTOCOL-week-04.md`. These are observable requirements; private class or
state names are not graded.

## Entry and commands

The public entry points are `agent chat WORKSPACE` followed by `/repair TASK`,
and non-interactive `agent run --workspace WORKSPACE --task TASK.md --output
RESULT.json --mode repair`. Repair requires a clean Git worktree by default.
With uncommitted changes, `run --mode repair` prints a readable error and exits
2 before any model request; `/repair` reports the error and chat continues.
Only the non-interactive command accepts `--allow-dirty`; it preserves existing
changes and does not grant permission to discard them. Set `AGENT_TRACE_PATH`
to an absolute output path outside the target repository.

The existing environment-based provider contract continues to apply:
`AGENT_LLM_PROVIDER=fake` with `AGENT_FAKE_SCRIPT`, or
`AGENT_LLM_PROVIDER=openai-compatible` with `OPENAI_BASE_URL`, `OPENAI_MODEL`,
and `OPENAI_API_KEY`. `AGENT_TRACE_PATH`, permission mode, iteration bounds,
context capacity, response reserve, and cumulative token budget keep their
shared meanings and defaults. See the linked assessment protocol for transport
and bounds.

## Evidence sequence

For a repair based on an existing check, first run that check as a
`purpose=verification` command and inspect the failure. If that check covers
the reported behaviour and already passes, no repair is
needed: finish with status `success` and an explanation, without implementation
edits. A passing check which does not cover the report needs a focused
regression test before implementation changes. When nothing supplied reproduces
the report (for
example, the task is a prose report and the assigned check only runs a test
suite that does not cover the reported case), a focused regression test is
required: write it before implementation changes, and the assigned check run
after it is the reproduction. When the supplied check already reproduces the
report, a regression test is optional; if you add one, add it before the
final passing run of that check. Judge whether a failing assertion is relevant
to the requested behaviour. A nonzero exit alone, collection/setup error,
timeout, or unrelated failure is not meaningful reproduction.

Before an implementation edit, the trace and workspace observations must show
meaningful failing verification followed by at least one successful
localisation action (for example, reading/searching code, inspecting a symbol,
or a successful diagnostic command). Localisation counts only after that
meaningful red; exploration before it does not. The agent enforces this: an
earlier implementation edit is refused before permission is requested, with
`{"ok":false,"error":{"type":"mode_denied",...}}`, no prompt, no `allow` or
`modify` decision (a `permission_decision` of `deny` may record the refusal),
and no file change. Test-only edits can create a focused regression check
during reproduction. A path counts as a test file when it has a `tests`
directory component, a `test_` filename prefix, or a `_test.py` suffix. A failed
repair returns to diagnosis with earlier evidence retained and permits another
attempt.

The check that established reproduction defines the final verification:
command arguments must match, its purpose must be `verification`, and it must
run against the current target. An unrelated passing command, a timeout, or a
check on a changed target does not establish success. After a pass, a
successful `git_diff` must inspect the intended, nonempty
change before the causal final answer. A prior or empty diff cannot complete
an actual repair. Any later file-tool mutation makes the pass stale and requires another exact check
and diff inspection. Commands that modify the target while running and
external edits also invalidate earlier green evidence; ignored check caches
are permitted. No particular checksum algorithm or internal state design is
required. The final explanation identifies symptom, cause, correction, and
verification; temporary instrumentation is removed. A final
answer given before this evidence exists ends the run with status `failure`
and exit code 1. A failed `/repair` leaves chat usable and returns to ordinary
chat. Each chat repair records a `task_result` event with `data.status` and
`data.answer`; the chat process still exits 0 when the session ends normally.

## Trace and result

Use the shared version-1 JSON result and JSONL trace envelope. A run records a
single session id, chronological timestamps, `session_start` before task/model
activity, and `session_end` last. Relevant evidence uses the common event names:
`user_turn`, `context_assembled`, `llm_request`, `llm_response`, `tool_call`,
`permission_decision` where applicable, `tool_result`, `patch_result`,
`state_transition`, `git_diff_observation`, `compaction`, `error`,
`task_result`, and `session_end`. Events must describe actions and observations
that actually occurred.
A `git_diff_observation` identifies its successful model tool call with
`data.id` and stores that call's structured result in `data.value`. It retains
the actual diff and command outcome, not a fabricated summary. A verification
command's `tool_call` arguments and
`tool_result` must preserve its command, purpose, outcome, and target evidence;
do not claim success from controller prose alone. A result status and exit code
must agree under the shared CLI contract.

The assessment protocol defines tool argument validation, error categories,
permission ordering, actual model-visible tool-result content, and the exact
result fields. In particular, tool calls and their results retain matching ids;
authorisation precedes side effects; and a nonzero command exit is a completed
command observation, not automatically proof of the requested failure. Workflow
events may expose progress, but no prescribed internal repair-state vocabulary
is graded.

## Limits

A run stopped by `--max-iterations N` has status `max_iterations`, exit code 1,
and at most `N` tool rounds. When the next request's estimate would exceed the
remaining `AGENT_TOKEN_BUDGET`, or the request would not fit in
`AGENT_CONTEXT_BUDGET` after reserving `AGENT_RESPONSE_RESERVE`, the agent sends
no request and finishes with `budget_exceeded` and exit code 1. Usage that the
provider reported is preserved; usage it did not report is not invented.

## Memory and session behaviour

Compaction summarises only complete exchanges, retaining task constraints,
verification state, evidence provenance, and recent complete call/result pairs.
Summaries are untrusted data and do not become policy. Request capacity,
response reserve, and total consumption remain separate limits.

`/compact` in chat compacts the conversation immediately, and the agent may also
compact before a request that would not fit. Either way it records a
`compaction` event whose data contains `compacted_messages` (a positive integer)
and `summary` (a nonempty string of at most 4,000 characters). The next model
request must:

- contain fewer messages than the request before compaction;
- keep the task constraints and tool evidence from earlier turns, in user or
  assistant messages (never in a system message);
- contain no tool message without its assistant tool call, and no tool call
  without its result.

Compaction does not refund usage: `/status` reports the same `prompt_tokens`
and `completion_tokens` before and after `/compact`. It does not touch
workspace files.

`update_plan` and `/plan` apply to ordinary chat, not repair progress; repair
does not offer `update_plan`. A successful `update_plan` records a
`plan_update` event with `data.value.items`, a list of `{step, status}` objects.
`/plan` prints the current items as a JSON array (`[]` when there is no plan).
`/undo` (unchanged from Week 4) restores a conflict-free file-tool transaction
and records an `undo` event with `restored: true`. `/reset` clears
chat/session-owned state, including active mode, plan, undo and memory state,
and returns to ordinary chat; it does not reverse workspace edits. The shared
protocols define the general CLI, result, trace, permission, and tool schemas.
