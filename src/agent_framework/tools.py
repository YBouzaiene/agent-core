"""Tool schemas, validation, workspace containment, execution, and bounding."""

from __future__ import annotations

import ast
import difflib
import json
import os
import re
import stat
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import commands, repository, symbols

MAX_RESULT_CHARACTERS = 12_000
DEFAULT_MAX_SEARCH_RESULTS = 100

RISKY_TOOLS = frozenset({"write_file", "run_command", "apply_patch", "move_path", "remove_path"})


def _schema(name: str, description: str, properties: dict[str, Any], required: list[str]):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "additionalProperties": False,
                "required": required,
                "properties": properties,
            },
        },
    }


TOOL_SCHEMAS: list[dict[str, Any]] = [
    _schema(
        "read_file",
        "Read a text file in the workspace.",
        {
            "path": {"type": "string"},
            "start_line": {"type": "integer"},
            "max_lines": {"type": "integer"},
        },
        ["path"],
    ),
    _schema(
        "list_files",
        "List text files in the workspace, optionally below a directory. "
        "Honours .gitignore and skips .git, dependency and cache directories "
        "and binary files.",
        {"path": {"type": "string"}},
        [],
    ),
    _schema(
        "write_file",
        "Create or overwrite a text file in the workspace.",
        {"path": {"type": "string"}, "content": {"type": "string"}},
        ["path", "content"],
    ),
    _schema(
        "search_text",
        "Search text files line by line. The query is plain text contained in a line, or a "
        "Python regular expression found in a line when regex is true. Results are "
        "{path, line, text} records with 1-based lines, sorted by path; no match gives []. "
        "path limits the search to a file or directory; include is an fnmatch glob matched "
        "against the file name or the workspace path, and a file must satisfy both. "
        "Honours .gitignore and skips .git, dependency and cache directories and binary "
        "files. max_results caps the records (default 100).",
        {
            "query": {"type": "string"},
            "path": {"type": "string"},
            "max_results": {"type": "integer"},
            "regex": {"type": "boolean"},
            "include": {"type": "string"},
        },
        ["query"],
    ),
    _schema(
        "list_symbols",
        "List Python imports, classes, functions and methods (including nested, decorated "
        "and async ones) with inclusive 1-based line_start and line_end. path is a file or "
        "directory (default: the whole workspace). Files that do not parse are reported in "
        "syntax_errors as {path, line, message}; other files are still indexed. Nested names "
        "are qualified, for example Outer.method or outer.inner.",
        {"path": {"type": "string"}},
        [],
    ),
    _schema(
        "view_symbol",
        "Return one Python definition of a file with its source. name may be qualified "
        "(Class.method) or, if unique in the file, a bare name. The source starts at the "
        "first decorator. If the file does not parse, a syntax error is reported and no "
        "range is given.",
        {"path": {"type": "string"}, "name": {"type": "string"}},
        ["path", "name"],
    ),
    _schema(
        "run_command",
        "Run one program without a shell; arguments is the argument list, so punctuation "
        "stays literal. Needs permission. The command runs in the workspace. A nonzero exit "
        "is still a result; a timeout reports timed_out true and exit_code null with the "
        "output so far. purpose is exploratory or verification.",
        {
            "arguments": {"type": "array", "items": {"type": "string"}},
            "timeout": {"type": "number"},
            "purpose": {"type": "string", "enum": ["exploratory", "verification"]},
        },
        ["arguments"],
    ),
    _schema(
        "apply_patch",
        "Replace one exact piece of text in one workspace file. old must occur exactly once "
        "in the file: a missing or repeated old text is rejected without changing the file. "
        "Line numbers shown by read_file are not part of the text to match; copy the text "
        "itself. A .py file whose new text does not parse is rejected. The change is atomic "
        "and keeps every other byte, line ending and the file mode. Needs permission.",
        {
            "path": {"type": "string"},
            "old": {"type": "string"},
            "new": {"type": "string"},
        },
        ["path", "old", "new"],
    ),
    _schema(
        "move_path",
        "Move or rename one workspace file. The source is given in path. "
        "The destination must not exist: "
        "an occupied destination is rejected and nothing changes. Needs permission.",
        {"path": {"type": "string"}, "destination": {"type": "string"}},
        ["path", "destination"],
    ),
    _schema(
        "remove_path",
        "Remove exactly one workspace file. Directories and recursive deletion are "
        "rejected. Needs permission.",
        {"path": {"type": "string"}},
        ["path"],
    ),
    _schema(
        "git_status",
        "Report pending Git changes against HEAD (staged, unstaged and untracked). "
        "Takes no arguments; needs no permission.",
        {},
        [],
    ),
    _schema(
        "git_diff",
        "Show staged and unstaged changes of tracked files against HEAD as a unified diff. "
        "Takes no arguments; needs no permission.",
        {},
        [],
    ),
    _schema(
        "update_plan",
        "Replace the visible plan with the complete ordered list of steps. "
        "Changes no files; needs no permission.",
        {
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["step", "status"],
                    "properties": {
                        "step": {"type": "string"},
                        "status": {
                            "type": "string",
                            "enum": ["pending", "in_progress", "completed"],
                        },
                    },
                },
            }
        },
        ["items"],
    ),
]

