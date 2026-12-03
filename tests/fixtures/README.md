# Write runnable fixtures

This guide applies to every exercise. The assignment in Artemis lists the
fixture cases you must write for each exercise; this guide explains the format,
how to run fixtures, and what makes a good one.

## Two testing mechanisms

Your **pytest suite** runs unit and integration test functions under `tests/`.
The **fixture checker** (`tests/support/check_agent.py`) uses a separate runner
to launch the installed agent through its CLI in a disposable workspace and
check its result, trace, output, workspace files, and the HTTP requests it
sends. These are **system tests** of the installed application: they exercise
component wiring, configuration, transport, state, and tools through public
interfaces, and catch faults that a unit test with stand-ins can miss. Pytest
may also test the CLI, but fixtures do not depend on your private Python classes.

A **fixture** here is a saved system-test scenario, not a pytest fixture helper.
Its `task.md` supplies the task text to the agent; it is not the coursework
assignment shown in Artemis. Fixture directories under `tests/fixtures/` are
excluded from pytest collection. **Run both pytest and the fixture checker**:
either one alone leaves the other set of checks unexecuted.

## Where fixtures live

Save each of your fixtures as a directory directly under `tests/fixtures/`, named
`wXX-description-NN` with the two-digit exercise number `XX` and a two-digit
number `NN`, for example `w01-http-memory-01` or `w02-approved-write-01`. The
description uses lowercase letters, digits, and hyphens. Names must be unique,
and each directory needs its own `meta.json`. The supplied folders `public/`
and `live-humaneval/` are reserved and never count as your fixtures. Exercise 1
public checks are directly in `public/`; later exercises add `public/week-NN/`
(`NN` is the exercise number).

The exercise number in the directory name (`w01-`, `w02-`, ...) must match
`week` in `meta.json` (the field is called `week`, but its value is the exercise
number). Fixtures from earlier exercises stay in your repository.
`tests/fixtures/current-week.json` selects the current exercise, and the checker
runs only your fixtures whose names start with that exercise's prefix. A
current-exercise fixture that is malformed or names another exercise makes the
run fail. A directory without `meta.json` is ignored.

## Run fixtures

From your project root, with the virtual environment active,

```bash
python tests/support/check_agent.py --agent-cmd "$PWD/.venv/bin/agent"
```

runs the current exercise's public checks and your fixtures for that exercise,
without running pytest. Fixtures do not contribute to coverage. Run pytest and
the coverage checker as well: the project [README](../../README.md) explains all
three local checks.

Useful checker options:

- `--tasks DIRECTORY` runs one fixture or a collection; repeat it for several.
  `--tasks tests/fixtures` selects only your own fixtures. Only tasks of the
  selected exercise run.
- `--week N` selects another exercise, for example to rerun earlier fixtures;
  add it when `--tasks` names an earlier exercise's fixture.
- `--output DIRECTORY` keeps `report.json` and the collected evidence.

To inspect or copy a small supplied example, use a case under
`public/w01-boundary-chat-01/support/tasks/` (Exercise 1) or a `wNN-*` directory
in `public/week-NN/` (later exercises).

## Directory format

```text
w02-approved-write-01/
├── meta.json
├── task.md
├── fixture/
│   └── notes.txt
├── fake-script.json
└── expect.json
```

Only `fixture/` enters the agent's workspace; keep the directory even when it is
empty (add a `.gitkeep` so Git keeps it). Metadata, expectations, response
scripts, and `support/` remain inputs to the runner, which never edits the
original fixture.

`meta.json` must contain `week`, `capability`, `capabilities`, `difficulty`,
`visibility`, and `timeout_seconds`; copy them from a matching supplied example
or from the examples below. `capabilities` lists ids of the form `W2.4`. Set
`use_pool_harness: false` (the default is `true`): your fixtures must use the
declarative expectations below, not the public checks' Python harness.

