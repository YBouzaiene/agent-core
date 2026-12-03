"""Run the prescribed pytest suite with instructor-equivalent line and branch coverage."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path


def measure(
    project: Path,
    python: str,
    output: Path,
    timeout: float = 120,
    *,
    require_branches: bool = True,
) -> dict:
    project, output = project.resolve(), output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    source = project / "src"
    tests = project / "tests"
    if not source.is_dir() or not tests.is_dir():
        raise ValueError("the repository must contain src/ and tests/")
    if not list(source.rglob("*.py")):
        raise ValueError("src/ must contain production Python code")
    # Use our configuration rather than submission-controlled coverage settings.
    config = output / "coverage.ini"
    config.write_text(
        "[run]\nsource = " + str(source) + "\n"
        "branch = true\nparallel = true\npatch = subprocess\n"
        "[report]\nexclude_lines =\nexclude_also =\n"
        "partial_branches =\npartial_also =\nprecision = 2\n",
        encoding="utf-8",
    )
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("COVERAGE_") and key != "PYTEST_ADDOPTS"
    }
    env["COVERAGE_FILE"] = str(output / ".coverage")
    xml_path = output / "pytest.xml"

    def command(xml: Path, cache: Path, deselect: tuple[str, ...] = ()) -> list[str]:
        return [
            python,
            "-m",
            "coverage",
            "run",
            "--rcfile",
            str(config),
            "-m",
            "pytest",
            "--ignore=tests/fixtures",
            "--ignore=tests/support",
            "--ignore=tests/examples",
            str(tests),
            "-o",
            "addopts=",
            "-o",
            "testpaths=tests",
            "-o",
            f"cache_dir={cache}",
            "--junitxml",
            str(xml),
            *(f"--deselect={node}" for node in deselect),
        ]

    timed_out = False
    try:
        with (output / "pytest.log").open("w", encoding="utf-8") as log:
            run = subprocess.run(
                command(xml_path, output / "pytest-cache"),
                cwd=project,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=timeout,
                check=False,
            )
            exit_code = run.returncode
    except subprocess.TimeoutExpired:
        timed_out, exit_code = True, None
    cases = (
        list(ET.parse(xml_path).getroot().iter("testcase")) if xml_path.exists() else []
    )
    skipped = sum(case.find("skipped") is not None for case in cases)
    failed = sum(
        case.find("failure") is not None or case.find("error") is not None
        for case in cases
    )
    suite_passed = exit_code == 0 and bool(cases) and skipped == 0 and failed == 0
    passed_count = len(cases) - skipped - failed
    coverage_scope, rerun_exit_code = "all-tests", None
    if failed and not timed_out:
        # Only passing tests count: measure them again without the failures.
        # The rerun must pass completely, so no test depends on a failing one.
        lastfailed = output / "pytest-cache/v/cache/lastfailed"
        nodes = (
            tuple(sorted(json.loads(lastfailed.read_text())))
            if lastfailed.exists()
            else ()
        )
        for stale in output.glob(".coverage*"):
            stale.unlink()
        try:
            with (output / "pytest-passing.log").open("w", encoding="utf-8") as log:
                rerun_exit_code = subprocess.run(
                    command(
                        output / "pytest-passing.xml",
                        output / "pytest-cache-passing",
                        nodes,
                    ),
                    cwd=project,
                    env=env,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    timeout=timeout,
                    check=False,
                ).returncode
        except subprocess.TimeoutExpired:
            pass
        coverage_scope = "passing-tests" if rerun_exit_code == 0 else "unmeasured"
    coverage_path = output / "coverage.json"
    with (output / "coverage.log").open("w", encoding="utf-8") as log:
        combined = subprocess.run(
            [python, "-m", "coverage", "combine", "--rcfile", str(config), str(output)],
            cwd=project,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=False,
            timeout=timeout,
        )
        reported = subprocess.run(
            [
                python,
                "-m",
                "coverage",
                "json",
                "--rcfile",
                str(config),
                "-o",
                str(coverage_path),
            ],
            cwd=project,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=False,
            timeout=timeout,
        )
    data = json.loads(coverage_path.read_text()) if coverage_path.exists() else {}
    totals = data.get("totals", {})
    covered_paths = set()
    for name in data.get("files", {}):
        p = Path(name)
        covered_paths.add(
            (project / p).resolve() if not p.is_absolute() else p.resolve()
        )
    # Coverage must enumerate even untouched modules. Empty __init__.py files
    # have no executable lines, but are still part of the source inventory.
    omitted = sorted(
        str(p.relative_to(project))
        for p in source.rglob("*.py")
        if p.resolve() not in covered_paths
    )
    measurement_ok = (
        combined.returncode == 0
        and reported.returncode == 0
        and totals.get("num_statements", 0) > 0
        and not omitted
    )
    full_line_coverage = measurement_ok and totals.get("missing_lines") == 0
    full_branch_coverage = (
        measurement_ok
        and data.get("meta", {}).get("branch_coverage") is True
        and totals.get("missing_branches") == 0
    )
    statements = totals.get("num_statements", 0)
    branches = totals.get("num_branches", 0)
    result = {
        "schema_version": 1,
        "passed": suite_passed
        and full_line_coverage
        and (full_branch_coverage or not require_branches),
        "suite_passed": suite_passed,
        "full_line_coverage": full_line_coverage,
        "full_branch_coverage": full_branch_coverage,
        "branch_coverage_required": require_branches,
        "pytest_exit_code": exit_code,
        "timed_out": timed_out,
        "test_count": len(cases),
        "skipped": skipped,
        "failed": failed,
        "passed_count": passed_count,
        "coverage_scope": coverage_scope,
        "rerun_exit_code": rerun_exit_code,
        "num_statements": statements,
        "missing_lines": totals.get("missing_lines"),
        "percent_covered": totals.get("percent_covered"),
        "percent_lines_covered": (
            100 * totals.get("covered_lines", 0) / statements if statements else None
        ),
        "num_branches": branches,
        "covered_branches": totals.get("covered_branches", 0),
        "missing_branches": totals.get("missing_branches"),
        "percent_branches_covered": (
            100 * totals.get("covered_branches", 0) / branches
            if branches
            else (100 if full_branch_coverage else None)
        ),
        "omitted_files": omitted,
    }
    (output / "student-tests.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=Path.cwd())
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--timeout", type=float, default=120)
    args = parser.parse_args()
    # Later material updates retain their existing line-only policy. The
    # instructor passes the trusted exercise week directly to measure(); this
    # local material marker cannot weaken instructor grading.
    marker = args.project / "tests/fixtures/current-week.json"
    week = json.loads(marker.read_text()).get("week", 1) if marker.exists() else 1
    with tempfile.TemporaryDirectory(prefix="agent-coverage-") as temp:
        output = args.output or Path(temp)
        result = measure(
            args.project, args.python, output, args.timeout, require_branches=week == 1
        )
        print(json.dumps(result, indent=2))
        if not result["passed"]:
            report = output / "coverage.json"
            if report.exists():
                for name, data in json.loads(report.read_text())["files"].items():
                    if data["missing_lines"]:
                        print(name, "missing lines:", data["missing_lines"])
                    if data.get("missing_branches"):
                        print(name, "missing branches:", data["missing_branches"])
        return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
