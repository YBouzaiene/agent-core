"""Optional pytest child-process adapter; the grader itself need not import pytest."""

import json
import os

import pytest

_counts = {"tests": 0, "assertion_failures": 0, "errors": 0}


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    if outcome.get_result().skipped:
        return
    if call.when == "call":
        _counts["tests"] += 1
        if call.excinfo:
            key = (
                "assertion_failures"
                if isinstance(call.excinfo.value, AssertionError)
                else "errors"
            )
            _counts[key] += 1
    elif call.excinfo:
        _counts["tests"] += 1
        _counts["errors"] += 1


def pytest_sessionfinish(session, exitstatus):
    if exitstatus == 2:  # collection/interruption errors are not meaningful red
        _counts["tests"] += 1
        _counts["errors"] += 1
    with open(os.environ["COURSE_TEST_REPORT"], "a", encoding="utf-8") as stream:
        stream.write(json.dumps({"schema_version": 1, **_counts}) + "\n")