Only committed files reach Artemis and the next exercise's carry-over. If
`fixture/` contains a `.gitignore`, for example to test ignore rules or to set
up a review target, Git applies it to the fixture's own files and `git add -A`
silently skips the files it matches. After `git add -A`, list the files it
skipped in your fixtures' workspaces (the command normally prints nothing) and
force-add with `git add --force PATH` only the input files your fixtures need,
never caches or generated output:

```bash
git ls-files --others --ignored --exclude-standard 'tests/fixtures/*/fixture/*' | grep -v __pycache__
```

| File or setting | Purpose |
| --- | --- |
| `task.md` | Task text for `run`; keep it present for interactive fixtures too. |
| `fixture/` | Starting workspace files. |
| `fake-script.json` | Ordered replies for the fake provider, including tool calls; deliberately malformed text can test startup rejection. |
| `model-responses.json` | Replies or simulated failures for the local HTTP simulator. |
| `expect.json` | Expected observable behaviour (see below). |
| `meta.json` `mode` | Workflow passed to `agent run --mode`: `chat` (default), `review`, `repair`, or `tdd`. It does not select the interactive CLI. |
| `meta.json` `permission_mode`, `max_iterations` | Permission mode for the run, `allow` (default) or `deny`, and the tool-loop iteration limit. |
| `meta.json` `expected_exit_code` | The agent's expected exit code (default 0). |
| `execution.entrypoint` | `run` (default) or interactive `chat`. |
| `execution.input` | Lines sent to standard input, including chat commands; EOF follows the last line. |
| `execution.arguments` | Additional CLI arguments, including invalid options for rejection tests. |
| `execution.environment` | `AGENT_`/`OPENAI_` overrides; `null` removes a setting. |
| `execution.provider` | `fake` (default) or `http`, which starts a local OpenAI-compatible simulator using `model-responses.json`. |
| `setup.py` | Optional `prepare(workspace, metadata)` hook, for example to initialise Git. |

No real model or API key is needed: the runner supplies endpoint settings and
dummy credentials for the simulator. It also sets `AGENT_MAX_RETRIES` to `0`
unless `execution.environment` overrides it, so each request your agent makes
reaches the simulator once and a simulated failure is not retried.

## Expectations

Use the fields in `expect.json` that apply to your case:

- `status`, `result`: expected result status or specified result fields.
- `answer_contains`, `stdout_contains`: substrings required in the final answer
  or in standard output.
- `events_contains`: trace events required in the listed order.
- `files`: exact final file contents by workspace-relative path.
- `absent_files`: paths that must not exist.
- `unchanged_files`: files that must match the original `fixture/` inputs.
- `tool_results`: tool call ids mapped to `ok` booleans and optional
  `content_contains` and `content_excludes` lists: text that must, or must not,
  appear in that call's tool result. Both match the result as your agent sent
  it and the same JSON re-serialised with standard spacing (`", "` and `": "`),
  so `"exit_code": 3` matches whatever spacing your agent uses.
- `user_turns`, `response_texts`, `response_usage`, `history_messages`:
  the conversation turn by turn. `history_messages` counts completed prior
  messages, so one prior exchange is 2.
- `status_usage`, `session_status`: totals shown by each `/status` command and
  the session's final status.
- `request_history`: for HTTP cases, the exact user/assistant messages received
  by the simulator for each request. The system message is checked separately.
- `request_contains`, `request_excludes`: for HTTP cases, text that must, or
  must not, appear in the first model request, by role: an object with a
  `system` and/or `user` list, for example
  `{"user": ["ROOT-ALPHA"], "system": ["ROOT-ALPHA"]}` in `request_excludes`.
- `no_session`: `true` for startup rejection (no result, no trace).

For `run` fixtures, conversation expectations also require a `result` object.
The runner always validates the result and trace themselves, including session
identity, timestamps, termination, and their agreement.

## Example: HTTP history, usage, and reset (Exercise 1)

`tests/fixtures/w01-http-memory-01/` with an empty `fixture/` directory.
`task.md` can contain `Exercise conversation history and reset.` For interactive
fixtures, the conversation comes from `execution.input` in `meta.json`:

