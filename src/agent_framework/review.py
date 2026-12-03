"""Review workflow helpers: the fixed check batch and the agent-written report parts."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

CHECK_TIMEOUT_SECONDS = 120
OUTPUT_LIMIT = 4000
EDITING_TOOLS = frozenset({"apply_patch", "write_file", "move_path", "remove_path"})


@dataclass(frozen=True)
class CheckOutcome:
    tool: str
    status: str  # passed, failed or skipped
    command: list[str]
    output: str = ""
    exit_code: int | None = None


def coverage_available() -> bool:
    return importlib.util.find_spec("coverage") is not None


def planned_checks() -> list[tuple[str, list[str]]]:
    """The fixed checks, as (name, command) pairs, using the interpreter running the agent."""

    python = sys.executable
    if coverage_available():
        return [
            ("pytest", [python, "-m", "coverage", "run", "-m", "pytest", "-q"]),
            ("coverage", [python, "-m", "coverage", "report", "-m"]),
            ("ruff", [python, "-m", "ruff", "check", "."]),
        ]
    return [
        ("pytest", [python, "-m", "pytest", "-q"]),
        ("ruff", [python, "-m", "ruff", "check", "."]),
    ]


def prompt_commands() -> list[list[str]]:
    """The commands listed in the permission prompt (readable names, not the interpreter path)."""

    return [["python", *command[1:]] for _, command in planned_checks()]


def skipped_outcomes(reason: str) -> list[CheckOutcome]:
    return [CheckOutcome(name, "skipped", command, reason) for name, command in planned_checks()]


def run_checks(workspace: Path) -> list[CheckOutcome]:
    """Run every planned check in the workspace root and keep each outcome."""

    outcomes = []
    for name, command in planned_checks():
        try:
            done = subprocess.run(
                command,
                cwd=workspace,
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                timeout=CHECK_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            outcomes.append(CheckOutcome(name, "skipped", command, f"could not run: {error}"))
            continue
        text = (done.stdout + done.stderr)[-OUTPUT_LIMIT:]
        status = "passed" if done.returncode == 0 else "failed"
        outcomes.append(CheckOutcome(name, status, command, text, done.returncode))
    return outcomes


def format_checks(outcomes: list[CheckOutcome]) -> str:
    """One line per check, naming the check and its recorded status."""

    return "\n".join(f"- {item.tool}: {item.status}" for item in outcomes)


def split_entries(entries: list[str]) -> tuple[list[str], list[str], list[str]]:
    """Split porcelain lines into staged, unstaged and untracked entries."""

    staged, unstaged, untracked = [], [], []
    for line in entries:
        code, path = line[:2], line[3:]
        if code == "??":
            untracked.append(path)
            continue
        if code[0] not in " ?":
            staged.append(f"{code[0]} {path}")
        if code[1] != " ":
            unstaged.append(f"{code[1]} {path}")
    return staged, unstaged, untracked


def git_summary(entries: list[str]) -> str:
    staged, unstaged, untracked = split_entries(entries)
    lines = []
    for title, items in (
        ("Staged changes", staged),
        ("Unstaged changes", unstaged),
        ("Untracked files", untracked),
    ):
        lines.append(f"{title}:")
        lines.extend(f"- {item}" for item in items) if items else lines.append("- none")
    return "\n".join(lines)


def observation_text(outcomes: list[CheckOutcome], entries: list[str]) -> str:
    """Evidence appended to the task so the model can see what the agent recorded."""

    parts = ["\n\nFramework observations (recorded by the agent, not by the model):\n"]
    parts.append(git_summary(entries))
    parts.append("\nCheck outcomes:\n" + format_checks(outcomes))
    for item in outcomes:
        if item.status == "failed" and item.output:
            parts.append(f"\n{item.tool} output (tail):\n{item.output[-1500:]}")
    return "\n".join(parts)


def build_report(answer: str, outcomes: list[CheckOutcome], entries: list[str]) -> str:
    """REVIEW.md: agent-written Git summary and check outcomes, then the model's answer."""

    notes = ""
    if outcomes and all(item.status == "skipped" for item in outcomes):
        notes = "\nThe checks did not run, so there is no test or lint evidence.\n"
    return (
        "# Review report\n\n## Git summary\n\n"
        + git_summary(entries)
        + "\n\n## Check outcomes\n\n"
        + format_checks(outcomes)
        + "\n"
        + notes
        + "\n## Review by the model\n\n"
        + answer.strip()
        + "\n"
    )
