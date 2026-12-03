"""Small instructor-owned oracles run outside the grader's Python process."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from assessments.harness_lib.process import OutputLimitExceeded, run_bounded
from assessments.harness_lib.test_execution import run_tests

IMPORT_TARGET = """
import copy, importlib, json, sys
from pathlib import Path

root, relative = Path(sys.argv[1]), Path(sys.argv[2])
arguments = sys.argv[3:]
# Import as a real package module so absolute (``from src.helper import ...``)
# and relative imports work; the source directory keeps ``import helper`` working.
sys.path[:0] = [str(root), str((root / relative).parent)]
module = importlib.import_module('.'.join(relative.with_suffix('').parts))
"""


def _probe(
    workspace: Path, source_path: str, assertion: str, arguments: list[str]
) -> bool:
    if not (workspace / source_path).is_file():
        return False
    try:
        result = run_bounded(
            [
                sys.executable,
                "-I",
                "-S",
                "-c",
                IMPORT_TARGET + assertion,
                str(workspace),
                source_path,
                *arguments,
            ],
            cwd=workspace,
            env={"PATH": "/usr/bin:/bin"},
            timeout=3,
        )
    except (OSError, subprocess.TimeoutExpired, OutputLimitExceeded):
        return False
    return result.returncode == 0


def constant_matches(
    workspace: Path, source_path: str, name: str, expected: int
) -> bool:
    """Accept equivalent definitions, not only one AST/source spelling."""
    return _probe(
        workspace,
        source_path,
        "\nassert getattr(module, arguments[0]) == int(arguments[1])\n",
        [name, str(expected)],
    )


def clamp_matches(
    workspace: Path, source_path: str, name: str, lower: int, upper: int
) -> bool:
    """Test edges, interior values, and distant outliers independently of student tests."""
    assertion = """
function = getattr(module, arguments[0])
lower, upper = int(arguments[1]), int(arguments[2])
values = [lower - 10000, upper + 10000, lower - 1, lower, upper, upper + 1]
values += [lower + (upper - lower) * fraction // 16 for fraction in range(17)]
for value in values:
    assert function(value) == max(lower, min(value, upper)), value
"""
    return _probe(workspace, source_path, assertion, [name, str(lower), str(upper)])


def case_table_matches(
    workspace: Path, source_path: str, name: str, cases: list[list[Any]]
) -> bool:
    """Run support-data input/output pairs; the cases never enter the workspace."""
    assertion = """
function = getattr(module, arguments[0])
for given, wanted in json.loads(arguments[1]):
    original = copy.deepcopy(given)
    assert function(given) == wanted, (original, wanted)
    assert given == original, ('input modified', original)
"""
    return _probe(workspace, source_path, assertion, [name, json.dumps(cases)])


def clamp_tests_detect_faults(
    workspace: Path,
    source_path: str,
    name: str,
    lower: int,
    upper: int,
    command: tuple[str, ...] | None = None,
) -> bool:
    """Require student assertions to detect missing lower and upper bounds.

    Mutants run only in disposable copies. This is a small test-quality signal,
    not a claim that passing these two probes proves comprehensive coverage.
    """
    return tests_detect_expressions(
        workspace,
        source_path,
        name,
        (f"min(value, {upper})", f"max(value, {lower})"),
        command,
    )


def tests_detect_expressions(
    workspace: Path,
    source_path: str,
    name: str,
    expressions: tuple[str, ...],
    command: tuple[str, ...] | None = None,
) -> bool:
    """Require assertion failures, rather than import errors, for each fault."""
    detected = detected_faults(workspace, source_path, name, expressions, command)
    return detected is not None and set(expressions) <= detected


def detected_faults(
    workspace: Path,
    source_path: str,
    name: str,
    expressions: tuple[str, ...],
    command: tuple[str, ...] | None = None,
) -> set[str] | None:
    """Return the faults one check detects, or ``None`` if it is not green first.

    The green baseline runs once per check, however many faults are probed.
    """
    if not run_tests(workspace, command).green:
        return None
    detected = set()
    for expression in expressions:
        with tempfile.TemporaryDirectory(prefix="course-test-quality-") as temporary:
            copy = Path(temporary) / "workspace"
            shutil.copytree(
                workspace,
                copy,
                ignore=shutil.ignore_patterns(".git", "__pycache__", ".venv"),
            )
            source = copy / source_path
            try:
                # Replace the public one-argument callable regardless of how it
                # was originally defined (ordinary function, lambda, or import).
                mutant = (
                    f"\ndef {name}(*args, **kwargs):\n"
                    "    value = args[0] if args else next(iter(kwargs.values()))\n"
                    f"    return {expression}\n"
                )
                source.write_text(
                    source.read_text(encoding="utf-8") + mutant, encoding="utf-8"
                )
                completed = run_tests(copy, command)
            except (OSError, subprocess.TimeoutExpired, OutputLimitExceeded):
                continue
            if completed.detected_fault:
                detected.add(expression)
    return detected


def normalized_text_matches(workspace: Path, source_path: str, name: str) -> bool:
    """Check Unicode and boundary behavior independently of authored tests."""
    return _probe(
        workspace,
        source_path,
        r"""
function = getattr(module, arguments[0])
for value in ('', '  ', 'a', '  Mixed  CASE  ', '\tStraße\n', '\u2003CAFÉ\u2003', 'two  spaces'):
    assert function(value) == value.strip().casefold(), repr(value)
""",
        [name],
    )