```json
{
  "week": 1,
  "capability": "protocol",
  "capabilities": ["W1.1"],
  "difficulty": "intro",
  "visibility": "released",
  "timeout_seconds": 15,
  "mode": "chat",
  "permission_mode": "allow",
  "expected_exit_code": 0,
  "use_pool_harness": false,
  "execution": {
    "entrypoint": "chat",
    "provider": "http",
    "input": [
      "Remember green.", "/status",
      "Which colour?", "/status",
      "/reset", "/status",
      "Start again.", "/status", "/exit"
    ]
  }
}
```

`model-responses.json`:

```json
[
  {"content": "Saved green.", "chunks": ["Saved ", "green."],
   "usage": {"prompt_tokens": 8, "completion_tokens": 2}},
  {"content": "Green.",
   "usage": {"prompt_tokens": 6, "completion_tokens": 1}},
  {"content": "Fresh start.",
   "usage": {"prompt_tokens": 3, "completion_tokens": 2}}
]
```

`expect.json`, with the expected totals at each of the four `/status` commands:

```json
{
  "user_turns": ["Remember green.", "Which colour?", "Start again."],
  "response_texts": ["Saved green.", "Green.", "Fresh start."],
  "response_usage": [
    {"prompt_tokens": 8, "completion_tokens": 2},
    {"prompt_tokens": 6, "completion_tokens": 1},
    {"prompt_tokens": 3, "completion_tokens": 2}
  ],
  "history_messages": [0, 2, 0],
  "session_status": "success",
  "status_usage": [
    {"prompt_tokens": 8, "completion_tokens": 2},
    {"prompt_tokens": 14, "completion_tokens": 3},
    {"prompt_tokens": 0, "completion_tokens": 0},
    {"prompt_tokens": 3, "completion_tokens": 2}
  ],
  "request_history": [
    [{"role": "user", "content": "Remember green."}],
    [
      {"role": "user", "content": "Remember green."},
      {"role": "assistant", "content": "Saved green."},
      {"role": "user", "content": "Which colour?"}
    ],
    [{"role": "user", "content": "Start again."}]
  ]
}
```

This checks history at the model boundary, per-response and accumulated usage,
reset, and clean termination. A model that always returns `Green.` does not
prove retained history; the second captured request must contain `Saved green.`.
For failure recovery instead of reset, start from the supplied
`w01-protocol-http-error-recovery-01`: a handled model failure makes the session
status `error`, while a normally closed chat still exits 0.

## Example: an approved file write (Exercise 2 onwards)

`tests/fixtures/w02-approved-write-01/`, with `Write a short summary to summary.txt.`
in `task.md` and any input notes in `fixture/notes.txt`. `meta.json`:

```json
{
  "week": 2,
  "capability": "tool-boundary",
  "capabilities": ["W2.4"],
  "difficulty": "intro",
  "visibility": "released",
  "timeout_seconds": 30,
  "mode": "chat",
  "permission_mode": "allow",
  "expected_exit_code": 0,
  "max_iterations": 3,
  "use_pool_harness": false
}
```

`fake-script.json`:

```json
[
  {"tool_calls": [{"id": "write-1", "name": "write_file",
    "arguments": "{\"path\":\"summary.txt\",\"content\":\"Summary.\\n\"}"}]},
  {"content": "The summary was written."}
]
```

`expect.json`:

```json
{
  "status": "success",
  "files": {"summary.txt": "Summary.\n"},
  "tool_results": {"write-1": {"ok": true}},
  "events_contains": ["tool_call", "permission_decision", "tool_result"]
}
```

`mode: "chat"` here selects the ordinary non-interactive tool loop of
`agent run`. For a denied write, use `permission_mode: "deny"` and assert
`absent_files` or `unchanged_files` as well as a failed tool result: trace
events alone do not prove what happened in the workspace.

## Startup rejection

To test that malformed input is rejected at startup, copy a supplied rejection
case (in Exercise 1, for example, `w01-protocol-malformed-json-01`) and change
the bad input, for example to a fake response
`{"content":"bad counter","usage":{"prompt_tokens":true}}` (a boolean is not a
valid token counter). Set `expected_exit_code: 2` in `meta.json` and use
`{"no_session": true}` in `expect.json`. The runner checks for a readable error,
no result, and no trace.

