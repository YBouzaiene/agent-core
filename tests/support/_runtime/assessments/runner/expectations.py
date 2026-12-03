"""Declarative observations over the shared runner's collected evidence."""

import json
import math
import stat
import subprocess
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from assessments.harness import failed, passed
from assessments.runner.contracts import STATUSES, public_evidence


def json_objects(text):
    """Find /status objects even with prompts and pretty-printed JSON."""
    decoder = json.JSONDecoder()
    for position, character in enumerate(text):
        if character == "{":
            try:
                value, _ = decoder.raw_decode(text[position:])
            except ValueError:
                continue
            if (
                isinstance(value, dict)
                and {"workspace", "model", "prompt_tokens", "completion_tokens"}
                <= value.keys()
            ):
                yield value


def validate_trace(events):
    assert events, "trace must contain a session"
    assert events[0]["event"] == "session_start", "session_start must be first"
    assert events[-1]["event"] == "session_end", "session_end must be last"
    identity = events[0]["session_id"]
    assert isinstance(identity, str) and identity, "session_id must be nonempty"
    times = []
    for event in events:
        assert type(event["schema_version"]) is int and event["schema_version"] == 1, (
            "trace schema_version must be 1"
        )
        assert event["session_id"] == identity, "session identity changed"
        assert isinstance(event["data"], dict), "event data must be an object"
        timestamp = datetime.fromisoformat(event["ts"].replace("Z", "+00:00"))
        assert timestamp.tzinfo, "timestamp must include its timezone"
        times.append(timestamp)
    assert times == sorted(times), "trace timestamps are out of order"
    assert sum(x["event"] == "session_start" for x in events) == 1, (
        "extra session_start"
    )
    assert sum(x["event"] == "session_end" for x in events) == 1, "extra session_end"
    phase = "ready"
    for event in events:
        data = event["data"]
        name = event["event"]
        transitions = {
            "user_turn": ("ready", "context"),
            "context_assembled": ("context", "request"),
            "llm_request": ("request", "response"),
            "llm_response": ("response", "ready"),
        }
        if name in transitions:
            before, after = transitions[name]
            assert phase == before, f"{name} appeared before its required predecessor"
            phase = after
        elif name == "error":
            assert phase in {"ready", "response"}, "error before a model request"
            assert isinstance(data.get("message"), str) and data["message"], (
                "error message"
            )
            phase = "ready"
        elif name in {"task_result", "session_end"}:
            assert phase == "ready", "session/result closed an unfinished turn"
        if event["event"] == "context_assembled":
            required = ["system_policy", "course_policy", "workspace", "user_task"]
            assert [
                x["name"] for x in data["layers"] if x["name"] in required
            ] == required, "context layer order"
            assert all(
                type(x["tokens"]) is int and x["tokens"] > 0 for x in data["layers"]
            ), "layer token estimates"
            assert all(
                type(data[x]) is int and data[x] >= 0
                for x in ("message_count", "history_messages")
            ), "context message counts"
        elif event["event"] == "llm_request":
            # Week 1 agents expose no tools; later agents rerun these tasks as
            # regressions with their tools present, so only the type is fixed.
            assert type(data["tool_count"]) is int and data["tool_count"] >= 0, (
                "tool_count must be a nonnegative integer"
            )
        elif event["event"] == "llm_response":
            assert isinstance(data["content"], str), "response content"
            assert data["tool_calls"] == [], "Week 1 responses have no tool calls"
            validate_usage(data["usage"])


def validate_usage(value):
    assert isinstance(value, dict), "usage must be an object"
    assert all(
        type(value.get(k)) is int and value[k] >= 0
        for k in ("prompt_tokens", "completion_tokens")
    ), "usage counters must be nonnegative integers"


