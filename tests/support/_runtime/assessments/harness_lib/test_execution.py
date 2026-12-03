"""Execute a recorded test command and collect framework-neutral evidence."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from assessments.harness_lib.process import OutputLimitExceeded, run_bounded

__test__ = False

# Installed only in the bounded child process, including its Python children.
UNITTEST_ADAPTER = """
import json, os, unittest
_original = unittest.TextTestRunner.run
def _record(self, test):
    result = _original(self, test)
    with open(os.environ['COURSE_TEST_REPORT'], 'a', encoding='utf-8') as stream:
        stream.write(json.dumps({'schema_version': 1, 'tests': result.testsRun,
            'assertion_failures': len(result.failures), 'errors': len(result.errors)}) + '\\n')
    return result
unittest.TextTestRunner.run = _record
"""


@dataclass(frozen=True)
class TestEvidence:
    exit_code: int | None
    tests: int = 0
    assertion_failures: int = 0
    errors: int = 0
    details: str = ""

    @property
    def green(self) -> bool:
        return (
            self.exit_code == 0
            and self.tests > 0
            and not self.assertion_failures
            and not self.errors
        )

    @property
    def detected_fault(self) -> bool:
        return (
            self.exit_code not in (None, 0)
            and self.tests > 0
            and self.assertion_failures > 0
            and self.errors == 0
        )


def run_tests(workspace: Path, command: tuple[str, ...] | None = None) -> TestEvidence:
    """Use the recorded command, an explicit adapter command, or a discovery fallback.

    Other test frameworks can append the documented JSONL evidence to
    COURSE_TEST_REPORT. The process exit status alone is never test-quality evidence.
    """
    configuration = workspace / "test-command.json"
    if configuration.is_file():
        try:
            value = json.loads(configuration.read_text(encoding="utf-8"))
            arguments = value.get("arguments") if isinstance(value, dict) else None
            if (
                not isinstance(arguments, list)
                or not arguments
                or not all(isinstance(x, str) and x for x in arguments)
            ):
                raise ValueError(
                    "test-command.json requires a nonempty string argument list"
                )
            command = tuple(arguments)
        except (OSError, ValueError) as exc:
            return TestEvidence(None, details=str(exc))
    if command is None:
        command = (
            (sys.executable, "-m", "pytest", "-q")
            if importlib.util.find_spec("pytest")
            else (
                sys.executable,
                "-m",
                "unittest",
                "discover",
                "-s",
                "tests",
                "-q",
            )
        )
    with tempfile.TemporaryDirectory(prefix="course-test-evidence-") as directory:
        adapter = Path(directory)
        (adapter / "sitecustomize.py").write_text(UNITTEST_ADAPTER, encoding="utf-8")
        report = adapter / "results.jsonl"
        environment = os.environ.copy()
        environment["COURSE_TEST_REPORT"] = str(report)
        environment["PYTHONPATH"] = os.pathsep.join(
            (
                str(adapter),
                str(Path(__file__).parent),
                str(workspace.resolve()),
                environment.get("PYTHONPATH", ""),
            )
        )
        plugins = environment.get("PYTEST_PLUGINS", "")
        environment["PYTEST_PLUGINS"] = ",".join(
            filter(None, (plugins, "course_pytest_results"))
        )
        try:
            completed = run_bounded(command, cwd=workspace, env=environment, timeout=10)
            records = [
                json.loads(line)
                for line in report.read_text(encoding="utf-8").splitlines()
            ]
            if not records or any(
                not isinstance(row, dict)
                or row.get("schema_version") != 1
                or any(
                    type(row.get(key)) is not int or row[key] < 0
                    for key in ("tests", "assertion_failures", "errors")
                )
                or row["assertion_failures"] + row["errors"] > row["tests"]
                for row in records
            ):
                raise ValueError("missing or invalid structured test evidence")
            return TestEvidence(
                completed.returncode,
                **{
                    key: sum(row[key] for row in records)
                    for key in ("tests", "assertion_failures", "errors")
                },
                details=completed.stdout + completed.stderr,
            )
        except (
            OSError,
            ValueError,
            subprocess.TimeoutExpired,
            OutputLimitExceeded,
        ) as exc:
            return TestEvidence(None, details=str(exc))