_SPECS: dict[str, dict[str, type]] = {
    "read_file": {"path": str, "start_line": int, "max_lines": int},
    "list_files": {"path": str},
    "write_file": {"path": str, "content": str},
    "list_symbols": {"path": str},
    "view_symbol": {"path": str, "name": str},
    "run_command": {"arguments": list, "timeout": float, "purpose": str},
    "apply_patch": {"path": str, "old": str, "new": str},
    "move_path": {"path": str, "source": str, "destination": str},
    "remove_path": {"path": str},
    "git_status": {},
    "git_diff": {},
    "update_plan": {"items": list},
    "search_text": {
        "query": str,
        "path": str,
        "max_results": int,
        "regex": bool,
        "include": str,
    },
}
_REQUIRED: dict[str, tuple[str, ...]] = {
    "read_file": ("path",),
    "list_files": (),
    "write_file": ("path", "content"),
    "search_text": ("query",),
    "list_symbols": (),
    "view_symbol": ("path", "name"),
    "run_command": ("arguments",),
    "apply_patch": ("path", "old", "new"),
    "move_path": ("destination",),
    "remove_path": ("path",),
    "git_status": (),
    "git_diff": (),
    "update_plan": ("items",),
}


class ToolFailure(Exception):
    """A structured tool error: type is one of the public error categories."""

    def __init__(self, error_type: str, message: str) -> None:
        super().__init__(message)
        self.error_type = error_type
        self.message = message


@dataclass(frozen=True)
class ValidCall:
    name: str
    arguments: dict[str, Any]


def is_risky(name: str) -> bool:
    return name in RISKY_TOOLS


def _type_ok(value: Any, expected: type) -> bool:
    if expected is float:
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected is int:
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, expected)


def contained_path(workspace: Path, raw: str) -> Path:
    """Resolve a workspace-relative path or raise invalid_arguments."""

    if "\0" in raw:
        raise ToolFailure("invalid_arguments", "path contains a NUL byte")
    if os.path.isabs(raw) or raw.startswith(("/", "\\")):
        raise ToolFailure("invalid_arguments", "absolute paths are not allowed")
    root = workspace.resolve()
    target = (root / raw).resolve()
    if not target.is_relative_to(root):
        raise ToolFailure("invalid_arguments", "path escapes the workspace")
    return target


def validate(workspace: Path, name: str, raw_arguments: str) -> ValidCall:
    """Validate name, JSON, fields, types and path; raise ToolFailure otherwise."""

    if name not in _SPECS:
        raise ToolFailure("unknown_tool", f"unknown tool: {name}")
    try:
        arguments = json.loads(raw_arguments) if raw_arguments.strip() else {}
    except ValueError as error:
        raise ToolFailure("invalid_arguments", f"arguments are not valid JSON: {error}") from None
    return validate_arguments(workspace, name, arguments)