def check_observations(
    case, completed, result, events, requests, workspace, trace_path, prompt_path
):
    expected = case["expect"]
    assert completed.returncode == expected["exit_code"], (
        f"exit code {completed.returncode}, expected {expected['exit_code']}"
    )
    output = completed.stdout + completed.stderr
    assert "Traceback (most recent call last)" not in output, (
        "expected errors must not expose a traceback"
    )
    if expected.get("no_session"):
        assert result is None and not trace_path.exists(), (
            "invalid startup wrote a result/trace"
        )
        assert output.strip(), "invalid startup needs a readable error"
        return
    validate_trace(events)
    assert events[0]["data"]["mode"] == case["mode"], "session mode differs"

    def data(name):
        return [event["data"] for event in events if event["event"] == name]

    turns = data("user_turn")
    assert [x["text"] for x in turns] == expected["user_turns"], (
        "ordinary user turns changed or commands reached the model"
    )
    responses = data("llm_response")
    assert [x["content"] for x in responses] == expected["response_texts"], (
        "response text/order differs"
    )
    assert [x["usage"] for x in responses] == expected["response_usage"], (
        "response usage differs"
    )
    contexts = data("context_assembled")
    assert [x["history_messages"] for x in contexts] == expected["history_messages"], (
        "history counts differ"
    )
    assert len(data("llm_request")) == len(turns), (
        "each ordinary turn makes one request"
    )
    assert [x["message_count"] for x in data("llm_request")] == [
        x["message_count"] for x in contexts
    ], "request/context counts disagree"
    if "session_status" in expected:
        assert data("session_end")[0]["status"] == expected["session_status"], (
            "session status differs"
        )
    if case["mode"] == "run":
        assert result is not None, "run did not write result.json"
        assert isinstance(result["answer"], str), "result answer must be a string"
        assert (
            type(result["schema_version"]) is int
            and result["schema_version"] == 1
            and type(result["iterations"]) is int
            and result["iterations"] == 1
        ), "result version/iterations"
        assert result["artifacts"] == [], "Week 1 has no extra artifacts"
        assert (workspace / result["task"]).resolve() == prompt_path.resolve(), (
            "result task path"
        )
        reported_trace = Path(result["trace_path"])
        assert (workspace / reported_trace).resolve() == trace_path, "result trace path"
        assert (
            type(result["duration_seconds"]) in (int, float)
            and math.isfinite(result["duration_seconds"])
            and result["duration_seconds"] >= 0
        ), "result duration"
        validate_usage(result["usage"])
        for key, value in expected["result"].items():
            assert result[key] == value, f"result {key} differs: {result[key]!r}"
        assert data("task_result"), "missing task_result event"
        assert len(data("task_result")) == 1, "extra task_result event"
        assert all(
            data("task_result")[0][key] == result[key] for key in ("status", "answer")
        ), "task_result status/answer disagree"
        assert all(
            value == result[key] for key, value in data("task_result")[0].items()
        ), "trace/result disagree"
        assert events.index(
            next(x for x in events if x["event"] == "task_result")
        ) > events.index(next(x for x in events if x["event"] == "llm_request")), (
            "task_result precedes model activity"
        )
    else:
        assert result is None and not data("task_result"), "chat wrote a task result"
        statuses = list(json_objects(completed.stdout))
        assert [
            {k: row[k] for k in ("prompt_tokens", "completion_tokens")}
            for row in statuses
        ] == expected.get("status_usage", []), "status usage differs"
        assert all(Path(row["workspace"]).resolve() == workspace for row in statuses), (
            "status workspace differs"
        )
    for marker in expected.get("stdout_contains", []):
        assert marker.replace("@trace", str(trace_path)) in completed.stdout, (
            f"missing output {marker!r}"
        )
    if case.get("provider", "fake") == "http":
        assert len(requests) == len(expected["request_history"]), (
            "HTTP request count differs"
        )
        for observed, conversation, context in zip(
            requests, expected["request_history"], contexts, strict=True
        ):
            body = observed["body"]
            assert context["message_count"] == len(body["messages"]), (
                "trace count differs from actual HTTP messages"
            )
            assert observed["path"] == "/v1/chat/completions", "HTTP route differs"
            assert observed["authorization"] == "Bearer fixture-key", (
                "HTTP credentials not applied"
            )
            assert body["model"] == "fixture-model", "configured HTTP model not used"
            assert bool(body.get("stream")) == (case["mode"] == "chat"), (
                "HTTP streaming mode differs"
            )
            # Later agents advertise their tools when rerunning Week 1 tasks.
            assert isinstance(body.get("tools", []), list), "tools must be a list"
            actual = [
                {"role": x["role"], "content": x.get("content") or ""}
                for x in body["messages"]
                if x["role"] in {"user", "assistant"}
            ]
            assert actual == conversation, (
                f"actual HTTP conversation differs: {actual!r}"
            )
            assert body["messages"][0]["role"] == "system", (
                "policy must precede conversation"
            )


