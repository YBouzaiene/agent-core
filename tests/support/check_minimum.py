"""Task 6 public targets and pass prerequisites; fixture effectiveness stays on Artemis."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import runpy
import shlex
import sys
import tempfile

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent.parent
sys.path.insert(
    0, str(HERE / "_runtime") if (HERE / "_runtime").is_dir() else str(PROJECT)
)

from assessments.week06 import runtime, scoring  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent-cmd", default="agent")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    data = Path(runtime.__file__).parent
    if (data / "policy.json").exists():
        policy_path, case_path = data / "policy.json", data / "cases/public"
    else:
        data = PROJECT / "tasks/week-06-tdd-integration/assessment_released"
        policy_path, case_path = data / "grading-policy.json", data / "grading-cases"
    policy = json.loads(policy_path.read_text())
    cases = runtime.load_cases(case_path)
    destination = (
        args.output.resolve()
        if args.output
        else Path(tempfile.mkdtemp(prefix="task03-targets-"))
    )
    destination.mkdir(parents=True, exist_ok=True)
    outcomes = runtime.collect(
        shlex.split(args.agent_cmd), cases, destination / "behaviour", policy
    )
    measure = runpy.run_path(str(HERE / "check_coverage.py"))["measure"]
    coverage = measure(
        Path.cwd(), sys.executable, destination / "coverage", require_branches=False
    )
    result = scoring.score(
        outcomes,
        cases,
        coverage,
        {
            "completed": True,
            "families": {"public": dict.fromkeys(scoring.FAMILIES, 0)},
            "public_faults": dict.fromkeys(
                policy["testing_minimum"]["required_scenarios"].values(), False
            ),
        },
        policy,
        mode="feedback",
    )
    report = runtime.safe_feedback(result)
    _, _, coverage_eligible = scoring.coverage_points(coverage)
    known_eligible = all(result["essentials"].values()) and coverage_eligible
    report.update(
        coverage=coverage,
        coverage_minimum_testing_met=coverage_eligible,
        coverage_public_target_met=scoring.coverage_points(coverage)[0] == 5,
        fixture_effectiveness="Pending Artemis's private reference agents; local execution cannot confirm this requirement.",
        public_pass_guaranteed=None,
        pass_eligible=None if known_eligible else False,
        assessment_status="Pass eligibility pending Artemis fixture-effectiveness checks"
        if known_eligible
        else "Pass requirements missing; capped at 49",
    )
    # The synthetic zero detection above is only an input placeholder, never an
    # assessment of the student's fixture portfolio or a local numerical grade.
    for key in (
        "public_score",
        "public_detection",
        "testing_minimum_met",
        "required_scenarios_detected",
    ):
        report.pop(key)
    runtime.write(destination / "minimum.json", report)
    print(json.dumps(report, indent=2))
    print(
        "Artemis checks your fixtures against faulty agents, including the four required scenarios. "
        "Every public behaviour check must pass for a pass grade."
    )
    return (
        0
        if all(result["essentials"].values())
        and all(r["public_target_met"] for r in report["categories"].values())
        and report["coverage_public_target_met"]
        else 1
    )


if __name__ == "__main__":
    raise SystemExit(main())