def validate_arguments(workspace: Path, name: str, arguments: Any) -> ValidCall:
    """Validate already-decoded arguments (also used for modified arguments)."""

    if name not in _SPECS:
        raise ToolFailure("unknown_tool", f"unknown tool: {name}")
    if not isinstance(arguments, dict):
        raise ToolFailure("invalid_arguments", "arguments must be a JSON object")
    spec = _SPECS[name]
    extra = sorted(set(arguments) - set(spec))
    if extra:
        raise ToolFailure("invalid_arguments", f"unexpected arguments: {', '.join(extra)}")
    missing = [key for key in _REQUIRED[name] if key not in arguments]
    if missing:
        raise ToolFailure("invalid_arguments", f"missing arguments: {', '.join(missing)}")
    for key, value in arguments.items():
        if not _type_ok(value, spec[key]):
            raise ToolFailure("invalid_arguments", f"argument {key} must be {spec[key].__name__}")
    if "start_line" in arguments and arguments["start_line"] < 1:
        raise ToolFailure("invalid_arguments", "start_line must be at least 1")
    if "max_lines" in arguments and arguments["max_lines"] < 1:
        raise ToolFailure("invalid_arguments", "max_lines must be positive")
    if name == "search_text":
        _check_search(arguments)
    if name == "run_command":
        _check_command(arguments)
    if name == "apply_patch" and not arguments["old"]:
        raise ToolFailure("invalid_arguments", "old must not be empty")
    if name == "apply_patch" and arguments["old"] == arguments["new"]:
        raise ToolFailure("invalid_arguments", "old and new are identical")
    if name == "move_path":
        if ("path" in arguments) == ("source" in arguments):
            raise ToolFailure(
                "invalid_arguments", "give exactly one of path or source as the source"
            )
        contained_path(workspace, arguments.get("path", arguments.get("source", "")))
        contained_path(workspace, arguments["destination"])
    if name == "update_plan":
        _check_plan(arguments["items"])
    contained_path(workspace, arguments.get("path", "."))
    if name == "apply_patch":
        _plan_patch(workspace, arguments)
    return ValidCall(name, dict(arguments))


def execute(workspace: Path, call: ValidCall) -> Any:
    """Run a validated call; raise ToolFailure('tool_error', ...) on failure."""

    try:
        if call.name == "read_file":
            return _read_file(workspace, call.arguments)
        if call.name == "list_files":
            return _list_files(workspace, call.arguments)
        if call.name == "search_text":
            return _search_text(workspace, call.arguments)
        if call.name == "list_symbols":
            return _list_symbols(workspace, call.arguments)
        if call.name == "view_symbol":
            return _view_symbol(workspace, call.arguments)
        if call.name == "run_command":
            return commands.run(
                workspace, call.arguments["arguments"], call.arguments.get("timeout")
            )
        if call.name == "apply_patch":
            return _apply_patch(workspace, call.arguments)
        if call.name == "move_path":
            return _move_path(workspace, call.arguments)
        if call.name == "remove_path":
            return _remove_path(workspace, call.arguments)
        if call.name == "git_status":
            return _git_status(workspace)
        if call.name == "git_diff":
            return _git_diff(workspace)
        if call.name == "update_plan":
            return {"items": [dict(item) for item in call.arguments["items"]]}
        return _write_file(workspace, call.arguments)
    except ToolFailure:
        raise
    except (OSError, UnicodeError) as error:
        raise ToolFailure("tool_error", f"{type(error).__name__}: {error}") from None


PLAN_STATUSES = ("pending", "in_progress", "completed")


def _check_plan(items: list[Any]) -> None:
    """Each plan item is an object with exactly a step text and a known status."""

    for index, item in enumerate(items):
        if not isinstance(item, dict) or set(item) != {"step", "status"}:
            raise ToolFailure(
                "invalid_arguments", f"items[{index}] must have exactly step and status"
            )
        if not isinstance(item["step"], str) or not item["step"].strip():
            raise ToolFailure("invalid_arguments", f"items[{index}].step must be text")
        if item["status"] not in PLAN_STATUSES:
            raise ToolFailure(
                "invalid_arguments",
                f"items[{index}].status must be one of: {', '.join(PLAN_STATUSES)}",
            )


def _read_file(workspace: Path, arguments: dict[str, Any]) -> dict[str, Any]:
    target = contained_path(workspace, arguments["path"])
    if not target.is_file():
        raise ToolFailure("tool_error", f"not a file: {arguments['path']}")
    text = target.read_text(encoding="utf-8")
    start = arguments.get("start_line", 1)
    limit = arguments.get("max_lines")
    if "start_line" in arguments or limit is not None:
        lines = text.splitlines(keepends=True)
        end = None if limit is None else start - 1 + limit
        text = "".join(lines[start - 1 : end])
    return {"path": arguments["path"], "content": text}


def _list_files(workspace: Path, arguments: dict[str, Any]) -> list[str]:
    raw = arguments.get("path", ".")
    target = contained_path(workspace, raw)
    if not target.is_dir():
        raise ToolFailure("tool_error", f"not a directory: {raw}")
    return sorted(relative for relative, _ in repository.iter_files(workspace, target))


def _check_search(arguments: dict[str, Any]) -> None:
    if not arguments["query"]:
        raise ToolFailure("invalid_arguments", "query must not be empty")
    if arguments.get("max_results", 1) < 1:
        raise ToolFailure("invalid_arguments", "max_results must be positive")
    if arguments.get("regex", False):
        try:
            re.compile(arguments["query"])
        except re.error as error:
            raise ToolFailure("invalid_arguments", f"invalid regular expression: {error}") from None


