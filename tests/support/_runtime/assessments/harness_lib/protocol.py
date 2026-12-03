"""Checks for the public OpenAI-compatible conversation contract.

These helpers inspect captured HTTP request bodies, not a fake client's private
state. They intentionally report issues instead of raising so a weekly check
can include a useful diagnostic while still composing with ``CheckResult``.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ProtocolReport:
    """Validation outcome for one or more captured chat-completion requests."""

    issues: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        """Whether no protocol violations were found."""

        return not self.issues

    def describe(self) -> str:
        """Return a compact diagnostic suitable for a failed harness check."""

        return "; ".join(self.issues) if self.issues else "ok"


def validate_requests(
    requests: Iterable[dict[str, Any]],
    *,
    require_history: bool = True,
    require_tools: bool = False,
    allow_invalid_arguments: bool = False,
) -> ProtocolReport:
    """Validate shape, role sequencing, call pairing, and history retention."""

    captured = list(requests)
    issues: list[str] = []
    previous: list[dict[str, Any]] | None = None
    for index, request in enumerate(captured):
        prefix = f"request {index}"
        if not isinstance(request, dict):
            issues.append(f"{prefix} is not an object")
            continue
        if not isinstance(request.get("model"), str) or not request["model"]:
            issues.append(f"{prefix} has no model")
        messages = request.get("messages")
        if not isinstance(messages, list):
            issues.append(f"{prefix} messages is not a list")
            continue
        if require_tools and not isinstance(request.get("tools"), list):
            issues.append(f"{prefix} has no tools array")
        issues.extend(_message_issues(messages, prefix, allow_invalid_arguments))
        history = [
            message
            for message in messages
            if isinstance(message, dict)
            and message.get("role") in {"user", "assistant", "tool"}
        ]
        if (
            require_history
            and previous is not None
            and history[: len(previous)] != previous
        ):
            issues.append(f"{prefix} does not retain the prior message history")
        previous = history
    return ProtocolReport(tuple(issues))


def validate_tool_schemas(
    requests: Iterable[dict[str, Any]],
    *,
    required_names: Iterable[str] = (),
) -> ProtocolReport:
    """Validate self-contained function schemas carried by captured requests."""

    required = set(required_names)
    seen: set[str] = set()
    issues: list[str] = []
    for request_index, request in enumerate(requests):
        tools = request.get("tools", []) if isinstance(request, dict) else []
        if not isinstance(tools, list):
            issues.append(f"request {request_index} tools is not a list")
            continue
        for tool_index, tool in enumerate(tools):
            prefix = f"request {request_index} tool {tool_index}"
            if not isinstance(tool, dict) or tool.get("type") != "function":
                issues.append(f"{prefix} is not a function tool")
                continue
            function = tool.get("function")
            if not isinstance(function, dict) or not isinstance(
                function.get("name"), str
            ):
                issues.append(f"{prefix} has no function name")
                continue
            name = function["name"]
            seen.add(name)
            parameters = function.get("parameters")
            if not isinstance(parameters, dict) or parameters.get("type") != "object":
                issues.append(f"{prefix} parameters are not an object schema")
            elif _contains_ref(parameters):
                issues.append(f"{prefix} parameters contain an unresolved reference")
            elif not isinstance(parameters.get("properties", {}), dict):
                issues.append(f"{prefix} properties are not an object")
            elif not isinstance(parameters.get("required", []), list):
                issues.append(f"{prefix} required is not a list")
    missing = sorted(required - seen)
    if missing:
        issues.append(f"required tools missing from requests: {missing}")
    return ProtocolReport(tuple(issues))


def message_contents(
    requests: Iterable[dict[str, Any]],
    *,
    role: str,
) -> list[str]:
    """Return text content for messages of ``role`` in captured requests."""

    contents: list[str] = []
    for request in requests:
        messages = request.get("messages", []) if isinstance(request, dict) else []
        for message in messages:
            if isinstance(message, dict) and message.get("role") == role:
                content = message.get("content")
                if isinstance(content, str):
                    contents.append(content)
    return contents


def _message_issues(
    messages: list[Any], prefix: str, allow_invalid_arguments: bool = False
) -> list[str]:
    issues: list[str] = []
    outstanding: dict[str, str] = {}
    previous_role: str | None = None
    for message_index, message in enumerate(messages):
        label = f"{prefix} message {message_index}"
        if not isinstance(message, dict):
            issues.append(f"{label} is not an object")
            continue
        role = message.get("role")
        if role not in {"system", "user", "assistant", "tool"}:
            issues.append(f"{label} has invalid role {role!r}")
            continue
        if role == "assistant":
            if outstanding:
                issues.append(f"{label} starts before prior tool calls are paired")
            calls = message.get("tool_calls", [])
            if calls is None:
                calls = []
            if not isinstance(calls, list):
                issues.append(f"{label} tool_calls is not a list")
                continue
            for call in calls:
                call_id, call_issues = _call_identity(call, allow_invalid_arguments)
                issues.extend(f"{label} {issue}" for issue in call_issues)
                name = (
                    call.get("function", {}).get("name")
                    if isinstance(call, dict) and isinstance(call.get("function"), dict)
                    else None
                )
                if call_id is None or name is None or call_issues:
                    continue
                if call_id in outstanding:
                    issues.append(f"{label} repeats tool call id {call_id!r}")
                else:
                    outstanding[call_id] = name
        elif role == "tool":
            if previous_role not in {"assistant", "tool"}:
                issues.append(f"{label} is not adjacent to its assistant tool call")
            call_id = message.get("tool_call_id")
            if not isinstance(call_id, str) or call_id not in outstanding:
                issues.append(f"{label} is not paired with a preceding assistant call")
            else:
                outstanding.pop(call_id)
        previous_role = role
    if outstanding:
        issues.append(f"{prefix} has unpaired tool calls: {sorted(outstanding)}")
    return issues


def _call_identity(
    call: Any, allow_invalid_arguments: bool = False
) -> tuple[str | None, list[str]]:
    issues: list[str] = []
    if not isinstance(call, dict):
        return None, ["has a non-object tool call"]
    if call.get("type") != "function":
        issues.append("tool call type is not function")
    function = call.get("function")
    if not isinstance(function, dict):
        return None, [*issues, "has no function object"]
    call_id = call.get("id")
    name = function.get("name")
    if not isinstance(call_id, str) or not call_id:
        issues.append("tool call id is empty or not a string")
        call_id = None
    if not isinstance(name, str) or not name:
        issues.append("tool call function name is empty or not a string")
    arguments = function.get("arguments")
    if not isinstance(arguments, str) or not arguments:
        issues.append("tool call arguments are empty or not a string")
    elif not allow_invalid_arguments:
        try:
            decoded = json.loads(arguments)
        except (json.JSONDecodeError, TypeError):
            issues.append("tool call arguments are not valid JSON")
        else:
            if not isinstance(decoded, dict):
                issues.append("tool call arguments are not a JSON object")
    return call_id, issues


def _contains_ref(value: Any) -> bool:
    """Return whether a schema contains a reference that was not expanded."""

    if isinstance(value, dict):
        return "$ref" in value or any(_contains_ref(item) for item in value.values())
    if isinstance(value, list):
        return any(_contains_ref(item) for item in value)
    return False