def validate_expectations(expected, metadata):
    if not isinstance(expected, dict) or not expected:
        raise ValueError("expect.json requires behavioral expectations")
    allowed = {
        "no_session",
        "user_turns",
        "response_texts",
        "response_usage",
        "history_messages",
        "request_history",
        "status_usage",
        "stdout_contains",
        "session_status",
        "status",
        "result",
        "answer_contains",
        "files",
        "absent_files",
        "unchanged_files",
        "tool_results",
        "events_contains",
        "request_contains",
        "request_excludes",
        "file_modes",
        "file_lines",
        "file_lines_excludes",
        "review_checks",
        "git_status",
    }
    unknown = expected.keys() - allowed
    if unknown:
        raise ValueError("unknown expectation fields: " + ", ".join(sorted(unknown)))
    if "no_session" in expected and type(expected["no_session"]) is not bool:
        raise ValueError("no_session must be boolean")
    for field in (
        "answer_contains",
        "absent_files",
        "unchanged_files",
        "events_contains",
        "stdout_contains",
    ):
        if field in expected and (
            not isinstance(expected[field], list)
            or any(not isinstance(value, str) or not value for value in expected[field])
        ):
            raise ValueError(field + " requires a list of nonempty strings")
    for field in ("files", "tool_results", "result"):
        if field in expected and not isinstance(expected[field], dict):
            raise ValueError(field + " requires an object")
    for name, content in expected.get("files", {}).items():
        if not isinstance(content, str):
            raise ValueError("files requires text contents")
    for wanted in expected.get("tool_results", {}).values():
        if not isinstance(wanted, dict) or type(wanted.get("ok")) is not bool:
            raise ValueError("tool_results requires ok booleans")
        if "content_contains" in wanted and (
            not isinstance(wanted["content_contains"], list)
            or any(not isinstance(text, str) for text in wanted["content_contains"])
        ):
            raise ValueError("tool result content_contains requires strings")
        if "content_excludes" in wanted and (
            not isinstance(wanted["content_excludes"], list)
            or any(
                not isinstance(text, str) or not text
                for text in wanted["content_excludes"]
            )
        ):
            raise ValueError("tool result content_excludes requires nonempty strings")
    for field in ("request_contains", "request_excludes"):
        if field not in expected:
            continue
        if metadata.execution.get("provider", "fake") != "http":
            raise ValueError(field + " requires the HTTP provider")
        roles = expected[field]
        if (
            not isinstance(roles, dict)
            or not roles
            or not set(roles) <= {"system", "user"}
            or any(
                not isinstance(texts, list)
                or any(not isinstance(text, str) or not text for text in texts)
                for texts in roles.values()
            )
        ):
            raise ValueError(
                field + " maps system and/or user to lists of nonempty strings"
            )
    for name, mode in expected.get("file_modes", {}).items():
        if not isinstance(mode, str) or not set(mode) <= set("01234567") or not mode:
            raise ValueError("file_modes requires octal strings such as 751")
    for field in ("file_lines", "file_lines_excludes"):
        if field in expected and (
            not isinstance(expected[field], dict)
            or any(
                not isinstance(groups, list)
                or any(
                    not isinstance(words, list)
                    or not words
                    or any(not isinstance(word, str) or not word for word in words)
                    for words in groups
                )
                for groups in expected[field].values()
            )
        ):
            raise ValueError(field + " maps paths to lists of word lists")
    if "review_checks" in expected and (
        not isinstance(expected["review_checks"], dict)
        or not set(expected["review_checks"]) <= {"pytest", "ruff", "coverage"}
        or not set(expected["review_checks"].values())
        <= {"passed", "failed", "skipped"}
    ):
        raise ValueError("review_checks maps pytest, ruff or coverage to a status")
    if "git_status" in expected and (
        not isinstance(expected["git_status"], list)
        or any(not isinstance(line, str) for line in expected["git_status"])
    ):
        raise ValueError("git_status requires a list of status lines")
    if "status" in expected and expected["status"] not in STATUSES:
        raise ValueError("invalid expected status")
    if expected.get("no_session"):
        if metadata.expected_exit_code != 2:
            raise ValueError("no_session requires invalid-startup exit code 2")
        return
    if "user_turns" in expected:
        for field in (
            "user_turns",
            "response_texts",
            "response_usage",
            "history_messages",
        ):
            if not isinstance(expected.get(field), list):
                raise ValueError("expect requires list " + field)
        if metadata.execution.get("entrypoint", "run") == "run" and not isinstance(
            expected.get("result"), dict
        ):
            raise ValueError("run requires expect.result")
        if metadata.execution.get("provider") == "http" and not isinstance(
            expected.get("request_history"), list
        ):
            raise ValueError("http requires expect.request_history")
    elif not any(
        expected.get(key)
        for key in (
            "answer_contains",
            "files",
            "absent_files",
            "unchanged_files",
            "tool_results",
            "events_contains",
            "result",
            "file_modes",
            "file_lines",
            "file_lines_excludes",
            "review_checks",
            "git_status",
        )
    ):
        raise ValueError("expect must assert behavior beyond process success")