def _check_command(arguments: dict[str, Any]) -> None:
    argv = arguments["arguments"]
    if not argv or not all(isinstance(item, str) for item in argv):
        raise ToolFailure("invalid_arguments", "arguments must be a non-empty list of strings")
    if not argv[0].strip() or any("\0" in item for item in argv):
        raise ToolFailure("invalid_arguments", "arguments contain an empty program or a NUL byte")
    timeout = arguments.get("timeout")
    if timeout is not None and not 0 < timeout <= commands.MAX_TIMEOUT:
        raise ToolFailure(
            "invalid_arguments", f"timeout must be above 0 and at most {commands.MAX_TIMEOUT:g}"
        )
    if arguments.get("purpose", "exploratory") not in ("exploratory", "verification"):
        raise ToolFailure("invalid_arguments", "purpose must be exploratory or verification")


def _search_text(workspace: Path, arguments: dict[str, Any]) -> list[dict[str, Any]]:
    raw = arguments.get("path", ".")
    target = contained_path(workspace, raw)
    if not target.exists():
        raise ToolFailure("tool_error", f"path not found: {raw}")
    return repository.search_text(
        workspace,
        target,
        arguments["query"],
        max_results=arguments.get("max_results", DEFAULT_MAX_SEARCH_RESULTS),
        regex=arguments.get("regex", False),
        include=arguments.get("include"),
    )


def _list_symbols(workspace: Path, arguments: dict[str, Any]) -> dict[str, Any]:
    raw = arguments.get("path", ".")
    target = contained_path(workspace, raw)
    if not target.exists():
        raise ToolFailure("tool_error", f"path not found: {raw}")
    return symbols.list_symbols(workspace, target)


def _view_symbol(workspace: Path, arguments: dict[str, Any]) -> dict[str, Any]:
    raw = arguments["path"]
    target = contained_path(workspace, raw)
    if not target.is_file():
        raise ToolFailure("tool_error", f"not a file: {raw}")
    try:
        return symbols.view_symbol(workspace, target, arguments["name"])
    except symbols.SymbolProblem as problem:
        raise ToolFailure("tool_error", problem.message) from None


def _write_file(workspace: Path, arguments: dict[str, Any]) -> dict[str, Any]:
    target = contained_path(workspace, arguments["path"])
    if target.is_dir():
        raise ToolFailure("tool_error", f"is a directory: {arguments['path']}")
    data = arguments["content"].encode("utf-8")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_file():
            _replace_bytes_atomically(target, data)
        else:
            with open(target, "wb") as handle:
                handle.write(data)
    except OSError as error:
        raise ToolFailure("tool_error", f"cannot write {arguments['path']}: {error}") from error
    return {"path": arguments["path"]}


def _apply_patch(workspace: Path, arguments: dict[str, Any]) -> dict[str, Any]:
    """Replace one unique piece of text atomically, keeping bytes and mode."""

    raw = arguments["path"]
    target, before, after = _plan_patch(workspace, arguments)
    try:
        _replace_bytes_atomically(target, after.encode("utf-8"))
    except OSError as error:
        raise ToolFailure("tool_error", f"cannot write {raw}: {error}") from error
    return {"path": raw, "replacements": 1, "diff": _unified_diff(raw, before, after)}


