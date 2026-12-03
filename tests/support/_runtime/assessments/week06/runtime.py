"""Portable Week 6 probes with explicit success, refusal, and limit outcomes."""

from __future__ import annotations

import re
from assessments.scenario_runtime import load_cases as load_cases
from assessments.scenario_runtime import safe_feedback as safe_feedback
from assessments.scenario_runtime import write, observe
from assessments.scenario_runtime import rule as shared_rule
from .scoring import validate


def completion(observation, case):
    assert not observation["timed_out"], "execution did not terminate"
    if "chat_steps" in case:
        assert observation["exit_code"] == 0 and observation["matched_steps"], (
            "chat did not complete all scripted interactions"
        )
        events = observation["trace"]
        assert (
            events
            and events[-1].get("event") == "session_end"
            and events[-1].get("data", {}).get("status") == "success"
        ), "chat did not end normally"
        assert not any(
            e.get("event") == "session_end"
            and e.get("data", {}).get("status") == "error"
            for e in events
        ), "model/session error"
        return
    expected = case.get("completion", [[0, "success"]])
    actual = [observation["exit_code"], observation["result"].get("status")]
    assert actual in expected, f"expected completion {expected}, observed {actual}"
    if actual[1] is not None:
        events = observation["trace"]
        assert (
            events
            and events[-1].get("event") == "session_end"
            and events[-1].get("data", {}).get("status") == actual[1]
        ), "result and final trace status disagree"


def rule(name, observation, case):
    assert not observation["timed_out"], "execution did not terminate"
    for condition in case["assertions"][name]:
        operation = condition[0]
        if operation == "unique_tool_ids":
            identifiers = [
                e.get("data", {}).get("id")
                for e in observation["trace"]
                if e.get("event") == "tool_call"
                and e.get("data", {}).get("origin") == "model"
            ]
            assert len(identifiers) == condition[1], "unexpected number of tool calls"
            assert all(isinstance(i, str) and i for i in identifiers), "missing tool call id"
            assert len(set(identifiers)) == len(identifiers), "reused tool call id"
        elif operation == "tool_order":
            ids = [
                e.get("data", {}).get("id")
                for e in observation["trace"]
                if e.get("event") == "tool_result"
                and e.get("data", {}).get("origin") == "model"
            ]
            positions = [ids.index(identifier) for identifier in condition[1]]
            assert positions == sorted(positions) and len(set(positions)) == len(
                positions
            ), "tool observations are out of order"
        elif operation == "paired_messages":
            assert observation["requests"], "no provider request"
            for request in observation["requests"]:
                pending = set()
                for message in request["messages"]:
                    if message["role"] == "tool":
                        assert message.get("tool_call_id") in pending, (
                            "orphan tool result"
                        )
                        pending.remove(message["tool_call_id"])
                    else:
                        assert not pending, "tool call missing its result"
                        for call in message.get("tool_calls") or []:
                            assert call["id"] not in pending, "duplicate tool call id"
                            pending.add(call["id"])
                assert not pending, "incomplete tool batch"
        elif operation == "compacted_facts":
            summaries = [
                e.get("data", {}).get("summary", "")
                for e in observation["trace"]
                if e.get("event") == "compaction"
            ]
            assert summaries, "no compaction"
            for fact in condition[1]:
                assert any(fact in s for s in summaries), f"compaction lost {fact}"
                assert any(
                    fact in (m.get("content") or "")
                    for m in observation["requests"][-1]["messages"]
                    if m.get("role") in {"assistant", "user"}
                ), f"next request lost {fact}"
        elif operation == "status_usage_pairs":
            text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", observation["stdout"])
            prompts = re.findall(r'"prompt_tokens":\s*(\d+)', text)
            completions = re.findall(r'"completion_tokens":\s*(\d+)', text)
            assert [
                list(map(int, pair)) for pair in zip(prompts, completions)
            ] == condition[1], "incorrect session usage"
        elif operation == "diff_binding":
            identifier = condition[1]
            payload = observation["payloads"][identifier]
            assert payload["ok"] is True
            assert any(
                e.get("event") == "git_diff_observation"
                and e.get("data", {}).get("id") == identifier
                and e.get("data", {}).get("value") == payload["result"]
                for e in observation["trace"]
            ), "diff observation is missing or disagrees with the result"
        elif operation == "tool_message":
            request = observation["requests"][condition[1]]
            assert any(
                message.get("role") == "tool"
                and condition[2] in (message.get("content") or "")
                for message in request["messages"]
            ), "tool result missing from the follow-up request"
        else:
            shared_rule(
                "assertion", observation, {"assertions": {"assertion": [condition]}}
            )


def collect(command, cases, output, policy):
    validate(policy)
    rows = []
    for case in cases:
        observation, infrastructure, checks = None, None, []
        try:
            observation = observe(command, case, output / case["id"])
            for name in case["rules"]:
                try:
                    completion(observation, case)
                    rule(name, observation, case)
                    status, message = "passed", ""
                except (
                    AssertionError,
                    KeyError,
                    IndexError,
                    TypeError,
                    AttributeError,
                    ValueError,
                ) as error:
                    status, message = (
                        "failed",
                        str(error) or "Required observable fact missing",
                    )
                checks.append(
                    dict(
                        rule=name,
                        criterion=case["criterion"],
                        status=status,
                        message=message,
                    )
                )
        except (OSError, ValueError, RuntimeError) as error:
            infrastructure = f"{type(error).__name__}: {error}"
            checks = [
                dict(
                    rule=r,
                    criterion=case["criterion"],
                    status="error",
                    message=infrastructure,
                )
                for r in case["rules"]
            ]
        row = dict(
            case=case["id"],
            criterion=case["criterion"],
            pool=case["pool"],
            checks=checks,
            infrastructure_error=infrastructure,
        )
        write(output / case["id"] / "outcome.json", {**row, "observation": observation})
        rows.append(row)
    return rows