def _contained(root, name):
    if not isinstance(name, str) or not name or Path(name).is_absolute():
        raise ValueError("expectation paths must be workspace-relative")
    path = (root / name).resolve()
    if path == root.resolve() or not path.is_relative_to(root.resolve()):
        raise ValueError("expectation path escapes workspace")
    return path


def _content_forms(content):
    """The content as sent, and the same JSON with Python's default spacing."""
    try:
        return content, json.dumps(json.loads(content), ensure_ascii=False)
    except (TypeError, ValueError):
        return (content,)


def _lines_with(path, words):
    """Lines of a file holding all ``words``, ignoring case; layout is free."""
    return [
        line
        for line in path.read_text().lower().splitlines()
        if all(word.lower() in line for word in words)
    ]


def _git_status(workspace):
    completed = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=workspace,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert completed.returncode == 0, "workspace is not a Git repository"
    # An untracked, declared REVIEW.json is allowed beside the pending changes.
    return sorted(
        line for line in completed.stdout.splitlines() if line != "?? REVIEW.json"
    )


def _first_request_text(requests, role):
    assert requests, "no captured model request"
    messages = requests[0]["body"].get("messages", [])
    return "\n".join(
        str(m.get("content") or "") for m in messages if m.get("role") == role
    )


def check(context, expected, requests=()):
    """Apply one expectation schema to run, chat, and rejected startup evidence."""
    try:
        output = context.stdout_path.read_text() + context.stderr_path.read_text()
        assert not context.timed_out, "agent exceeded task timeout"
        assert context.exit_code == context.metadata.expected_exit_code, (
            f"exit code {context.exit_code}, expected {context.metadata.expected_exit_code}"
        )
        assert (
            "Traceback (most recent call last)" not in context.stderr_path.read_text()
        ), "unhandled agent traceback"
        if expected.get("no_session"):
            assert (
                not context.result_path.exists() and not context.trace_path.exists()
            ), "invalid startup wrote a result/trace"
            assert output.strip(), "invalid startup needs a readable error"
        elif "user_turns" in expected:
            execution = context.metadata.execution
            specification = {
                "expect": {
                    "exit_code": context.metadata.expected_exit_code,
                    **expected,
                },
                "mode": execution.get("entrypoint", "run"),
                "provider": execution.get("provider", "fake"),
            }
            completed = SimpleNamespace(
                returncode=context.exit_code,
                stdout=context.stdout_path.read_text(),
                stderr=context.stderr_path.read_text(),
            )
            check_observations(
                specification,
                completed,
                context.result,
                context.trace,
                requests,
                context.workspace,
                context.trace_path,
                context.result_path.parent / "task.md",
            )
        else:
            if context.metadata.execution.get("entrypoint", "run") == "chat":
                # A chat session writes a trace but no result file.
                assert context.result is None, "chat wrote a result"
                assert context.trace and context.trace[-1]["event"] == "session_end", (
                    "chat session did not end normally"
                )
                result = {}
            else:
                evidence = public_evidence(context, strict=True)
                assert evidence.passed, evidence.message
                result = context.result
            if "status" in expected:
                assert result["status"] == expected["status"], "wrong status"
            for key, value in expected.get("result", {}).items():
                assert result.get(key) == value, "result " + key + " differs"
            for text in expected.get("answer_contains", []):
                assert text in result["answer"], "missing answer evidence: " + text
            for name, content in expected.get("files", {}).items():
                # Exact contents: newline translation would hide lost CRLF endings.
                actual = _contained(context.workspace, name).read_bytes().decode()
                assert actual == content, "file differs: " + name
            for name, mode in expected.get("file_modes", {}).items():
                actual = stat.S_IMODE(_contained(context.workspace, name).stat().st_mode)
                assert actual == int(mode, 8), (
                    f"file mode of {name}: {actual:o}, expected {mode}"
                )
            for name, groups in expected.get("file_lines", {}).items():
                for words in groups:
                    assert _lines_with(_contained(context.workspace, name), words), (
                        f"no line of {name} holds all of {words}"
                    )
            for name, groups in expected.get("file_lines_excludes", {}).items():
                for words in groups:
                    assert not _lines_with(_contained(context.workspace, name), words), (
                        f"a line of {name} holds all of {words}"
                    )
            for tool, status in expected.get("review_checks", {}).items():
                found = [
                    e["data"].get("status")
                    for e in context.trace
                    if e["event"] == "tool_result"
                    and e["data"].get("kind") == "review_check"
                    and e["data"].get("origin") == "framework"
                    and e["data"].get("tool") == tool
                ]
                assert found == [status], f"review check {tool}: {found}, expected {status}"
            if "git_status" in expected:
                actual = _git_status(context.workspace)
                assert actual == sorted(expected["git_status"]), f"git status: {actual}"
            for text in expected.get("stdout_contains", []):
                assert text in context.stdout_path.read_text(), "missing output: " + text
            for name in expected.get("absent_files", []):
                assert not _contained(context.workspace, name).exists(), (
                    "unexpected file: " + name
                )
            for name in expected.get("unchanged_files", []):
                assert (
                    _contained(context.workspace, name).read_bytes()
                    == _contained(context.task_dir / "fixture", name).read_bytes()
                ), "file changed: " + name
            observed = iter(e["event"] for e in context.trace)
            for name in expected.get("events_contains", []):
                assert any(event == name for event in observed), (
                    "missing ordered event: " + name
                )
            for call_id, wanted in expected.get("tool_results", {}).items():
                matches = [
                    e["data"]
                    for e in context.trace
                    if e["event"] == "tool_result" and e["data"].get("id") == call_id
                ]
                assert len(matches) == 1, "tool result identity: " + call_id
                assert matches[0]["ok"] is wanted["ok"], "tool outcome: " + call_id
                forms = _content_forms(matches[0]["content"])
                for text in wanted.get("content_contains", []):
                    assert any(text in form for form in forms), (
                        "tool content: " + call_id
                    )
                for text in wanted.get("content_excludes", []):
                    assert not any(text in form for form in forms), (
                        "excluded tool content: " + call_id
                    )
            for role, texts in expected.get("request_contains", {}).items():
                text = _first_request_text(requests, role)
                for wanted in texts:
                    assert wanted in text, f"missing first-request {role} text: {wanted}"
            for role, texts in expected.get("request_excludes", {}).items():
                text = _first_request_text(requests, role)
                for wanted in texts:
                    assert wanted not in text, (
                        f"excluded first-request {role} text: {wanted}"
                    )
    except (AssertionError, ValueError, KeyError, TypeError, OSError) as error:
        return failed("declarative_expectations", str(error))
    return passed("declarative_expectations")
