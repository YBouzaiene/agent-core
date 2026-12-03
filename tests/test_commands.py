"""run_command: direct execution, results, timeouts and validation."""

import json
import sys

import pytest

from agent_framework import commands, tools

PY = sys.executable


def run(ws, args):
    return tools.execute(ws, tools.validate(ws, "run_command", json.dumps(args)))


def fail(ws, args):
    with pytest.raises(tools.ToolFailure) as caught:
        run(ws, args)
    return caught.value.error_type


def test_run_command_is_risky_and_listed():
    assert tools.is_risky("run_command") and not tools.is_risky("search_text")


def test_nonzero_exit_keeps_streams_and_code(tmp_path):
    code = "import sys; print('OUT'); print('ERR', file=sys.stderr); raise SystemExit(7)"
    result = run(tmp_path, {"arguments": [PY, "-c", code]})
    assert result["stdout"] == "OUT\n" and result["stderr"] == "ERR\n"
    assert result["exit_code"] == 7 and result["timed_out"] is False
    assert result["duration_seconds"] >= 0


def test_arguments_are_literal_and_no_shell_runs(tmp_path):
    code = "import sys; print(sys.argv[1])"
    result = run(tmp_path, {"arguments": [PY, "-c", code, "$(touch escaped.txt)"]})
    assert result["stdout"] == "$(touch escaped.txt)\n" and result["exit_code"] == 0
    assert not (tmp_path / "escaped.txt").exists()
    run(tmp_path, {"arguments": [PY, "-c", code, "a; touch semi.txt"]})
    assert not (tmp_path / "semi.txt").exists()


def test_runs_in_workspace_and_effects_happen(tmp_path):
    run(tmp_path, {"arguments": [PY, "-c", "open('made.txt', 'w').write('hi')"]})
    assert (tmp_path / "made.txt").read_text() == "hi"


def test_timeout_reports_null_exit_and_partial_output(tmp_path):
    code = "import sys,time; print('early', flush=True); time.sleep(5)"
    result = run(tmp_path, {"arguments": [PY, "-c", code], "timeout": 0.5})
    assert result["timed_out"] is True and result["exit_code"] is None
    assert result["stdout"] == "early\n"
    assert result["duration_seconds"] < 4


def test_timeout_without_output(tmp_path):
    result = run(tmp_path, {"arguments": [PY, "-c", "import time; time.sleep(5)"], "timeout": 0.1})
    assert result == {
        "stdout": "",
        "stderr": "",
        "exit_code": None,
        "duration_seconds": result["duration_seconds"],
        "timed_out": True,
    }


def test_text_helper_and_clipping():
    assert commands._text(None) == ""
    assert commands._text(b"a\xffb") == "a\ufffdb"
    assert commands._text("x") == "x"
    assert len(commands._clip("y" * (commands.MAX_STREAM_CHARACTERS + 5))) == (
        commands.MAX_STREAM_CHARACTERS
    )


def test_missing_program_is_a_tool_error(tmp_path):
    assert fail(tmp_path, {"arguments": ["definitely-not-a-program-xyz"]}) == "tool_error"
    assert fail(tmp_path, {"arguments": ["python3 -c pass"]}) == "tool_error"


@pytest.mark.parametrize(
    "args",
    [
        {"arguments": "python3 -c pass"},
        {"arguments": []},
        {"arguments": [1]},
        {"arguments": [""]},
        {"arguments": ["a\0b"]},
        {"arguments": ["x"], "timeout": True},
        {"arguments": ["x"], "timeout": 0},
        {"arguments": ["x"], "timeout": -1},
        {"arguments": ["x"], "timeout": 601},
        {"arguments": ["x"], "purpose": "other"},
        {"arguments": ["x"], "extra": 1},
        {},
    ],
)
def test_invalid_command_arguments_are_rejected_before_running(tmp_path, args):
    assert fail(tmp_path, args) == "invalid_arguments"


def test_valid_numeric_timeout_and_purpose_accepted(tmp_path):
    for extra in ({"timeout": 5}, {"timeout": 0.5}, {"purpose": "verification"}):
        result = run(tmp_path, {"arguments": [PY, "-c", "pass"], **extra})
        assert result["exit_code"] == 0


def test_large_output_is_truncated_in_the_observation(tmp_path):
    result = run(tmp_path, {"arguments": [PY, "-c", "print('z' * 50000)"]})
    text = tools.success_text(result)
    assert len(text) <= tools.MAX_RESULT_CHARACTERS
    body = json.loads(text)
    assert body["ok"] is True and body["truncated"] is True and body["note"]
