# Week 6 public checks

The public development scenarios are the `w06-*` task directories installed in
`tests/fixtures/public/week-06/`. Each is a full runner scenario: its
`fixture/` holds the workspace inputs and its `expect.json` the declarative
observations, in the same task format as your own fixtures
(see the [fixture guide](tests/fixtures/README.md)). `check_agent.py` runs them
together with your own Week 6 fixtures, as the project `README.md` describes.
The essential grading probes are a separate set, described below.

The checks exercise TDD through the public agent CLI. Task `w06-tdd-cycles-01`
is the designated lab. The other cases are practice; the Gemma-compatible
transport case checks integration of the supplied helper. Each generated target
brief gives the behaviour and required TDD cycle count.

The checker invokes fake-model run cases through the public CLI and validates
the result and trace protocol plus asserted workspace and tool observations.
The transport case starts a local HTTP endpoint and checks the captured request
and returned tool message; no external API key is needed. The checks inspect
test-first order, meaningful red, exact green, refactor/no-refactor handling,
next-test progress, target behaviour, transport integration, and the
earlier-week rules these scenarios rely on. Scripted call order is reported as protocol conformance,
separately from meaningful behaviour and test quality.

## Automatic grading — revision 2026-11-23

The examples described above are development scenarios, not the essential
public grading probes. `tests/support/check_minimum.py` runs the 9 public
probes and measures line coverage from passing tests. Their inputs and policy
are shipped under `tests/support/_runtime/`. Artemis reports one summary per
assessment category, plus coverage, fixture effectiveness and overall pass
requirements. All full public targets guarantee 50/100; final grading supplies
up to 50 additional points. The four fixture-detection contracts and the 49-point
cap are specified in the assignment. There are no manual marks. Individual
hidden diagnostics are not published.

## Categories and exact rule shares

The 9 public cases contain 9 rules; the 44 hidden cases contain 44 rules.
Behaviour budgets stay at 40 public + 35 hidden points.

| Behaviour category | Public rules | Points per public rule | Hidden rules | Points per hidden rule |
| --- | ---: | ---: | ---: | ---: |
| Test-first red, green and refactor | 5 | 18/5 | 22 | 15/22 |
| Provider tool-call integration | 1 | 6/1 | 7 | 5/7 |
| CLI, result and trace protocol | 1 | 8/1 | 5 | 6/5 |
| Inherited capability preservation | 1 | 4/1 | 5 | 5/5 |
| Failure and limit outcomes | 1 | 4/1 | 5 | 4/5 |

A rule earns its full share only when every assertion passes; otherwise it
earns zero. Rules share their category's budget equally within each pool.
Fractions are kept until the final total is rounded to two decimal places.
The public policy's `checks` and `rule_points` maps give each rule's category,
pool, numerator and denominator. Hidden inputs and scripts stay private;
their point allocation is public.

Every probe must reach its expected end: a normal success, an intentional
TDD or repair failure, an entry refusal, or a truthful limit. The exit code,
the result status and the final `session_end` status must agree. A model error
or an exhausted script earns no behaviour credit. When a run should fail, the
script answers a premature final answer once more, so an agent that gives the
model one piece of feedback and asks again still ends with `failure`. A probe
that expects a refusal also checks that the steps before it were accepted: a
test edit, a failing check, an implementation edit after red, or a passing
check. An agent that refuses everything therefore does not pass it.

The nine public probes cover a complete two-cycle TDD run with a refactor, an
implementation edit before red, a setup failure that is not red, a different
passing command after the implementation, an unverified refactor, one Gemma
tool call, a plain CLI reply, a denied edit, and an iteration limit. A refused
edit must return `ok: false` with `mode_denied` and leave the file unchanged.
The trace may record the refusal as a `deny` decision, but not as `allow` or
`modify`.

Hidden probes also cover:

- which failures count as red: a bare nonzero exit, an assertion in `setUp`,
  and a timeout do not;
- an already passing new test, a weakened test, or a check rerun with
  `purpose: "exploratory"` does not count as red or green;
- a green with no change since red does not complete a cycle, including after an
  identical file rewrite;
- an existing failing test can establish red without a test edit, and a missing
  name in an existing module is red;
- a later failing verification command replaces the recorded check;
- a check that rewrites the implementation cannot itself establish red;
- write, move and remove operations all obey the gate; the three documented
  test-path conventions remain editable before red;
- after a corrected test, only an exact restore of the last green is allowed;
- a command that changes the target after green makes `success` impossible
  until the check is run again;
- a refactor that broke the check and was corrected;
- a no-refactor finish;
- the requested number of cycles, including a run that stops one cycle short;
- TDD on a worktree with uncommitted changes;
- `/tdd` in chat;
- no `update_plan` tool offered in TDD;
- trace pairing and order;
- Gemma calls through permission and validation, and malformed or incomplete
  Gemma text;
- native calls take precedence over text calls in complete and streamed replies;
- generated call ids remain unique across replies;
- context and output-token limits, and a TDD token stop retaining test evidence;
- repair entry and the repair edit gate, compaction, and `/reset`.

Coverage adds 5 public points above 80%, then 3 at 90% and 2 at 100% in final
grading. The executed passing-test suite needs 60% coverage, at least one passing
test, and no skipped/xfail tests to meet the testing minimum.

Fixture effectiveness uses five public and six hidden faults:

| Fault family | Public points | Public faults | Hidden points | Hidden faults | Points per hidden fault |
| --- | ---: | ---: | ---: | ---: | ---: |
| Test-first workflow | 2 | 2 (1 each) | 4 | 4 | 1 |
| Provider integration | 2 | 1 | 4 | 1 | 4 |
| Red evidence and outcomes | 1 | 2 (1/2 each) | 2 | 1 | 2 |

The four required public contracts are refusing implementation edits before
red, matching green, executing a provider tool call, and not counting a setup
failure as red. All four plus 60% coverage and every public behaviour rule are
pass requirements. Missing one applies one 49-point cap. All public targets
(40 behaviour + 5 coverage + 5 fault detection) give 50/100, which hidden
failures cannot reduce.

The outside-change probe modifies the implementation immediately before the
model’s final reply, after green: a prior pass must not permit success.

The chat-entry probe checks both a failed and a successful `/tdd` task and
then an ordinary reply. Explicit cycle counts must not be confused with nearby
acceptance values, as in “above 8 in one test-first cycle”.