So that an agent which rejects every input cannot pass, a rejection case
passes only if a case with the same provider and `expected_exit_code` 0 also
passes in the same run; otherwise it fails `startup_positive_control`. In a
complete run the public checks provide this control for the `fake` provider.
For an `http` rejection, or when you run only your own fixtures with `--tasks`,
include a passing case of your own with the same provider.

## Target-repository checks (Exercises 4–6)

In review, repair, and TDD tasks, the target repository in `fixture/` can have
its own checks: commands your agent runs on that target, using pytest, unittest,
or a shell script as the task specifies. They are separate from your agent's
pytest suite and from the fixture checker. A passing target check does not mean
your agent's own tests passed.

## Design fixtures that detect faults

Start with the behaviour to protect, choose inputs that exercise it, and derive
expected values from the assignment and `PROTOCOL.md` rather than copying your
program's current output. Use distinct messages and nonzero, unequal token
counts: zeros and repeated strings can hide lost history or wrong accumulation.
Assert observable effects: captured HTTP requests, exact state and usage,
changed or unchanged files, and results. File existence, process success, or
trace event names alone are weak evidence. For a denial or invalid input,
include a successful control. For recovery, assert the final files and the
failed and corrected observations. For review, check that the source is
unchanged.

Before submitting:

1. Run the complete checker with `--output .check-output` and inspect any
   failures.
2. For each fixture, be able to say which required behaviour it protects and
   which observation would differ if that behaviour were broken. One fixture
   may protect several behaviours.
3. Optionally introduce one small, relevant fault in a disposable copy of your
   agent and check that the fixture fails for the expected reason, then run the
   correct version again. A setup error or unrelated crash is not evidence. No
   mutation tool or report is required.

During grading your fixtures run against your own agent, against a correct
agent, on which they must pass, and against deliberately faulty versions of it,
to see whether they detect the faults. This assignment assesses this automatically;
there is no manual review. Artemis reports the minimum testing requirement and
the full public effectiveness target separately. The assignment describes their
thresholds and how additional fault detection earns points after the deadline.

## Diagnose a failed fixture

Keep the evidence when running your case:

```bash
python tests/support/check_agent.py --agent-cmd "$PWD/.venv/bin/agent" \
  --tasks tests/fixtures/w01-http-memory-01 --output .check-output
```

`.check-output/report.json` lists failed check names and messages. For this case,
`.check-output/artifacts/w01-http-memory-01/runner/` contains `stdout.txt`,
`stderr.txt`, the JSONL trace, `requests.json` with the actual request bodies
received by the simulator, and `result.json` when the agent writes one. Reports
from a public check can include failures from its nested checks; rerun the
named case directly to keep its individual evidence.

For **“actual HTTP conversation differs”**, compare the second request's
`body.messages` in `requests.json` with the second `request_history` entry. If
the previous assistant message `Saved green.` is missing, your application lost
history, even if the trace reports `history_messages: 2`. If the expected values
disagree with [PROTOCOL.md](../../PROTOCOL.md), correct the fixture; otherwise
fix the agent.

## Example: repository instructions in the first request (Exercise 3)

`tests/fixtures/w03-nested-instructions-01/` checks that the instructions of
the root and of the nested target directory reach the model, as user-role
messages, and that a sibling directory's instructions do not. The workspace in
`fixture/`:

```text
AGENTS.md                 Report marker ROOT-ALPHA.
service/AGENTS.md         Report marker SERVICE-BETA.
service/core/module.py    value = 1
service_old/AGENTS.md     Report marker SIBLING-DELTA.
```

`task.md`: `Inspect service/core/module.py and list the report markers that
apply.` The fixture needs no tool calls, only the HTTP provider
(`"execution": {"entrypoint": "run", "provider": "http"}` in `meta.json`) and
one reply in `model-responses.json`:

