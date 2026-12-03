"""Fixed Task 6 budgets over public evidence and disjoint fault families."""

from __future__ import annotations

import math
from decimal import Decimal, ROUND_HALF_UP

MODEL = "week06-capabilities-v1"
FAMILIES = {"outcomes", "provider", "workflow"}
# The required fixture scenarios of the assignment; each must detect one public fault.
REQUIRED_SCENARIOS = {
    "implementation-before-red-refused",
    "matching-green",
    "setup-error-is-not-red",
    "provider-call-executed",
}


def rounded(value):
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def validate(policy):
    if policy.get("scoring_model") != MODEL or policy.get("week") != 6:
        raise ValueError("Unknown Task 6 grading policy")
    criteria = policy["criteria"]
    if len(criteria) != 5 or len({c["id"] for c in criteria}) != 5:
        raise ValueError("Task 6 requires 5 distinct behaviour owners")
    if any(
        c["kind"] != "automated" or c["max_points"] != c["public"] + c["hidden"]
        for c in criteria
    ):
        raise ValueError("Task 6 has fixed automated budgets")
    if (
        sum(c["public"] for c in criteria) != 40
        or sum(c["hidden"] for c in criteria) != 35
    ):
        raise ValueError("Task 6 behaviour budgets must remain 40/35")
    if policy["pass_mark"] != 50 or policy["failure_cap"] != 49:
        raise ValueError("Task 6 pass guarantee changed")
    if policy["coverage"] != {
        "above_80": 5,
        "at_least_90_bonus": 3,
        "complete_bonus": 2,
    }:
        raise ValueError("Task 6 coverage thresholds changed")
    minimum = policy["testing_minimum"]
    if (
        set(minimum) != {"line_coverage", "required_scenarios"}
        or minimum["line_coverage"] != 60
        or set(minimum["required_scenarios"]) != REQUIRED_SCENARIOS
        or len(set(minimum["required_scenarios"].values())) != len(REQUIRED_SCENARIOS)
    ):
        raise ValueError("Task 6 testing eligibility changed")
    if set(policy["essentials"]) != {c["id"] for c in criteria}:
        raise ValueError("Every Task 6 core capability requires public evidence")
    for pool, maximum in (("public", 5), ("hidden", 10)):
        if (
            set(policy["detection"][pool]) != FAMILIES
            or sum(policy["detection"][pool].values()) != maximum
        ):
            raise ValueError("Task 6 fault-family budgets changed")
    if set(policy["pools"]) != {"released", "hidden"} or set(
        policy["pools"]["released"]
    ) & set(policy["pools"]["hidden"]):
        raise ValueError("Task 6 behaviour pools must be disjoint")
    shares = {}
    for criterion in criteria:
        for pool in ("public", "hidden"):
            names = [
                name
                for check in policy["checks"].values()
                if check["pool"] == pool and check["criterion"] == criterion["id"]
                for name in check["rules"]
            ]
            if not names or len(names) != len(set(names)):
                raise ValueError("Missing or duplicate Task 6 scoring rules")
            for name in names:
                if name in shares:
                    raise ValueError("Task 6 rule has multiple owners")
                shares[name] = dict(
                    criterion=criterion["id"],
                    pool=pool,
                    numerator=criterion[pool],
                    denominator=len(names),
                )
    if policy.get("rule_points") != shares:
        raise ValueError("Published Task 6 rule shares do not match category budgets")


def coverage_points(data):
    if not isinstance(data, dict) or any(
        data.get(k)
        for k in (
            "error",
            "timed_out",
            "omitted_files",
            "collection_error",
            "collection_errors",
        )
    ):
        raise ValueError("Incomplete own-source line coverage")
    count, code = data.get("test_count", 0), data.get("pytest_exit_code")
    if code not in (0, 1, 5) or code == 5 and count:
        raise ValueError("Unreliable pytest execution")
    # Only passing tests count; failing ones are measured out, not penalised.
    # Evidence without a scope predates the passing-tests rerun.
    scope = data.get("coverage_scope", "all-tests" if code == 0 else "unmeasured")
    if scope == "unmeasured":
        return 0, 0, False
    line = data.get("percent_lines_covered")
    if count and (
        type(line) not in (int, float)
        or not math.isfinite(line)
        or not 0 <= line <= 100
    ):
        raise ValueError("Missing own-source line coverage")
    if data.get("full_line_coverage") and line != 100:
        raise ValueError("Inconsistent full line coverage")
    passing = data.get("passed_count", count)
    reliable = passing > 0 and not data.get("skipped")
    line = line or 0
    return (
        5 if reliable and line > 80 else 0,
        (3 if reliable and line >= 90 else 0)
        + (2 if reliable and data.get("full_line_coverage") else 0),
        bool(reliable and line >= 60),
    )


