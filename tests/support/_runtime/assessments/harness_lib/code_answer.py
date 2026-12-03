"""Grade a code answer by running a task's tests on it (HumanEval format)."""

from __future__ import annotations

import re
import subprocess
import sys
import tempfile
from pathlib import Path

from assessments.harness import AssessmentContext, CheckResult, failed, passed
from assessments.harness_lib.process import OutputLimitExceeded, run_bounded

FENCE = re.compile(
    r"^```[ \t]*(?:python|py)?[ \t]*\n(.*?)^```", re.DOTALL | re.MULTILINE
)


def extract_code(answer: str) -> str:
    """Return the last fenced Python block, or the whole answer if there is none."""

    blocks = FENCE.findall(answer)
    return blocks[-1] if blocks else answer


def program(code: str, problem: dict[str, str]) -> str:
    """Combine an answer with the task's tests; a bare body completes the prompt."""

    defines = re.search(rf"^def {re.escape(problem['entry_point'])}\b", code, re.M)
    solution = code if defines else problem["prompt"] + code
    # Keep the prompt's imports available to complete-function answers.
    imports = "".join(
        line + "\n"
        for line in problem["prompt"].splitlines()
        if line.startswith(("import ", "from "))
    )
    return (
        f"{imports}{solution}\n\n{problem['test']}\n\ncheck({problem['entry_point']})\n"
    )


def run_tests(code: str, problem: dict[str, str], timeout: float = 10) -> str | None:
    """Return None when the tests pass, otherwise a short failure description."""

    with tempfile.TemporaryDirectory(prefix="code-answer-") as name:
        path = Path(name) / "candidate.py"
        path.write_text(program(code, problem), encoding="utf-8")
        try:
            completed = run_bounded(
                [sys.executable, "-I", "-S", str(path)],
                Path(name),
                timeout,
                env={"PYTHONIOENCODING": "utf-8"},
                max_output_bytes=16_384,
            )
        except subprocess.TimeoutExpired:
            return f"tests exceeded {timeout:g} s"
        except OutputLimitExceeded:
            return "tests produced too much output"
    if completed.returncode == 0:
        return None
    lines = (completed.stderr or completed.stdout).strip().splitlines()
    return lines[-1] if lines else f"tests exited with {completed.returncode}"


def code_answer_passes(
    context: AssessmentContext,
    problem: dict[str, str],
    *,
    name: str = "code_answer_passes_tests",
    capability: str | None = None,
) -> CheckResult:
    """Run the task's tests on the code in the result answer."""

    answer = context.result.get("answer") if context.result else None
    if not isinstance(answer, str) or not answer.strip():
        return failed(name, "result has no answer", capability)
    failure = run_tests(extract_code(answer), problem)
    return (
        passed(name, capability)
        if failure is None
        else failed(name, failure, capability)
    )
