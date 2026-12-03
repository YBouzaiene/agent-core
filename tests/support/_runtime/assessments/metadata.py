"""Validated metadata for benchmark task execution and reporting."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

TASK_ID = re.compile(r"^w(?:0[1-6]|phase2)-[a-z0-9]+(?:-[a-z0-9]+)*-\d{2}$")
CAPABILITY_ID = re.compile(r"^W[1-6]\.\d+$")
SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


@dataclass(frozen=True)
class TaskMetadata:
    """Public metadata controlling one black-box benchmark run."""

    task_id: str
    week: int | Literal["phase2"]
    capability: str
    capabilities: tuple[str, ...]
    difficulty: Literal["intro", "standard", "stretch"]
    visibility: Literal["released", "hidden"]
    timeout_seconds: float
    mode: Literal["chat", "review", "repair", "tdd"] = "chat"
    permission_mode: Literal["allow", "deny"] = "allow"
    expected_exit_code: int = 0
    max_iterations: int | None = None
    generator: dict[str, Any] | None = None
    scenario: str = "default"
    execution: dict[str, Any] = field(default_factory=dict)
    use_pool_harness: bool = True
    report_check: str | None = None


def load_metadata(task_id: str, path: Path) -> TaskMetadata:
    """Load and validate one task's metadata object."""

    raw = _load_json(path)
    if not TASK_ID.fullmatch(task_id):
        raise ValueError(f"invalid task id: {task_id}")
    required = {
        "week",
        "capability",
        "capabilities",
        "difficulty",
        "visibility",
        "timeout_seconds",
    }
    missing = sorted(required - raw.keys())
    if missing:
        raise ValueError(f"{task_id}: metadata missing {', '.join(missing)}")
    week = _week(task_id, raw["week"])
    capabilities = _capabilities(task_id, week, raw["capabilities"])
    return TaskMetadata(
        task_id=task_id,
        week=week,
        capability=_slug(task_id, raw, "capability"),
        capabilities=capabilities,
        difficulty=_choice(
            task_id, raw, "difficulty", {"intro", "standard", "stretch"}
        ),
        visibility=_choice(task_id, raw, "visibility", {"released", "hidden"}),
        timeout_seconds=_positive_number(task_id, raw, "timeout_seconds"),
        mode=_choice(task_id, raw, "mode", {"chat", "review", "repair", "tdd"}, "chat"),
        permission_mode=_choice(
            task_id, raw, "permission_mode", {"allow", "deny"}, "allow"
        ),
        expected_exit_code=_integer(task_id, raw, "expected_exit_code", 0),
        max_iterations=_optional_positive_int(task_id, raw, "max_iterations"),
        generator=_generator(task_id, raw.get("generator")),
        scenario=_scenario(task_id, raw.get("scenario", "default")),
        execution=_execution(raw.get("execution", {})),
        use_pool_harness=_boolean(raw, "use_pool_harness", True),
        report_check=_report_check(raw.get("report_check")),
    )


def _week(task_id: str, value: object) -> int | Literal["phase2"]:
    if value == "phase2":
        expected = "phase2"
        week: int | Literal["phase2"] = "phase2"
    elif isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 6:
        expected = f"0{value}"
        week = value
    else:
        raise ValueError(f"{task_id}: week must be 1-6 or phase2")
    if not task_id.startswith(f"w{expected}-"):
        raise ValueError(f"{task_id}: id does not match metadata week")
    return week


def _capabilities(
    task_id: str,
    week: int | Literal["phase2"],
    value: object,
) -> tuple[str, ...]:
    if (
        not isinstance(value, list)
        or not value
        or any(not isinstance(item, str) or not item for item in value)
    ):
        raise ValueError(f"{task_id}: capabilities must be a non-empty list")
    if week != "phase2" and any(not CAPABILITY_ID.fullmatch(item) for item in value):
        raise ValueError(f"{task_id}: invalid phase-1 capability id")
    return tuple(value)


def _choice(
    task_id: str,
    raw: dict[str, Any],
    key: str,
    allowed: set[str],
    default: str | None = None,
) -> Any:
    value = raw.get(key, default)
    if value in allowed:
        return value
    raise ValueError(f"{task_id}: invalid {key}: {value!r}")


def _positive_number(task_id: str, raw: dict[str, Any], key: str) -> float:
    value = raw[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ValueError(f"{task_id}: {key} must be positive")
    return float(value)


def _integer(task_id: str, raw: dict[str, Any], key: str, default: int) -> int:
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{task_id}: {key} must be an integer")
    return value


def _slug(task_id: str, raw: dict[str, Any], key: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not SLUG.fullmatch(value):
        raise ValueError(f"{task_id}: {key} must be a lowercase slug")
    return value


def _generator(task_id: str, value: object) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError(f"{task_id}: generator must be an object")
    if not isinstance(value.get("module"), str) or "seed" not in value:
        raise ValueError(f"{task_id}: generator requires module and seed")
    return value


def _scenario(task_id: str, value: object) -> str:
    if not isinstance(value, str) or not SLUG.fullmatch(value):
        raise ValueError(f"{task_id}: scenario must be a lowercase slug")
    return value


def _optional_positive_int(task_id: str, raw: dict[str, Any], key: str) -> int | None:
    value = raw.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{task_id}: {key} must be a positive integer")
    return value


def _boolean(raw: dict, key: str, default: bool) -> bool:
    value = raw.get(key, default)
    if type(value) is not bool:
        raise ValueError(f"{key} must be boolean")
    return value


def _report_check(value: object) -> str | None:
    if value is not None and (not isinstance(value, str) or not value):
        raise ValueError("report_check must be nonempty text")
    return value


def _execution(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("execution must be an object")
    if value.keys() - {"entrypoint", "provider", "input", "arguments", "environment"}:
        raise ValueError("unknown execution settings")
    if value.get("entrypoint", "run") not in {"run", "chat"}:
        raise ValueError("execution.entrypoint must be run or chat")
    if value.get("provider", "fake") not in {"fake", "http"}:
        raise ValueError("execution.provider must be fake or http")
    for key in ("input", "arguments"):
        if key in value and (
            not isinstance(value[key], list)
            or any(not isinstance(item, str) for item in value[key])
        ):
            raise ValueError(f"execution.{key} must be a list of strings")
    environment = value.get("environment", {})
    if not isinstance(environment, dict) or any(
        not isinstance(key, str)
        or not key.startswith(("AGENT_", "OPENAI_"))
        or (item is not None and not isinstance(item, str))
        for key, item in environment.items()
    ):
        raise ValueError("execution.environment requires agent/model strings or null")
    return dict(value)


def _load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot load {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"metadata must be a JSON object: {path}")
    return value