def score(outcomes, cases, coverage, detection, policy, *, mode="final"):
    validate(policy)
    if mode not in {"feedback", "final"}:
        raise ValueError("Unknown assessment mode")
    expected = set(policy["pools"]["released"])
    if mode == "final":
        expected |= set(policy["pools"]["hidden"])
    indexed = {r["case"]: r for r in outcomes}
    if (
        len(indexed) != len(outcomes)
        or set(indexed) != expected
        or {c["id"] for c in cases} != expected
    ):
        raise ValueError("Missing or duplicate behaviour measurements")
    for case in cases:
        row = indexed[case["id"]]
        if (
            {k: case[k] for k in ("pool", "criterion", "rules")}
            != policy["checks"][case["id"]]
            or row["criterion"] != case["criterion"]
            or row["pool"] != case["pool"]
            or [x["rule"] for x in row["checks"]] != case["rules"]
            or any(x["criterion"] != row["criterion"] for x in row["checks"])
        ):
            raise ValueError("Behaviour evidence does not match its declared owner")
        if row.get("infrastructure_error") or any(
            x["status"] not in {"passed", "failed"} for x in row["checks"]
        ):
            raise ValueError("Incomplete behaviour observation")
    rows, essentials = [], {}
    for criterion in policy["criteria"]:
        for pool in ("public", "hidden") if mode == "final" else ("public",):
            checks = [
                x
                for r in outcomes
                if r["pool"] == pool and r["criterion"] == criterion["id"]
                for x in r["checks"]
            ]
            if not checks:
                raise ValueError("Missing criterion evidence")
            fraction = sum(x["status"] == "passed" for x in checks) / len(checks)
            rows.append(
                dict(
                    criterion=criterion["id"],
                    category=criterion["category"],
                    pool=pool,
                    maximum=criterion[pool],
                    points=criterion[pool] * fraction,
                    passed=fraction == 1,
                )
            )
            if pool == "public":
                core = [
                    x
                    for x in checks
                    if x["rule"] in policy["essentials"][criterion["id"]]
                ]
                if not core:
                    raise ValueError("Missing essential capability proof")
                essentials[criterion["id"]] = all(x["status"] == "passed" for x in core)
    cov_public, cov_extra, coverage_eligible = coverage_points(coverage)
    if not detection.get("completed"):
        raise ValueError("Incomplete fixture effectiveness measurement")
    fractions = detection["families"]
    for pool in ("public", "hidden") if mode == "final" else ("public",):
        if set(fractions.get(pool, {})) != FAMILIES or any(
            type(v) not in (int, float) or not math.isfinite(v) or not 0 <= v <= 1
            for v in fractions[pool].values()
        ):
            raise ValueError("Invalid or missing fault-family evidence")
    faults = detection.get("public_faults")
    required = policy["testing_minimum"]["required_scenarios"]
    if not isinstance(faults, dict) or any(
        type(faults.get(fault)) is not bool for fault in required.values()
    ):
        raise ValueError("Missing required-scenario fault evidence")
    scenarios = {name: faults[fault] for name, fault in required.items()}
    testing = coverage_eligible and all(scenarios.values())
    eligible = all(essentials.values()) and testing
    det_public = sum(
        policy["detection"]["public"][f] * v for f, v in fractions["public"].items()
    )
    public = (
        sum(r["points"] for r in rows if r["pool"] == "public")
        + cov_public
        + det_public
    )
    extra = 0
    if mode == "final":
        extra = (
            sum(r["points"] for r in rows if r["pool"] == "hidden")
            + cov_extra
            + sum(
                policy["detection"]["hidden"][f] * v
                for f, v in fractions["hidden"].items()
            )
        )
    grade = public + extra if eligible else min(public + extra, 49)
    public_score = public if eligible else min(public, 49)
    return dict(
        schema_version=1,
        rubric_version=policy["version"],
        mode=mode,
        complete=True,
        raw=rounded(public + extra),
        grade=rounded(grade),
        public_points=rounded(public),
        public_score=rounded(public_score),
        additional_score=rounded(rounded(grade) - rounded(public_score)),
        categories=rows,
        essentials=essentials,
        missing_essentials=[e for e, passed in essentials.items() if not passed],
        testing_minimum_met=bool(testing),
        required_scenarios_detected=scenarios,
        public_minimum_met=eligible
        and all(r["passed"] for r in rows if r["pool"] == "public")
        and cov_public == 5
        and all(v == 1 for v in fractions["public"].values()),
        coverage_points=cov_public + (cov_extra if mode == "final" else 0),
        public_detection_points=rounded(det_public),
        detection_points=rounded(
            det_public
            + (
                sum(
                    policy["detection"]["hidden"][f] * v
                    for f, v in fractions["hidden"].items()
                )
                if mode == "final"
                else 0
            )
        ),
        detection_fractions=fractions,
    )
