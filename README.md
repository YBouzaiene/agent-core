# agent-core

A command-line coding agent built incrementally over six weeks for the
"AI Coding Agents" . Python 3.11+.

> 📄 **Project Presentation & Summary:** [AGENT.pdf](AGENT.pdf)

## Features by week

| Week | Capability |
| --- | --- |
| 1 | Conversational agent: config, fake and OpenAI-compatible models, JSONL trace, `agent chat`, `agent run` |
| 2 | Tools and permissions: read, list, write files; allow, deny, prompt, modify |
| 3 | Repository search, symbol index, scoped instructions, `run_command`, token budgets |
| 4 | Safe edits (`apply_patch`, move, remove), undo, Git inspection, review mode |
| 5 | Repair mode with evidence gates, `/compact`, chat plan (`update_plan`, `/plan`) |
| 6 | TDD mode (`--mode tdd`, `/tdd`) and Gemma text tool-call adapter |

## Quick start

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
python -m pytest -q
agent chat ./some-workspace
```

## Testing

- Unit and integration tests under `tests/` (line coverage 100%).
- Runnable system fixtures under `tests/fixtures/` driven by a scripted model.

## Notes

Work-supplied files under `tests/support/` and
`tests/fixtures/public/` belong to the course staff.