def _git(workspace: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    """Run a read-only Git command in the workspace without taking optional locks."""

    environment = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
    try:
        return subprocess.run(
            ["git", "--no-optional-locks", *arguments],
            cwd=workspace,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            env=environment,
            check=False,
        )
    except FileNotFoundError:
        raise ToolFailure("tool_error", "git is not installed") from None


def _git_status(workspace: Path) -> dict[str, Any]:
    done = _git(workspace, "status", "--porcelain=v1", "--untracked-files=all")
    if done.returncode != 0:
        raise ToolFailure("tool_error", done.stderr.strip() or "git status failed")
    entries = [line for line in done.stdout.splitlines() if line]
    return {"dirty": bool(entries), "entries": entries, "exit_code": done.returncode}


def _git_diff(workspace: Path) -> dict[str, Any]:
    done = _git(workspace, "diff", "HEAD", "--no-ext-diff", "--no-color")
    if done.returncode != 0:
        raise ToolFailure("tool_error", done.stderr.strip() or "git diff failed")
    return {"diff": done.stdout, "exit_code": done.returncode}


def _move_path(workspace: Path, arguments: dict[str, Any]) -> dict[str, Any]:
    """Rename one file; refuse an occupied destination."""

    raw = arguments.get("path", arguments.get("source"))
    source = contained_path(workspace, raw)
    destination_raw = arguments["destination"]
    destination = contained_path(workspace, destination_raw)
    if not source.is_file():
        raise ToolFailure("tool_error", f"not a regular file: {raw}")
    if destination.exists() or destination.is_symlink():
        raise ToolFailure("tool_error", f"destination already exists: {destination_raw}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    os.rename(source, destination)
    return {"path": raw, "destination": destination_raw}


def _remove_path(workspace: Path, arguments: dict[str, Any]) -> dict[str, Any]:
    """Remove one regular file; directories are rejected."""

    raw = arguments["path"]
    target = contained_path(workspace, raw)
    if target.is_dir():
        raise ToolFailure("tool_error", f"directories cannot be removed: {raw}")
    if not target.is_file():
        raise ToolFailure("tool_error", f"not a regular file: {raw}")
    target.unlink()
    return {"path": raw}


def _plan_patch(workspace: Path, arguments: dict[str, Any]) -> tuple[Path, str, str]:
    """Check an apply_patch call fully (file, unique anchor, Python syntax) without writing."""

    raw = arguments["path"]
    target = contained_path(workspace, raw)
    if not target.is_file():
        raise ToolFailure("tool_error", f"not a regular file: {raw}")
    before = _decode_patch_target(target.read_bytes(), raw)
    after = _replace_unique(before, arguments["old"], arguments["new"], raw)
    if target.suffix == ".py":
        _reject_unparsable(after, raw)
    return target, before, after


def _replace_unique(before: str, old: str, new: str, raw: str) -> str:
    occurrences = before.count(old)
    if occurrences == 0:
        raise ToolFailure("tool_error", f"old text does not occur in {raw}")
    if occurrences > 1:
        raise ToolFailure("tool_error", f"old text occurs {occurrences} times in {raw}")
    return before.replace(old, new, 1)


def preview(workspace: Path, call: ValidCall) -> str:
    """Unified diff shown before an apply_patch decision; empty when not previewable."""

    if call.name != "apply_patch":
        return ""
    raw = call.arguments["path"]
    try:
        target = contained_path(workspace, raw)
        before = _decode_patch_target(target.read_bytes(), raw)
        after = _replace_unique(before, call.arguments["old"], call.arguments["new"], raw)
    except (ToolFailure, OSError):
        return ""
    diff = _unified_diff(raw, before, after)
    return diff if diff.endswith("\n") else diff + "\n"


def _decode_patch_target(data: bytes, raw: str) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise ToolFailure("tool_error", f"not UTF-8 text: {raw}") from None


def _reject_unparsable(text: str, raw: str) -> None:
    try:
        ast.parse(text)
    except SyntaxError as error:
        raise ToolFailure(
            "tool_error", f"the patched {raw} is not valid Python: line {error.lineno}"
        ) from None


def _replace_bytes_atomically(target: Path, data: bytes) -> None:
    """Write beside the target, then replace it; restore nothing on failure."""

    mode = stat.S_IMODE(target.stat().st_mode)
    handle_descriptor, temporary = tempfile.mkstemp(dir=target.parent, prefix=".patch-")
    try:
        with os.fdopen(handle_descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, target)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _unified_diff(raw: str, before: str, after: str) -> str:
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=raw,
            tofile=raw,
        )
    )


def success_text(result: Any) -> str:
    """Serialise a success observation, bounded to 12,000 characters."""

    text = json.dumps({"ok": True, "result": result}, ensure_ascii=False)
    if len(text) <= MAX_RESULT_CHARACTERS:
        return text
    serialised = json.dumps(result, ensure_ascii=False)
    budget = MAX_RESULT_CHARACTERS
    while True:
        note = f"result truncated to its first {budget} characters"
        excerpt = serialised[:budget]
        text = json.dumps(
            {"ok": True, "truncated": True, "note": note, "result": excerpt},
            ensure_ascii=False,
        )
        if len(text) <= MAX_RESULT_CHARACTERS:
            return text
        budget -= max(1, len(text) - MAX_RESULT_CHARACTERS)


def error_text(error_type: str, message: str) -> str:
    text = json.dumps(
        {"ok": False, "error": {"type": error_type, "message": message}},
        ensure_ascii=False,
    )
    if len(text) <= MAX_RESULT_CHARACTERS:
        return text
    short = message[:200]
    return json.dumps(
        {
            "ok": False,
            "truncated": True,
            "note": "error message truncated",
            "error": {"type": error_type, "message": short},
        },
        ensure_ascii=False,
    )
