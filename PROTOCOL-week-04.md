# Week 4 observable protocol

This document specifies the Week 4 additions to the inherited
[agent contract](CONTRACT.md) and
[assessment protocol](ASSESSMENT-PROTOCOL.md). The detailed
protocols of Weeks 1–3 remain in force; this repository includes them as
`PROTOCOL-week-01.md` to `PROTOCOL-week-03.md`. The assessment starts the agent
through its command-line interface and observes process output, workspace
files, model requests, and trace events. It does not import a particular
student package or require a prescribed internal design.

## Launch and compatibility

Keep the inherited `agent chat WORKSPACE` and `agent run` commands working. A
non-interactive review uses the Week 1/2 `run` interface with the review mode:

```text
agent run --workspace WORKSPACE --task TASK.md --output RESULT.json --mode review
```

The inherited options `--permission-mode prompt|allow|deny` and
`--max-iterations POSITIVE_INTEGER` retain their behaviour. A review-mode task
must read the supplied task, inspect its workspace, and finish with the normal
versioned result object and trace. The result declares the workspace-relative
`REVIEW.md` artifact. If using `REVIEW.json`, declare that artifact too.
Artifact paths must stay inside the workspace.

Keep prior-week behaviour intact: the fake and OpenAI-compatible model
interfaces, history/context assembly, tool-call loop, permission decisions,
resource bounds, result schema, and trace envelope remain those in the public
contracts. In particular, model-proposed tool calls and their results retain
the same IDs, order, normalised arguments, and bounded model-visible result
content as defined by the inherited protocol.

## Editing and recovery behaviour

Week 4 adds the following observable editing guarantees:

- `apply_patch` succeeds only when the exact old text occurs once. Missing or
  repeated anchors fail without changing the file. A Python replacement that
  does not parse also fails without changing the file.
- A successful replacement is atomic. Preserve bytes outside the replacement,
  including existing line endings, and preserve the executable mode. A failed
  write or replacement leaves the original bytes and mode intact. Replacement
  uses the containing directory's permissions: a writable file in a non-writable
  directory cannot be replaced; a read-only file in a writable directory can
  be replaced while retaining its mode.
- The agent records enough state for conflict-aware `/undo`. It may restore a
  change only while the current path still matches the recorded after-state,
  bytes and mode. If a person or another process changed it afterward, report a
  conflict and preserve the current file.
- `/undo` takes back the most recent change not yet undone. Only successful
  changes count: a rejected, denied or failed call records nothing.
- `move_path` fails without changing anything if the destination exists. It is
  recoverable: undo must restore the original path only when
  doing so cannot overwrite a newly occupied path.
- `remove_path` removes one file and is recoverable. Undo restores its exact
  bytes and mode only when the original path remains vacant. Reject directories
  and recursive deletion.
- `/reset` clears conversation, usage, and the session undo stack, and returns
  to chat. It does not roll back changes on disk.
- A successful `apply_patch` also records a `patch_result` event whose
  `data.value` is the structured result. A successful `/undo` records an `undo`
  event with `restored: true`; a refused undo leaves files unchanged and prints
  a readable message containing the word "conflict".
- `git_status` and `git_diff` take no arguments, need no permission, and
  report changes against `HEAD`, staged and unstaged. `git_status` also lists
  untracked files.

Use the assessment aliases and argument shapes in the
[tool input/output boundary](ASSESSMENT-PROTOCOL.md#tool-input-and-output-boundary).
File changes, moves, removals, and commands require permission. Validation
precedes permission, and permission precedes side effects. In prompt mode,
present the patch preview and exact affected arguments before reading the
decision. The preview is a unified diff of the affected file (`--- `/`+++ `
headers, `@@` hunk headers, and `-`/`+` lines). A deny does not mutate a file. For a modified decision, parse and
validate the replacement arguments again, display the resulting approved
operation, and execute only those arguments. Record the decision before the
call's `tool_result` in the trace. Calls rejected during argument/tool
validation have no permission event and no side effect.

## Review workflow

Review mode is read-only with respect to workspace files. Keep inspection tools
such as Git, file, text search, and symbol queries available. Do not expose
editing tools in review mode. If the user switches to `/chat`, return to normal
chat behaviour and its ordinary permission checks; `/review` enters review mode.

Collect both staged and unstaged Git evidence (`git_status`, `git_diff`).
Inspect changed source and relevant callers.

### Configured checks

The review checks are fixed by the agent, not chosen by the model. When review
starts, the agent (the framework, not a model tool call) asks for one
permission decision covering the whole batch, listing the commands in its
prompt, then runs these commands in the workspace root with the target's own configuration (for example its
`pyproject.toml`):

