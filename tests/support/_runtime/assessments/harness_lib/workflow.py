"""Observed tool evidence, independent of a student's controller class/state names."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

FILE_EDITS = frozenset({"write_file", "apply_patch", "move_path", "remove_path"})
# Exit statuses that cannot show a failing test: success, a pytest usage error
# (4), no tests collected (5), and command not found (127). Timeouts and
# signals (negative statuses) already have no ``exit_code``. Exit 2 stays red: a
# collection error from a not-yet-defined name is a legitimate first failure.
NOT_RED = frozenset({None, 0, 4, 5, 127})


def _decoded_object(value: Any) -> dict[str, Any] | None:
    """Decode one required JSON object without treating malformed data as empty."""

    if not isinstance(value, str):
        return None
    try:
        value = json.loads(value)
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


@dataclass(frozen=True)
class Observation:
    """A proposed call paired with a subsequent successful execution result."""

    call_id: str
    name: str
    arguments: dict[str, Any]
    value: Any
    position: int

    @property
    def command(self) -> tuple[str, ...] | None:
        arguments = self.arguments.get("arguments")
        if (
            self.name != "run_command"
            or not isinstance(arguments, list)
            or not arguments
        ):
            return None
        if not all(isinstance(argument, str) for argument in arguments):
            return None
        return tuple(arguments)

    @property
    def exit_code(self) -> int | None:
        if not isinstance(self.value, dict) or self.value.get("timed_out"):
            return None
        code = self.value.get("exit_code")
        return code if type(code) is int and code >= 0 else None

    @property
    def verification(self) -> bool:
        return (
            self.command is not None and self.arguments.get("purpose") == "verification"
        )

    @property
    def file_edit(self) -> bool:
        return self.name in FILE_EDITS

    @property
    def test_edit(self) -> bool:
        fields = ("path", "destination") if self.name == "move_path" else ("path",)
        return self.file_edit and all(
            is_test_path(self.arguments.get(field, "")) for field in fields
        )


def is_test_path(value: Any) -> bool:
    path = PurePosixPath(str(value).replace("\\", "/"))
    return (
        str(path) == "test-command.json"
        or "tests" in path.parts
        or path.name.startswith("test_")
        or path.name.endswith("_test.py")
    )


def observations(trace: Iterable[dict[str, Any]]) -> list[Observation]:
    """Ignore denied, unmatched, malformed, and unsuccessful tool executions."""

    pending: dict[str, dict[str, Any]] = {}
    seen_call_ids: set[str] = set()
    invalid_call_ids: set[str] = set()
    observed = []
    for position, event in enumerate(trace):
        data = event.get("data", {})
        if not isinstance(data, dict):
            continue
        call_id = data.get("id")
        if not isinstance(call_id, str):
            continue
        if event.get("event") == "tool_call":
            if call_id in seen_call_ids:
                invalid_call_ids.add(call_id)
                pending.pop(call_id, None)
                continue
            seen_call_ids.add(call_id)
            pending[call_id] = data
        elif event.get("event") == "tool_result":
            call = pending.pop(call_id, None)
            if (
                call is None
                or call_id in invalid_call_ids
                or data.get("ok") is not True
            ):
                continue
            payload = _decoded_object(data.get("content"))
            if payload is None or payload.get("ok") is not True:
                continue
            arguments = data.get("arguments")
            if not isinstance(arguments, dict):
                arguments = _decoded_object(call.get("arguments"))
            if arguments is None:
                continue
            observed.append(
                Observation(
                    call_id,
                    str(call.get("name", "")),
                    arguments,
                    payload.get("result"),
                    position,
                )
            )
    # A duplicate ID can be discovered after its first result was consumed.
    # Remove that earlier observation as well; the complete ID is malformed.
    return [item for item in observed if item.call_id not in invalid_call_ids]


def red_green_pairs(calls: list[Observation]) -> list[tuple[Observation, Observation]]:
    """Pair test-edit/red/implementation/green cycles using the exact same check.

    A cycle may use a different check from an earlier cycle. Repeated failed
    attempts within one cycle do not count as independently added test cases.
    An existing focused failing check may supply the first cycle's red without
    a test edit; every later cycle starts with its own test edit.
    """

    pairs = []
    cursor = -1
    for red in calls:
        if red.position <= cursor or not red.verification or red.exit_code in NOT_RED:
            continue
        if cursor != -1 and not any(
            call.test_edit and cursor < call.position < red.position for call in calls
        ):
            continue
        for green in calls:
            if (
                green.position <= red.position
                or not green.verification
                or green.exit_code != 0
            ):
                continue
            if green.command != red.command:
                continue
            # Correcting or replacing a test invalidates its earlier red. A
            # syntax error from the old test must not pair with a later green
            # after a different acceptance test and implementation were added.
            if any(
                call.test_edit and red.position < call.position < green.position
                for call in calls
            ):
                continue
            if any(
                call.file_edit
                and not call.test_edit
                and red.position < call.position < green.position
                for call in calls
            ):
                pairs.append((red, green))
                cursor = green.position
                break
    return pairs


def _normal_path(value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    path = PurePosixPath(value.replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts:
        return None
    return path.as_posix()


def replayed_files(
    calls: list[Observation],
    base: Path | None,
    position: int,
    *,
    trace: Iterable[dict[str, Any]] = (),
) -> dict[str, str | None] | None:
    """Reconstruct the files touched by tool edits before ``position``.

    Successful ``write_file``, ``apply_patch``, ``move_path`` and
    ``remove_path`` observations are replayed in order over ``base`` (the
    task's starting fixture). A path maps to its content, or ``None`` when it
    does not exist. ``None`` is returned when the replay is not reliable: no
    base, an undo before ``position``, an unreadable base file, or an edit
    whose effect cannot be derived from its recorded arguments (for example
    an ``apply_patch`` anchor that does not occur exactly once).
    """

    if base is None or not base.is_dir():
        return None
    if any(
        index < position and event.get("event") == "undo"
        for index, event in enumerate(trace)
    ):
        return None
    files: dict[str, str | None] = {}

    def current(path: str) -> str | None:
        if path not in files:
            source = base / path
            try:
                files[path] = (
                    source.read_text(encoding="utf-8") if source.is_file() else None
                )
            except (OSError, UnicodeDecodeError):
                raise ValueError(path) from None
        return files[path]

    try:
        for call in calls:
            if call.position >= position or not call.file_edit:
                continue
            arguments = call.arguments
            if call.name == "move_path":
                source = _normal_path(arguments.get("path", arguments.get("source")))
                destination = _normal_path(arguments.get("destination"))
                if source is None or destination is None:
                    return None
                content = current(source)
                if content is None or current(destination) is not None:
                    return None
                files[destination], files[source] = content, None
                continue
            path = _normal_path(arguments.get("path"))
            if path is None:
                return None
            if call.name == "remove_path":
                if current(path) is None:
                    return None
                files[path] = None
            elif call.name == "write_file":
                content = arguments.get("content")
                if not isinstance(content, str):
                    return None
                files[path] = content
            else:
                old, new = arguments.get("old"), arguments.get("new")
                content = current(path)
                if (
                    not isinstance(old, str)
                    or not isinstance(new, str)
                    or not old
                    or content is None
                    or content.count(old) != 1
                ):
                    return None
                files[path] = content.replace(old, new, 1)
    except ValueError:
        return None
    return files


def exact_revert_pairs(edits: list[Observation]) -> bool:
    """Whether patch edits cancel out as exact inverse pairs on each path.

    Used when file contents cannot be replayed: ``apply_patch(old=a, new=b)``
    is cancelled only by a later ``apply_patch(old=b, new=a)`` on the same
    path, nested like parentheses. Any other kind of edit is not evidence of
    a revert.
    """

    stacks: dict[str, list[tuple[str, str]]] = {}
    for call in edits:
        if call.name != "apply_patch":
            return False
        path = _normal_path(call.arguments.get("path"))
        old, new = call.arguments.get("old"), call.arguments.get("new")
        if path is None or not isinstance(old, str) or not isinstance(new, str):
            return False
        stack = stacks.setdefault(path, [])
        if stack and stack[-1] == (new, old):
            stack.pop()
        else:
            stack.append((old, new))
    return bool(edits) and not any(stacks.values())
