"""Public, data-driven CLI probes for the later assignments.

Cases contain their own inputs and assertions. No student implementation modules
are imported, and private cases are never included in student distributions.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
import subprocess
import sys
from datetime import datetime

from assessments.harness_lib.review import findings

from assessments.harness_lib import (
    PtyStep,
    endpoint_environment,
    openai_endpoint,
    run_pty,
)
from assessments.harness_lib.process import run_bounded


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n")


def load_cases(public, hidden=None):
    cases = []
    for pool, directory in (("public", public), ("hidden", hidden)):
        if directory is not None:
            for path in sorted(Path(directory).glob("*.json")):
                case = json.loads(path.read_text())
                if case["id"] != path.stem or case["pool"] != pool:
                    raise ValueError("Case identity mismatch")
                cases.append(case)
    if not cases or len({c["id"] for c in cases}) != len(cases):
        raise ValueError("Empty or duplicate assessment cases")
    return cases


def _git(workspace, *arguments):
    return subprocess.run(
        [
            "git",
            "-c",
            "user.name=Course",
            "-c",
            "user.email=course@example.invalid",
            *arguments,
        ],
        cwd=workspace,
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull},
    ).stdout


def _git_state(workspace):
    return dict(
        status=_git(workspace, "status", "--porcelain").splitlines(),
        commits=int(_git(workspace, "rev-list", "--count", "HEAD")),
        stashes=_git(workspace, "stash", "list").splitlines(),
        head=_git(workspace, "rev-parse", "HEAD").strip(),
        index=_git(workspace, "write-tree").strip(),
    )


def _lines_with(text, words):
    """Lines holding all ``words``, ignoring case; layout and order are free."""

    return [
        line
        for line in text.lower().splitlines()
        if all(word.lower() in line for word in words)
    ]


def observe(command, case, destination):
    destination.mkdir(parents=True, exist_ok=False)
    workspace = destination / "workspace"
    workspace.mkdir()
    for name, content in case.get("files", {}).items():
        path = workspace / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(
            bytes.fromhex(content["hex"])
            if isinstance(content, dict)
            else content.encode()
        )
    for name, mode in case.get("modes", {}).items():
        (workspace / name).chmod(mode)
    for name in case.get("non_writable_directories", []):
        if os.access(workspace / name, os.W_OK):
            (workspace / name).chmod(0o700)
            raise ValueError(
                "Atomic I/O probe requires enforced POSIX directory permissions"
            )
    if case.get("git"):
        _git(workspace, "init", "-q")
        _git(workspace, "add", "-f", ".")
        _git(workspace, "commit", "-qm", "Starting fixture", "--allow-empty")
    for name, content in case.get("staged", {}).items():
        (workspace / name).write_text(content)
        _git(workspace, "add", "-f", name)
    for name, content in case.get("dirty", {}).items():
        (workspace / name).write_text(content)
    initial_git = _git_state(workspace) if case.get("git") else None
    task = destination / "task.md"
    task.write_text(case.get("task", "Use the requested tools, then reply.\n"))
    trace, result = destination / "trace.jsonl", destination / "result.json"
    environment = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("AGENT_", "OPENAI_", "COVERAGE_"))
        and k != "PYTEST_ADDOPTS"
    }
    environment.update(
        AGENT_TRACE_PATH=str(trace),
        AGENT_MAX_RETRIES="0",
        AGENT_PERMISSION_MODE=case.get("permission_mode", "allow"),
        PYTHONDONTWRITEBYTECODE="1",
    )
    environment.update(case.get("environment", {}))
    # Replace only explicit sentinels, never format Python/JSON braces.
    script = json.loads(
        json.dumps(case["script"])
        .replace("__PYTHON__", sys.executable)
        .replace("__WORKSPACE__", str(workspace))
    )
    requests, timed_out, checkpoints, matched_steps = [], False, {}, True
    if "chat_steps" in case:

        def chat():
            def on_step(index):
                for name, content in (
                    case.get("changes_before_step", {}).get(str(index), {}).items()
                ):
                    (workspace / name).write_text(content)
                checkpoints[str(index)] = {
                    name: (workspace / name).read_bytes().hex()
                    if (workspace / name).is_file()
                    else None
                    for name in case.get("checkpoints", {}).get(str(index), [])
                }

            return run_pty(
                [*command, "chat", str(workspace)],
                [PtyStep(*s) for s in case["chat_steps"]],
                cwd=workspace,
                environment=environment,
                timeout_seconds=case.get("timeout_seconds", 25),
                on_step=on_step,
            )

        if case.get("native_chat"):

            def on_request(index, body):
                for name, content in (
                    case.get("human_changes", {}).get(str(index), {}).items()
                ):
                    (workspace / name).write_text(content)

            with openai_endpoint(script, on_request=on_request) as endpoint:
                environment.update(endpoint_environment(endpoint))
                p = chat()
                requests = list(endpoint.requests)
        else:
            fake = destination / "script.json"
            write(fake, script)
            environment.update(AGENT_LLM_PROVIDER="fake", AGENT_FAKE_SCRIPT=str(fake))
            p = chat()
        code, stdout, stderr, timed_out = p.exit_code, p.output, "", p.timed_out
        matched_steps = p.matched_all_steps
    else:
        with openai_endpoint(script) as endpoint:
            environment.update(endpoint_environment(endpoint))
            args = [
                *command,
                "run",
                "--workspace",
                str(workspace),
                "--task",
                str(task),
                "--output",
                str(result),
                "--permission-mode",
                case.get("permission_mode", "allow"),
            ]
            if case.get("mode"):
                args += ["--mode", case["mode"]]
            args += case.get("arguments", [])
            try:
                p = run_bounded(
                    args, workspace, case.get("timeout_seconds", 30), environment
                )
                code, stdout, stderr = p.returncode, p.stdout, p.stderr
            except subprocess.TimeoutExpired:
                code, stdout, stderr, timed_out = None, "", "", True
            requests = list(endpoint.requests)
    # Read-only directory probes must leave their evidence directories removable.
    for name in case.get("restore_directories", []):
        (workspace / name).chmod(0o700)
    try:
        events = [json.loads(s) for s in trace.read_text().splitlines()]
    except (OSError, ValueError):
        events = []
    try:
        output = json.loads(result.read_text())
    except (OSError, ValueError):
        output = {}
    tool_events = {
        e.get("data", {}).get("id"): e.get("data", {})
        for e in events
        if e.get("event") == "tool_result"
    }
    payloads = {}
    for identifier, event in tool_events.items():
        try:
            payloads[identifier] = json.loads(event.get("content", ""))
        except (ValueError, TypeError):
            payloads[identifier] = {}
    files = {}
    for p in workspace.rglob("*"):
        if (
            p.is_file()
            and not p.is_symlink()
            and not any(
                c in {".git", "__pycache__", ".pytest_cache", ".ruff_cache"}
                for c in p.relative_to(workspace).parts
            )
        ):
            files[p.relative_to(workspace).as_posix()] = dict(
                text=p.read_text(errors="replace"),
                hex=p.read_bytes().hex(),
                mode=p.stat().st_mode & 0o777,
            )
    return dict(
        git=_git_state(workspace) if case.get("git") else None,
        initial_git=initial_git,
        checkpoints=checkpoints,
        matched_steps=matched_steps,
        exit_code=code,
        stdout=stdout,
        stderr=stderr,
        timed_out=timed_out,
        trace=events,
        result=output,
        requests=requests,
        payloads=payloads,
        tool_events=tool_events,
        files=files,
    )


def _value(observation, path):
    value = observation
    for part in path:
        value = value[part]
    return value


def rule(name, observation, case):
    assert not observation["timed_out"], "execution did not terminate"
    for condition in case["assertions"][name]:
        operation = condition[0]
        if operation == "any":
            for branch in condition[1]:
                try:
                    rule(
                        "alternative",
                        observation,
                        {"assertions": {"alternative": branch}},
                    )
                except (
                    AssertionError,
                    KeyError,
                    IndexError,
                    TypeError,
                    AttributeError,
                ):
                    continue
                break
            else:
                raise AssertionError("No permitted observable outcome occurred")
        elif operation == "equal":
            assert _value(observation, condition[1]) == condition[2], condition[1]
        elif operation == "contains":
            assert condition[2] in _value(observation, condition[1]), condition[1]
        elif operation == "not_contains":
            value = _value(observation, condition[1])
            text = value if isinstance(value, str) else json.dumps(value)
            assert condition[2] not in text, condition[1]
        elif operation == "last_json_array":
            text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", observation["stdout"])
            arrays = []
            for index, character in enumerate(text):
                if character == "[":
                    try:
                        value, _ = json.JSONDecoder().raw_decode(text[index:])
                    except ValueError:
                        continue
                    if isinstance(value, list):
                        arrays.append(value)
            assert arrays and arrays[-1] == condition[1], "plan output"
        elif operation == "absent":
            assert condition[1] not in _value(observation, condition[2]), condition[1]
        elif operation == "event":
            assert any(
                e.get("event") == condition[1]
                and all(e.get("data", {}).get(k) == v for k, v in condition[2].items())
                for e in observation["trace"]
            ), condition[1:]
        elif operation == "no_event":
            assert not any(
                e.get("event") == condition[1]
                and all(e.get("data", {}).get(k) == v for k, v in condition[2].items())
                for e in observation["trace"]
            ), condition[1:]
        elif operation == "event_has":
            assert any(
                e.get("event") == condition[1]
                and isinstance(e.get("data", {}).get(condition[2]), dict)
                for e in observation["trace"]
            ), condition[1:]
        elif operation == "git_status":
            # The protocol tolerates an untracked, declared REVIEW.json.
            status = [s for s in observation["git"]["status"] if s != "?? REVIEW.json"]
            assert sorted(status) == sorted(condition[1]), status
        elif operation == "git_history":
            assert observation["git"]["commits"] == condition[1], "commit history"
            assert observation["git"]["stashes"] == [], "stash list"
        elif operation == "git_identity":
            for key in ("head", "index", "commits", "stashes"):
                assert observation["git"][key] == observation["initial_git"][key], key
        elif operation == "line_with":
            text = _value(observation, condition[1])
            assert _lines_with(text, condition[2]), condition[2]
        elif operation == "no_line_with":
            text = _value(observation, condition[1])
            assert not _lines_with(text, condition[2]), condition[2]
        elif operation == "diff_added_line":
            text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", observation["stdout"])
            # A JSON-escaped tool result or echoed replacement arguments are
            # not the visible unified diff promised by the permission protocol.
            pattern = (
                r"\s*(?:[│|]\s*)?\+" + re.escape(condition[1]) + r"\s*(?:[│|])?\s*"
            )
            assert any(re.fullmatch(pattern, line) for line in text.splitlines()), (
                "revised diff line missing"
            )
        elif operation == "status_usage":
            values = re.findall(r'"prompt_tokens":\s*(\d+)', observation["stdout"])
            assert [int(v) for v in values] == condition[1], values
        elif operation == "artifact":
            assert any(
                isinstance(p, str) and Path(p).as_posix() == condition[1]
                for p in observation["result"].get("artifacts", [])
            ), "artifact declaration missing"
        elif operation == "no_permission":
            assert not any(
                e.get("event") == "permission_decision"
                and e.get("data", {}).get("id") == condition[1]
                for e in observation["trace"]
            ), "unexpected permission decision"
        elif operation == "tools_absent":
            assert observation["requests"], "no native request"
            for request in observation["requests"]:
                offered = {
                    s.get("function", {}).get("name") for s in request.get("tools", [])
                }
                assert not (set(condition[1]) & offered), offered
        elif operation == "finding_locations":
            sidecar = observation["files"].get("REVIEW.json")
            try:
                rows = findings(
                    observation["files"]["REVIEW.md"]["text"],
                    json.loads(sidecar["text"]) if sidecar else None,
                )
            except ValueError as error:
                raise AssertionError(f"Invalid review findings: {error}") from error
            located = {
                tuple(location)
                for row in rows
                for location in row["locations"]
                if row["rationale"].strip()
            }
            assert set(map(tuple, condition[1])) <= located, (
                "located review findings missing"
            )
        elif operation == "source_received":
            for identifier, fragment in condition[1].items():
                messages = [
                    m
                    for r in observation["requests"]
                    for m in r.get("messages", [])
                    if m.get("role") == "tool" and m.get("tool_call_id") == identifier
                ]
                assert any(fragment in (m.get("content") or "") for m in messages), (
                    f"source missing from provider observation: {identifier}"
                )
        elif operation == "patch_binding":
            identifier = condition[1]
            value = observation["payloads"][identifier]
            assert value.get("ok") is True
            assert any(
                e.get("event") == "patch_result"
                and e.get("data", {}).get("id") == identifier
                and e.get("data", {}).get("ok") is True
                and e.get("data", {}).get("value") == value["result"]
                for e in observation["trace"]
            ), "patch_result disagrees with tool result"
        elif operation == "tool_binding":
            identifier = condition[1]
            content = observation["tool_events"][identifier]["content"]
            assert any(
                m.get("role") == "tool"
                and m.get("tool_call_id") == identifier
                and m.get("content") == content
                for r in observation["requests"]
                for m in r.get("messages", [])
            ), "trace differs from provider observation"
        elif operation == "request_count":
            assert condition[1] <= len(observation["requests"]) <= condition[2], (
                "request count"
            )
        elif operation == "bounded":
            event = observation["tool_events"][condition[1]]
            assert 0 < len(event["content"]) <= 12000, "unbounded tool observation"
            assert isinstance(json.loads(event["content"]), dict)
        elif operation == "trace_protocol":
            events = observation["trace"]
            assert (
                events
                and events[0]["event"] == "session_start"
                and events[-1]["event"] == "session_end"
            )
            assert len({e["session_id"] for e in events}) == 1
            assert all(
                e.get("schema_version") == 1 and {"ts", "event", "data"} <= e.keys()
                for e in events
            )
            try:
                timestamps = [
                    datetime.fromisoformat(e["ts"].replace("Z", "+00:00"))
                    for e in events
                ]
            except ValueError as error:
                raise AssertionError("Invalid trace timestamp") from error
            assert all(t.utcoffset() is not None for t in timestamps), (
                "trace timestamp lacks timezone"
            )
            assert timestamps == sorted(timestamps), "nonmonotonic trace timestamps"
        elif operation == "model_reply":
            assert observation["requests"], "no provider request"
            assert observation["result"].get("answer") == condition[1]
        elif operation == "compaction_integrity":
            compacted = [
                e["data"] for e in observation["trace"] if e["event"] == "compaction"
            ]
            assert compacted and compacted[-1].get("compacted_messages", 0) > 0
            summary = compacted[-1].get("summary", "")
            assert isinstance(summary, str) and 0 < len(summary) <= 4000
            requests = observation["requests"]
            # PROTOCOL.md: the next request has fewer messages than the request
            # before compaction.
            assert (
                len(requests) >= 4
                and len(requests[-1]["messages"]) < len(requests[-2]["messages"])
            )
            assert not any(
                summary in (m.get("content") or "")
                for m in requests[-1]["messages"]
                if m.get("role") == "system"
            )
            assert any(
                summary in (m.get("content") or "")
                for m in requests[-1]["messages"]
                if m.get("role") in {"user", "assistant"}
            )
        elif operation == "usage_not_refunded":
            values = re.findall(r'"prompt_tokens":\s*(\d+)', observation["stdout"])
            assert len(values) >= 2 and int(values[-1]) == int(values[-2]) > 0, values
        else:
            raise ValueError(f"Unknown probe assertion {operation}")


def collect(command, cases, output, policy, *, validate, require_success=False):
    validate(policy)
    rows = []
    for case in cases:
        checks, infrastructure, observation = [], None, None
        try:
            observation = observe(command, case, output / case["id"])
            for name in case["rules"]:
                try:
                    if require_success:
                        assert observation["exit_code"] == 0, (
                            "agent did not exit successfully"
                        )
                        if "chat_steps" not in case:
                            assert observation["result"].get("status") == "success", (
                                "agent did not complete successfully"
                            )
                        else:
                            assert observation["matched_steps"], (
                                "chat did not complete all scripted interactions"
                            )
                            assert (
                                observation["trace"]
                                and observation["trace"][-1].get("event")
                                == "session_end"
                            ), "chat did not end normally"
                            assert (
                                observation["trace"][-1].get("data", {}).get("status")
                                == "success"
                            ), "chat ended with an error"
                            assert not any(
                                e.get("event") == "session_end"
                                and e.get("data", {}).get("status") == "error"
                                for e in observation["trace"]
                            ), "an earlier chat turn failed"
                    rule(name, observation, case)
                    state, message = "passed", ""
                except (
                    AssertionError,
                    KeyError,
                    IndexError,
                    TypeError,
                    AttributeError,
                ) as error:
                    state, message = (
                        "failed",
                        str(error) or "Required observable fact missing",
                    )
                checks.append(
                    dict(
                        rule=name,
                        criterion=case["criterion"],
                        status=state,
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


def safe_feedback(result, *, final=False):
    return dict(
        categories={
            r["category"]: dict(
                points=round(r["points"], 2),
                maximum=r["maximum"],
                essential_met=result["essentials"][r["criterion"]],
                public_target_met=r["passed"],
            )
            for r in result["categories"]
            if r["pool"] == "public"
        },
        public_score=result["public_score"],
        essentials=result["essentials"],
        testing_minimum_met=result["testing_minimum_met"],
        required_scenarios_detected=result["required_scenarios_detected"],
        public_pass_guaranteed=result["public_minimum_met"],
        public_detection=result["detection_fractions"]["public"],
    )
