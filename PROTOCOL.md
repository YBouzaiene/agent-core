# Week 6 TDD and integration protocol

This page summarises Week 6's observable evidence. The versioned result, trace
envelope, CLI, model transport, and tool JSON schemas remain those in the
[agent contract](CONTRACT.md) and [assessment
protocol](ASSESSMENT-PROTOCOL.md). The detailed protocols of Weeks
1–5 remain in force; this repository includes them as `PROTOCOL-week-01.md` to
`PROTOCOL-week-05.md`. The public contract grades behaviour and evidence, not
private controller classes, state names, or prompt wording.

## Entry and commands

Use `agent chat WORKSPACE` followed by `/tdd TASK`, or
`agent run --workspace WORKSPACE --task TASK.md --output RESULT.json --mode tdd`.
TDD is distinct from repair. Each task states its acceptance criteria
and required cycle count; there is no course-wide cycle quota. Unlike repair,
TDD does not require a clean Git worktree. Set `AGENT_TRACE_PATH` to a
disposable absolute path outside the target repository.

Continue to use the shared model configuration: fake scripts through
`AGENT_LLM_PROVIDER=fake` and `AGENT_FAKE_SCRIPT`, or an OpenAI-compatible
endpoint configured with `OPENAI_BASE_URL`, `OPENAI_MODEL`, and
`OPENAI_API_KEY`. Iteration, context, response reserve, token budget, and trace
settings retain their shared meanings and defaults. Full environment and HTTP
details are in the assessment protocol.

## Test-first evidence

### Red

A test file has a `tests` directory component, a `test_` filename prefix, or a
`_test.py` suffix, as in Week 5. Test-file edits are always allowed before red.
Red is a `run_command` with `purpose=verification` that fails with an
assertion failure (or an equivalent failing-test report), or because a test
imports a name that its module does not define yet. Not red: a nonzero exit
alone, a timeout, other collection errors, a missing module, an error or assertion
in test setup, or an unrelated failure. Start TDD tests from an existing
module. An existing focused test that already fails for the requested
behaviour may supply the first red without a test edit.

### The edit gate

The agent, not the model, enforces the order. An implementation edit (an
`apply_patch`, `write_file`, `move_path`, or `remove_path` on a non-test file)
is refused before permission is requested when it comes:

- before the current cycle has red, including after a newly written test whose
  check already passes;
- after a test corrected after an implementation step, until the corrected
  test has failed, unless the edit restores exactly the implementation of the
  last green (an agent may also refuse this restore; the checks accept both);
- after a refactor edit following green, until the recorded check has passed
  again.

A refused edit returns `{"ok":false,"error":{"type":"mode_denied",...}}`, asks
for no permission, records no `allow` or `modify` decision (a
`permission_decision` of `deny` may record the refusal), and changes no file.

### Green

The red run is the recorded check; until green, a failing run of another
verification command replaces it. Green is a successful run of the recorded
check with identical arguments, on the current code, after an implementation
change since red. Rewriting identical bytes does not count as a change. A
different passing command, a pass without a change since
red, or a timeout is not green. Failed attempts stay in the trace. Any change
to the files after green, by a file tool, a command, or someone outside the
agent, needs the recorded check to pass again before the agent finishes. A
verification run that changes the files while running is neither red nor
green. Caches that the target repository ignores do not count.

### Refactor and cycles

After green, inspect the implementation and either decline to refactor or
refactor. State a no-refactor decision and its reason in the final answer (the
result's `answer` and `task_result`); it needs no extra run. A refactor needs
a fresh successful run of the recorded check; one that turns the check red
cannot finish with `success` until it is corrected and green again.

A test edit after green begins the next cycle. Each cycle needs its own new
failing test; tests for several behaviours written before the first red count
as one cycle. The task states the number of cycles in words or digits (for
example "two cycles"); with no number, one cycle is required.

### Finishing

The final answer explains the tests written, how they cover the acceptance
criteria, the green checks and refactor decisions, and why no requested case
remains. A final answer before the first complete red–green cycle, or while a
refactor is unverified, ends with status `failure` and exit code 1. A final
answer with fewer cycles than the task requires gets feedback naming the
remaining cycles; if the model finishes again, the status is `failure` and the
exit code 1. In chat, `/tdd` records a `task_result` and returns to ordinary
chat.

## Supplied provider compatibility

The supplied `assets/provider_compatibility/tool_text.py` handles one
Gemma-compatible endpoint form in which tool-call tokens appear in otherwise
OpenAI-shaped response text. The `assets/` directory is not installed with
your package; copy the helper into your package and integrate it at the
existing provider boundary.
The adapter applies in every mode and in chat, to complete and to streamed
replies. A complete valid call, including one whose markers arrive split
across stream chunks, receives an id unique in the session and flows through
ordinary tool validation, permission, dispatch, and trace; its result is sent
in the next request. Native `tool_calls` take precedence when a reply has
both. Malformed or incomplete blocks remain visible in the answer and cause no
side effect. This is integration of the supplied adapter, not a new
parser requirement. The released transport task runs the public CLI against a
local HTTP simulator supplied with the task and checks the follow-up
tool-result message.

## Limits

A run stopped by `--max-iterations N` has status `max_iterations` and exit
code 1. When the next request's estimate would exceed the remaining
`AGENT_TOKEN_BUDGET`, or the request would not fit in `AGENT_CONTEXT_BUDGET`
after reserving `AGENT_RESPONSE_RESERVE`, the agent sends no request and
finishes with `budget_exceeded` and exit code 1. Earlier cycle and tool
evidence is preserved when a later test, refactor, or model request fails.

## Trace and result

Use the shared version-1 JSON result and JSONL trace envelope. Keep one session
identity and chronological timestamps, with `session_start` before model/task
activity and `session_end` last. Common events include `user_turn`,
`context_assembled`, `llm_request`, `llm_response`, `tool_call`,
`permission_decision` where applicable, `tool_result`, `patch_result`,
`state_transition`, `error`, `task_result`, and `session_end`. Week 6 workflow
events must provide truthful evidence of test selection, red/green checks,
refactor or no-refactor, next-test/finish decisions, and task outcome. Record
the actual command arguments and `purpose=verification`; do not treat a
nonzero process status or a scripted final answer as proof that behaviour is
meaningfully tested. A later mutation invalidates the prior green. A final
result status and exit code must agree with the shared CLI contract.

The shared contract specifies tool-call/result id pairing, authorisation order,
bounded observations, output fields, and result statuses. Assessment inspects
actual workspace changes and command results as well as the trace, so trace
claims cannot replace observed behaviour. A scripted fake-model task shows
that your agent handles that fixed response sequence; the quality of tests and
implementation is judged separately.
