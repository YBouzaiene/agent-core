# agent-core

A command-line coding agent in Python that chats about a project, searches and edits files behind permission checks, and works through review, repair and test-driven modes.

[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)

**[Slides (PDF)](AGENT.pdf)** · **[Multi-agent extension: budgeted-subagents](https://github.com/YBouzaiene/budgeted-subagents)**

## What and why

A language model can only propose actions; the agent decides what actually happens. agent-core is built around that idea: validation, permissions, path containment and evidence checks live in ordinary Python code, not in the model's instructions.

It was built over six weeks in the course "AI Coding Agents" (University of Passau) on top of the course starter.

## Key features

| Week | Capability |
| --- | --- |
| 1 | Chat and one-shot runs, fake and OpenAI-compatible models, JSONL trace |
| 2 | Read, list and write tools with `allow`, `deny`, `prompt` and modify permission decisions |
| 3 | Repository search, symbol index, scoped `AGENTS.md` instructions, `run_command`, token budgets |
| 4 | Safe edits (`apply_patch`, move, remove), undo, Git inspection, review mode |
| 5 | Repair mode with evidence gates, `/compact`, chat plan (`update_plan`, `/plan`) |
| 6 | TDD mode (`--mode tdd`, `/tdd`) and a Gemma text tool-call adapter |

## Architecture

```text
 user / task
      |
      v
 application loop  <-- request context, history, compaction
      |        \
      |         '--> model client (fake or OpenAI-compatible)   proposes tool calls
      v
 tool boundary: schema and path validation --> permission --> execute
      |
      v
 environment: files, commands, Git

 workflow control (review / repair / TDD) checks the evidence before a run counts as success
```

- Absolute paths, `..` and symlink escapes are rejected before any permission prompt.
- Every tool result is size-capped and says when it is truncated.
- Edits are atomic and can be undone, with conflict detection.
- Text found in the repository is treated as untrusted data.
- In repair mode, missing evidence means failure, whatever the model claims.

## Install and test

Python 3.11 or newer. The tests use scripted or mocked models, so no API key is needed.

```bash
git clone https://github.com/YBouzaiene/agent-core
cd agent-core
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
python -m pytest -q
```

## Run

```bash
agent chat ./some-workspace
agent run --workspace ./some-workspace --task task.md --output result.json
```

`agent run` accepts `--mode chat|review|repair|tdd` and `--permission-mode prompt|allow|deny`.

To use a real model, point the agent at any OpenAI-compatible endpoint:

```bash
export AGENT_LLM_PROVIDER=openai-compatible
export OPENAI_BASE_URL=... OPENAI_API_KEY=... OPENAI_MODEL=...
```

## Project layout

```text
src/agent_framework/          application loop, tools, permissions, search, symbols,
                              review, repair, TDD, undo, compaction
src/agent_framework/llm/      model clients and the Gemma tool-call adapter
tests/                        unit and integration tests
tests/fixtures/               scripted system tests
AGENT.pdf                     slides
```

## Course material

The course protocol and contract documents, `tests/support/`, `tests/fixtures/public/` and `assets/` belong to the course staff. Parts of the source tree build on the course starter.