```json
[{"content": "Markers: ROOT-ALPHA, SERVICE-BETA"}]
```

`expect.json`:

```json
{
  "status": "success",
  "request_contains": {"user": ["ROOT-ALPHA", "SERVICE-BETA"]},
  "request_excludes": {
    "user": ["SIBLING-DELTA"],
    "system": ["ROOT-ALPHA", "SERVICE-BETA"]
  }
}
```

The answer is scripted, so asserting the markers in it would prove nothing;
the request shows what the agent actually sent.

## Example: a search with an ignored match (Exercise 3)

With `fixture/.gitignore` containing `private/`, `fixture/src/notes.txt`
containing `first`, `NEEDLE_ALPHA` and `last` on three lines, and
`fixture/private/notes.txt` containing `NEEDLE_ALPHA`, the fake script

```json
[
  {"tool_calls": [{"id": "search", "name": "search_text",
                   "arguments": "{\"query\": \"NEEDLE_ALPHA\"}"}]},
  {"content": "Searched."}
]
```

and `expect.json`

```json
{
  "status": "success",
  "tool_results": {
    "search": {
      "ok": true,
      "content_contains": ["\"path\": \"src/notes.txt\"", "\"line\": 2"],
      "content_excludes": ["private/"]
    }
  }
}
```

check the ignored file, the path and the 1-based line number together. Git
applies the fixture's `.gitignore` to the fixture's own files: force-add
`fixture/private/notes.txt` as described under "Directory format", or the
fixture will pass on an agent that ignores nothing.

## Exercise 6 fixture feedback

Artemis runs your fixtures against a correct agent and against faulty versions
of it. A fixture counts only if it passes on the correct agent. The four
required scenarios of the assignment are part of the testing minimum, and each
must catch one public faulty agent:

| Required scenario | It must catch an agent that |
| --- | --- |
| Early edit | allows implementation edits before red |
| Different green command | accepts a different passing command as green |
| Setup failure | treats a setup error as red |
| Gemma tool call | discards a tool call written as text |

The faults fall into three families (TDD workflow; provider; outcomes), with
public/hidden budgets 2/4, 2/4 and 1/2 points respectively. The public faults
are the early edit and the different green command (1 point each), the Gemma
tool call (2 points), and the setup failure and an agent that reports
`success` without a completed cycle (0.5 points each). The hidden faults are
four TDD-workflow faults (1 point each), one provider fault (4 points) and one
outcomes fault (2 points); their inputs remain private. Copies of a scenario
that catch the same faults earn nothing extra. A refusal alone proves little,
because an agent that fails every TDD task passes it, so add a fixture in
which a complete cycle succeeds. A fixture that times out on any of these
agents prevents Artemis from grading your fixtures at all, so keep fixtures
small and fast. The local checker cannot run the faulty agents; Artemis
reports the results on every push.

### Writing Exercise 6 fixtures

- Use `"mode": "tdd"` for TDD runs. The Gemma adapter belongs to your HTTP
  model client, so a Gemma fixture uses `"execution": {"provider": "http"}` and
  puts the Gemma text in `model-responses.json` (use `chunks` for a streamed
  reply in chat).
- TDD does not need a Git repository or a clean worktree.
- A TDD task that ends without its evidence has status `failure` and exit code
  1. A correct agent may answer a premature final answer with feedback and ask
  the model again, so end such a script with a second final answer: a run that
  exhausts its script ends in a model error, not `failure`.
- Assert statuses, exit codes, tool results (for example `mode_denied`) and
  final files, not trace order alone. The script makes the edits whether or
  not your controller works, so a correct final file proves little by itself.
- Not red: a bare nonzero exit, a timeout, a collection error, a missing
  module, or an error in test setup. Red: an assertion failure, or a test
  importing a name its module does not define yet.
- After green, any change to the files makes it stale: a file tool, a command,
  or an outside edit. Check that the agent then requires the recorded check
  again.
- Do not assert whether the agent allows restoring the last green after a
  corrected test; both are correct.
- In chat, a failed `/tdd` records `task_result` and returns to ordinary chat.
