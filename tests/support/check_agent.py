"""Run public and student-authored task directories with the shared assessment runner."""

from __future__ import annotations

import argparse
import json
import shlex
import sys
from pathlib import Path

# The starter bundles the same runtime used by the instructor runner.
_HERE = Path(__file__).resolve().parent
_PROJECT = _HERE.parent
if _HERE.name in {"student_tools", "support"}:
    _PROJECT = _HERE.parent.parent
if (_HERE / "_runtime").is_dir():
    sys.path.insert(0, str(_HERE / "_runtime"))
elif (_PROJECT / "assessments").is_dir():
    sys.path.insert(0, str(_PROJECT))

from assessments.runner.selection import run_tasks  # noqa: E402
from assessments.task import (  # noqa: E402
    authored_task_directories,
    current_week_authored,
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent-cmd", default="agent")
    parser.add_argument(
        "--tasks", "--fixtures", dest="tasks", type=Path, action="append"
    )
    parser.add_argument("--week", type=int, choices=range(1, 7))
    parser.add_argument("--output", type=Path)
    parser.add_argument("--evaluation", choices=("offline", "live"), default="offline")
    args = parser.parse_args()
    root = _PROJECT / "tests/fixtures"
    current = root / "current-week.json"
    week = args.week or (
        json.loads(current.read_text())["week"] if current.exists() else None
    )
    public = root / "public"
    if week and (public / f"week-{week:02d}").is_dir():
        public = public / f"week-{week:02d}"
    missing_authored = False
    if args.tasks:
        selected = args.tasks
    elif week:
        # Earlier weeks' fixtures stay in the cumulative repository; they are
        # skipped by name before parsing, so a broken one cannot block this week.
        authored, invalid = current_week_authored(root, week)
        if invalid:
            parser.error(
                "invalid current-week fixtures: "
                + "; ".join(f"{i['fixture']}: {i['error']}" for i in invalid)
            )
        selected = [public, *authored]
        missing_authored = not authored
    else:
        selected = [public, *authored_task_directories(root)]
    try:
        report = run_tasks(
            tuple(shlex.split(args.agent_cmd)),
            selected,
            week,
            args.output,
            evaluation=args.evaluation,
        )
    except (ValueError, OSError) as error:
        parser.error(str(error))
    for result in report["results"]:
        failures = "; ".join(
            check["name"] + ": " + check["message"]
            for check in result["checks"]
            if not check["passed"]
        )
        print(result["task"], "PASS" if result["passed"] else "FAIL: " + failures)
    if missing_authored:
        # Artemis fails the fixture item until the week has an authored fixture.
        print(
            f"FAIL: no w{week:02d}-* fixtures of your own in tests/fixtures/; "
            "add at least one (see tests/fixtures/README.md)"
        )
        return 1
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
