"""Checks over stable JSONL event names and workflow ordering."""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

from assessments.harness import CheckResult, failed, passed


def ordered_events(
    trace: Iterable[dict[str, Any]],
    required: list[str] | tuple[str, ...],
    *,
    name: str = "ordered_events",
    capability: str | None = None,
) -> CheckResult:
    """Check that event names occur as an ordered subsequence."""

    events = [event.get("event") for event in trace]
    position = 0
    missing = []
    for required_name in required:
        try:
            position = events.index(required_name, position) + 1
        except ValueError:
            missing.append(required_name)
    if not missing:
        return passed(name, capability)
    return failed(
        name, f"missing or unordered events {missing}; observed {events}", capability
    )


def event_count(
    trace: Iterable[dict[str, Any]],
    event_name: str,
    expected: int,
    *,
    name: str | None = None,
    capability: str | None = None,
) -> CheckResult:
    """Check an exact count for a stable event name."""

    actual = sum(event.get("event") == event_name for event in trace)
    check_name = name or f"{event_name}_count"
    if actual == expected:
        return passed(check_name, capability)
    return failed(check_name, f"expected {expected}, observed {actual}", capability)


def state_transitions(
    trace: Iterable[dict[str, Any]],
    mode: str,
) -> list[tuple[str, str]]:
    """Return public from/to pairs for one mode's transition events."""

    transitions = []
    for event in trace:
        data = event.get("data", {})
        if event.get("event") != "state_transition" or not isinstance(data, dict):
            continue
        if (
            data.get("mode") == mode
            and isinstance(data.get("from"), str)
            and isinstance(data.get("to"), str)
        ):
            transitions.append((data["from"], data["to"]))
    return transitions


def tool_calls(
    trace: Iterable[dict[str, Any]],
) -> dict[str, tuple[str, dict[str, Any]]]:
    """Return tool-call names and decoded arguments keyed by call id."""

    calls = {}
    for event in trace:
        if event.get("event") != "tool_call":
            continue
        data = event["data"]
        calls[data["id"]] = (data["name"], json.loads(data["arguments"]))
    return calls


def successful_tool_results(trace: Iterable[dict[str, Any]]) -> set[str]:
    """Return call ids whose traced tool result succeeded."""

    return {
        event["data"].get("id")
        for event in trace
        if event.get("event") == "tool_result" and event["data"].get("ok")
    }


def event_precedes(
    trace: Iterable[dict[str, Any]],
    before: str,
    after: str,
    call_id: str,
) -> bool:
    """Return whether two events for one call occur in the required order."""

    positions = {
        event_name: index
        for index, event in enumerate(trace)
        if (event_name := event.get("event")) in {before, after}
        and event.get("data", {}).get("id") == call_id
    }
    return (
        before in positions
        and after in positions
        and positions[before] < positions[after]
    )