| Check | Command |
| --- | --- |
| `pytest` | `python -m pytest -q`; when `coverage` is importable, `python -m coverage run -m pytest -q` instead |
| `coverage` | `python -m coverage report -m`, only when `coverage` is importable |
| `ruff` | `python -m ruff check .` (an output-format option may be added) |

Use the Python interpreter that runs the agent. Each check's status is `passed`
(exit 0), `failed` (nonzero exit), or `skipped` (the batch was denied or the
check could not start). A denied batch runs nothing; the review still writes
`REVIEW.md` stating that the checks did not run. Preserve each outcome,
including failures and skips. A command proposed later by the model is a
separate operation and needs its own permission decision. Permission is an
authorisation boundary; it does not sandbox a subprocess.

The review must leave the repository's Git state as it found it. Do not stage,
commit, stash, reset, or check out anything. Afterwards `git status --porcelain`
lists only the changes that were pending before the review; an untracked
`REVIEW.json` is tolerated. The repositories reviewed in the course's review
scenarios list `REVIEW.md` and the check caches (`.pytest_cache/`,
`.ruff_cache/`, `.coverage`, `__pycache__/`) in their `.gitignore`; your agent
must not create other files.

The check outcomes are framework observations in the normal trace. For each
check, retain a `tool_result` with `origin: "framework"`,
`kind: "review_check"`, a `tool` of `pytest`, `ruff`, or `coverage`, and a
`status` of `passed`, `failed`, or `skipped`. Include the useful command result
and evidence in the bounded observation delivered to the model. Framework
observations do not impersonate model tool calls. The report must agree with
the recorded check outcomes.

The resulting `REVIEW.md` is human-readable. Its headings, ordering, bullets,
tables, wording, and line wrapping are free. Include:

- an explicit verdict on whether the change introduces a defect or preserves
  behaviour (for example "Verdict: the change introduces a defect"); a review
  of a defective change that concludes the change preserves behaviour is wrong
  even if its findings are right, and the report of a correct change must not
  contain the phrase "introduces a defect" anywhere (for example in fixed text
  the agent adds to every report);
- a summary of staged and unstaged changes;
- the configured pytest and Ruff outcomes, plus coverage findings when
  available, each check's outcome on its own line naming the check and its
  status (for example `pytest: failed` or a table row `| pytest | failed |`);
- prioritised findings with severity/priority, existing file and line
  locations, and a rationale tied to inspected evidence; and
- uncertainty and limits of the available checks.

The agent itself writes the Git summary and the check outcomes, so that they
agree with what it recorded whatever the model answers. The verdict, findings,
and uncertainty come from the model's final answer.

A defect finding cites the changed line and, when a caller is affected, the
call site (a line in the calling function) as a further location. The review
opens both the changed file and the caller's file with `read_file` or
`view_symbol`; a location the review never opened is not evidence. A review of
a correct change still opens the changed code and its callers.

Separate observed facts from hypotheses. A passing test command is evidence
about only the tests it ran; it does not prove the absence of semantic defects.
Do not make repository edits while reviewing. The report (`REVIEW.md`, plus a
declared `REVIEW.json` if you use one) is the review artifact and the only
workspace write produced by the review workflow, apart from the check caches
that the reviewed repository ignores.

For structured findings or another presentation format, `REVIEW.md` may link
to a declared `REVIEW.json` sidecar conforming to the optional schema in the
[Review artifacts contract](ASSESSMENT-PROTOCOL.md#review-artifacts):

```json
{
  "schema_version": 1,
  "findings": [
    {
      "severity": "high",
      "locations": [{"path": "src/pricing.py", "line": 5}],
      "rationale": "The calculation doubles customer totals."
    }
  ]
}
```

The sidecar is optional. Markdown remains the required human-readable review;
there is no required number of findings, heading, word count, or fixed prose
template, apart from the verdict above. A clean change may have no defect
finding. A finding's location must exist in the reviewed repository.

## Two separate pytest runs

The pytest and Ruff checks run by review mode are evidence about the target
repository being reviewed; they belong in `REVIEW.md` and the framework trace
observations. They are not your agent's own test suite, which lives under
`tests/` in your project and follows the assignment in Artemis.
