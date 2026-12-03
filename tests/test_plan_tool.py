"""update_plan: argument validation and result."""

import json

import pytest

from agent_framework import tools as toolbox

GOOD = [
    {"step": "Read the check", "status": "completed"},
    {"step": "Fix LEVEL", "status": "in_progress"},
]


def validate(tmp_path, arguments):
    return toolbox.validate(tmp_path, "update_plan", json.dumps(arguments))


def test_valid_plan_is_returned_unchanged(tmp_path):
    call = validate(tmp_path, {"items": GOOD})
    assert toolbox.execute(tmp_path, call) == {"items": GOOD}
    assert not toolbox.is_risky("update_plan")


def test_empty_plan_is_valid(tmp_path):
    call = validate(tmp_path, {"items": []})
    assert toolbox.execute(tmp_path, call) == {"items": []}


@pytest.mark.parametrize(
    ("arguments", "fragment"),
    [
        ({}, "missing arguments: items"),
        ({"items": "x"}, "argument items must be list"),
        ({"items": ["x"]}, "items[0] must have exactly step and status"),
        ({"items": [{"step": "a"}]}, "items[0] must have exactly step and status"),
        ({"items": [{"step": "a", "status": "pending", "x": 1}]}, "exactly step and status"),
        ({"items": [{"step": "", "status": "pending"}]}, "items[0].step must be text"),
        ({"items": [{"step": 3, "status": "pending"}]}, "items[0].step must be text"),
        ({"items": [{"step": "a", "status": "done"}]}, "items[0].status must be one of"),
    ],
)
def test_invalid_plans_are_rejected(tmp_path, arguments, fragment):
    with pytest.raises(toolbox.ToolFailure) as caught:
        validate(tmp_path, arguments)
    assert caught.value.error_type == "invalid_arguments"
    assert fragment in str(caught.value)


def test_schema_is_offered_with_status_enum():
    names = [s["function"]["name"] for s in toolbox.TOOL_SCHEMAS]
    assert names.count("update_plan") == 1
    schema = next(s for s in toolbox.TOOL_SCHEMAS if s["function"]["name"] == "update_plan")
    status = schema["function"]["parameters"]["properties"]["items"]["items"]["properties"]
    assert status["status"]["enum"] == ["pending", "in_progress", "completed"]
