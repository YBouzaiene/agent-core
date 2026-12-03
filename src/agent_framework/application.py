"""Application lifecycle shared by the two command-line interfaces."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from time import monotonic
from typing import Any

from agent_framework import compaction, evidence, repair, review, tdd
from agent_framework import tools as toolbox
from agent_framework.config import AgentConfig
from agent_framework.console import AgentConsole
from agent_framework.instructions import applicable_instructions
from agent_framework.llm.base import (
    LLMClient,
    LLMError,
    Message,
    Response,
    ResponseInterrupted,
    ToolCall,
    Usage,
)
from agent_framework.llm.fake import FakeLLMClient
from agent_framework.llm.openai_compatible import OpenAICompatibleClient
from agent_framework.orchestrator.context import ContextBuilder, estimate_tokens
from agent_framework.permissions import PermissionPolicy
from agent_framework.review import EDITING_TOOLS
from agent_framework.telemetry.events import TraceWriter
from agent_framework.undo import Change, PathChange, UndoJournal, snapshot

TDD_DENIED_MESSAGE = (
    "write a failing test and run it with purpose verification before editing "
    "implementation files; after a corrected test it must fail again first"
)


def _affected_paths(workspace, name, arguments):
    """Paths a mutating call can change, resolved inside the workspace."""

    if name not in {"write_file", "apply_patch", "move_path", "remove_path"}:
        return []
    raw = [arguments.get("path", arguments.get("source"))]
    if name == "move_path":
        raw.append(arguments["destination"])
    return [toolbox.contained_path(workspace, item) for item in raw]


class BudgetExceeded(Exception):
    """A request would exceed the context capacity or the session token budget."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class IterationLimitReached(Exception):
    """The model/tool cycle limit stopped the turn."""

    def __init__(self, response: Response) -> None:
        super().__init__("iteration limit reached")
        self.response = response


def build_client(config: AgentConfig) -> LLMClient:
    if config.provider == "fake":
        if config.fake_script is None:
            raise ValueError("set AGENT_FAKE_SCRIPT for the fake provider")
        return FakeLLMClient(config.fake_script)
    return OpenAICompatibleClient(config)


class Application:
    """Own one model client, conversation, usage total, and trace session."""

    def __init__(
        self,
        workspace: Path,
        client: LLMClient,
        trace: TraceWriter,
        console: AgentConsole | None = None,
        model_name: str = "fake",
        permission_mode: str = "prompt",
        max_iterations: int = 20,
        interactive: bool = True,
        context_budget: int = 200000,
        response_reserve: int = 1024,
        token_budget: int = 300000,
        workflow: str = "chat",
    ) -> None:
        self.workspace = workspace.resolve()
        self.client = client
        self.trace = trace
        self.console = console or AgentConsole()
        self.model_name = model_name
        self.context = ContextBuilder()
        self.history: list[Message] = []
        self.usage = Usage()
        self.permissions = PermissionPolicy(permission_mode, interactive)
        self.max_iterations = max_iterations
        self.iterations = 0
        self.context_budget = context_budget
        self.response_reserve = response_reserve
        self.token_budget = token_budget
        self.undo = UndoJournal()
        self.plan: list[dict[str, str]] = []
        self.workflow = workflow
        self.artifacts: list[str] = []
        self.repair: evidence.RepairState | None = None
        self.repair_reminded = False
        self.tdd: tdd.TddState | None = None
        self.tdd_reminded = False

    # ------------------------------------------------------------------ turn

    def turn(self, text: str, *, stream: bool = False) -> Response:
        """Run one user turn as a bounded request / tool-call loop."""

        self.iterations = 0
        self.trace.write("user_turn", {"text": text})
        found = applicable_instructions(self.workspace, text)
        context = self.context.build(self.workspace, text, self.history, found)
        self.trace.write(
            "context_assembled",
            {
                "layers": [
                    {"name": layer.name, "tokens": layer.tokens} for layer in context.layers
                ],
                "message_count": len(context.messages),
                "history_messages": len(self.history),
            },
        )
        messages: list[Message] = list(context.messages)
        new_messages: list[Message] = [{"role": "user", "content": text}]
        response = Response()
        try:
            while True:
                if self.iterations >= self.max_iterations:
                    raise IterationLimitReached(response)
                self.iterations += 1
                response = self._request(messages, stream)
                assistant = response.as_assistant_message()
                messages.append(assistant)
                new_messages.append(assistant)
                if not response.tool_calls:
                    reminder = self._repair_reminder() or self._tdd_reminder()
                    if reminder is None:
                        break
                    reminder_message: Message = {"role": "user", "content": reminder}
                    messages.append(reminder_message)
                    new_messages.append(reminder_message)
                    continue
                for call in response.tool_calls:
                    tool_message = self._run_call(call)
                    messages.append(tool_message)
                    new_messages.append(tool_message)
        except (IterationLimitReached, ResponseInterrupted, LLMError, BudgetExceeded):
            # Keep the user message and completed call/result messages only when
            # at least one tool exchange finished; a failed response never enters.
            kept = _completed_prefix(new_messages)
            if len(kept) > 1:
                self.history.extend(kept)
            raise
        self.history.extend(new_messages)
        return response

    def _request(self, messages: list[Message], stream: bool) -> Response:
        schemas = self._schemas()
        self._check_budgets(messages, schemas)
        self.trace.write(
            "llm_request", {"message_count": len(messages), "tool_count": len(schemas)}
        )
        try:
            if stream:
                response = self.console.render_stream(self.client.stream(messages, schemas))
            else:
                response = self.client.complete(messages, schemas)
        except ResponseInterrupted as interruption:
            self._record_response(interruption.response, interrupted=True)
            raise
        except LLMError as failure:
            if failure.response is not None:
                self._record_response(failure.response, interrupted=True)
            raise
        self._record_response(response)
        return response

    def _schemas(self) -> list[dict[str, Any]]:
        """Tools offered to the model; review mode offers no editing tools."""

        hidden: frozenset[str] = frozenset()
        if self.workflow == "review":
            hidden = EDITING_TOOLS | {"update_plan"}
        elif self.workflow in {"repair", "tdd"}:
            hidden = frozenset({"update_plan"})
        return [
            schema for schema in toolbox.TOOL_SCHEMAS if schema["function"]["name"] not in hidden
        ]

    def _check_budgets(self, messages: list[Message], schemas: list[dict[str, Any]]) -> None:
        estimate = estimate_tokens(json.dumps([messages, schemas], ensure_ascii=False))
        if estimate + self.response_reserve > self.context_budget:
            raise BudgetExceeded(
                f"request of about {estimate} tokens plus reserve {self.response_reserve} "
                f"exceeds the context budget {self.context_budget}"
            )
        used = self.usage.total_tokens
        if used + estimate > self.token_budget:
            raise BudgetExceeded(
                f"request of about {estimate} tokens after {used} used tokens "
                f"exceeds the token budget {self.token_budget}"
            )

    def _record_response(self, response: Response, *, interrupted: bool = False) -> None:
        self.usage = self.usage + response.usage
        payload: dict[str, object] = {
            "content": response.content,
            "usage": asdict(response.usage),
            "tool_calls": [call.id for call in response.tool_calls],
        }
        if interrupted:
            payload["interrupted"] = True
        self.trace.write("llm_response", payload)

    # ------------------------------------------------------------- tool calls

    def _run_call(self, call: ToolCall) -> Message:
        """Validate, authorise, execute and bound one call; always return a tool message."""

        self.trace.write(
            "tool_call", {"id": call.id, "name": call.name, "arguments": call.arguments}
        )
        arguments: dict[str, Any] = {}
        try:
            valid = toolbox.validate(self.workspace, call.name, call.arguments)
            arguments = valid.arguments
            if valid.name == "update_plan" and self.workflow != "chat":
                raise toolbox.ToolFailure(
                    "mode_denied", f"update_plan is not available in {self.workflow} mode"
                )
            if self.workflow == "review" and valid.name in EDITING_TOOLS:
                raise toolbox.ToolFailure(
                    "mode_denied", f"{valid.name} is not available in review mode"
                )
            if (
                self.workflow == "repair"
                and self.repair is not None
                and not self.repair.edit_allowed(valid.name, valid.arguments)
            ):
                raise toolbox.ToolFailure("mode_denied", evidence.DENIED_MESSAGE)
            if (
                self.workflow == "tdd"
                and self.tdd is not None
                and not self.tdd.edit_allowed(valid.name, valid.arguments)
            ):
                raise toolbox.ToolFailure("mode_denied", TDD_DENIED_MESSAGE)
            if toolbox.is_risky(valid.name):
                valid = self._authorise(call, valid)
                arguments = valid.arguments
            paths = _affected_paths(self.workspace, valid.name, valid.arguments)
            before = [snapshot(item) for item in paths]
            tracking = self.workflow == "repair" and self.repair is not None
            before_fp = evidence.fingerprint(self.workspace) if tracking else ""
            following = self.workflow == "tdd" and self.tdd is not None
            ignored = frozenset({self.trace.path.resolve()})
            all_before = tdd.fingerprints(self.workspace, ignored)[1] if following else ""
            result = toolbox.execute(self.workspace, valid)
            after_fp = evidence.fingerprint(self.workspace) if tracking else ""
            if paths:
                self.undo.record(
                    Change(
                        valid.name,
                        tuple(
                            PathChange(item, old, snapshot(item))
                            for item, old in zip(paths, before, strict=True)
                        ),
                    )
                )
            content = toolbox.success_text(result)
            self._trace_result(call, True, content, arguments, None)
            self._observe_success(call, result, arguments)
            if valid.name == "update_plan":
                self.plan = [dict(item) for item in result["items"]]
                self.trace.write("plan_update", {"id": call.id, "value": result})
            if tracking and self.repair is not None:
                self.repair.observe(valid.name, arguments, result, before_fp, after_fp)
            if following and self.tdd is not None:
                impl_after, all_after = tdd.fingerprints(self.workspace, ignored)
                self.tdd.observe(valid.name, arguments, result, all_before, all_after, impl_after)
        except toolbox.ToolFailure as failure:
            content = toolbox.error_text(failure.error_type, failure.message)
            error = {"type": failure.error_type, "message": failure.message}
            self._trace_result(call, False, content, arguments, error)
        return {"role": "tool", "tool_call_id": call.id, "content": content}

    def _authorise(self, call: ToolCall, valid: toolbox.ValidCall) -> toolbox.ValidCall:
        decision = self.permissions.decide(valid.name, valid.arguments, self._preview(valid))
        self.trace.write(
            "permission_decision",
            {
                "id": call.id,
                "tool": valid.name,
                "decision": decision.decision,
                "reason": decision.reason,
            },
        )
        if decision.decision == "deny":
            raise toolbox.ToolFailure("permission_denied", decision.reason or "denied")
        if decision.decision == "modify":
            try:
                replacement = json.loads(decision.replacement or "")
            except ValueError as error:
                raise toolbox.ToolFailure(
                    "invalid_arguments", f"replacement is not valid JSON: {error}"
                ) from None
            revised = toolbox.validate_arguments(self.workspace, valid.name, replacement)
            if self._shows_preview():
                print("Approved operation after modification:")
                print(f"Arguments: {json.dumps(revised.arguments, ensure_ascii=False)}")
                shown = self._preview(revised)
                if shown:
                    print(shown, end="")
            return revised
        return valid

    def _review_preflight(self) -> tuple[list[review.CheckOutcome], list[str]]:
        """Collect Git evidence, ask once for the check batch, run or skip it."""

        try:
            entries = list(toolbox._git_status(self.workspace)["entries"])
        except toolbox.ToolFailure:
            entries = []
        decision = self.permissions.decide("review_checks", {"commands": review.prompt_commands()})
        self.trace.write(
            "permission_decision",
            {
                "id": "review-checks",
                "tool": "review_checks",
                "decision": decision.decision,
                "reason": decision.reason,
            },
        )
        if decision.decision == "allow":
            outcomes = review.run_checks(self.workspace)
        else:
            outcomes = review.skipped_outcomes("the check batch was not approved")
        for item in outcomes:
            content = toolbox.success_text(
                {"status": item.status, "exit_code": item.exit_code, "output": item.output}
            )
            self.trace.write(
                "tool_result",
                {
                    "origin": "framework",
                    "kind": "review_check",
                    "tool": item.tool,
                    "status": item.status,
                    "ok": item.status == "passed",
                    "content": content,
                },
            )
        return outcomes, entries

    def _write_review(
        self, answer: str, outcomes: list[review.CheckOutcome], entries: list[str]
    ) -> None:
        (self.workspace / "REVIEW.md").write_text(
            review.build_report(answer, outcomes, entries), encoding="utf-8"
        )
        if "REVIEW.md" not in self.artifacts:
            self.artifacts.append("REVIEW.md")

    def _shows_preview(self) -> bool:
        return self.permissions.mode == "prompt" and self.permissions.interactive

    def _preview(self, valid: toolbox.ValidCall) -> str:
        """Preview of a risky call, computed only where a person will read it."""

        return toolbox.preview(self.workspace, valid) if self._shows_preview() else ""

    def _trace_result(
        self,
        call: ToolCall,
        ok: bool,
        content: str,
        arguments: dict[str, Any],
        error: dict[str, str] | None,
    ) -> None:
        payload: dict[str, Any] = {
            "origin": "model",
            "id": call.id,
            "tool": call.name,
            "ok": ok,
            "content": content,
            "arguments": arguments,
        }
        if error is not None:
            payload["error"] = error
        self.trace.write("tool_result", payload)

    def _start_repair(self, task: str) -> None:
        self.repair = evidence.RepairState(baseline=evidence.fingerprint(self.workspace), task=task)
        self.repair_reminded = False

    def _repair_reminder(self) -> str | None:
        """Feedback for a final answer given before the evidence exists, once."""

        if self.workflow != "repair" or self.repair is None:
            return None
        current = evidence.fingerprint(self.workspace)
        if self.repair.finish_open(current) or self.repair_reminded:
            return None
        self.repair_reminded = True
        return "The repair is not finished: " + self.repair.missing(current) + "."

    def _start_tdd(self, task: str) -> None:
        self.tdd = tdd.TddState(task)
        self.tdd_reminded = False

    def _tdd_reminder(self) -> str | None:
        """Feedback for a final answer given before the cycles are complete, once."""

        if self.workflow != "tdd" or self.tdd is None or self.tdd_reminded:
            return None
        missing = self.tdd.missing()
        if missing is None or not self.tdd.remindable():
            return None
        self.tdd_reminded = True
        return "The TDD task is not finished: " + missing + "."

    def _tdd_failed(self) -> bool:
        return self.tdd is not None and self.tdd.missing() is not None

    def _repair_failed(self) -> bool:
        if self.repair is None:
            return False
        return not self.repair.finish_open(evidence.fingerprint(self.workspace))

    def _observe_success(self, call: ToolCall, result: Any, arguments: dict[str, Any]) -> None:
        """Record structured evidence for a successful call, after its tool_result."""

        if call.name == "apply_patch" and isinstance(result, dict):
            self.trace.write("patch_result", {"id": call.id, "value": result})
        if call.name == "git_diff" and self.workflow == "repair":
            self.trace.write("git_diff_observation", {"id": call.id, "value": result})

    # -------------------------------------------------------------------- run

    def run(self, task: Path, output: Path) -> int:
        started = monotonic()
        self.trace.write("session_start", {"mode": "run", "workflow": self.workflow})
        status, answer = "success", ""
        outcomes: list[review.CheckOutcome] = []
        entries: list[str] = []
        try:
            text = task.read_bytes().decode("utf-8")
            if self.workflow == "review":
                outcomes, entries = self._review_preflight()
                text += review.observation_text(outcomes, entries)
            if self.workflow == "repair":
                self._start_repair(text)
            if self.workflow == "tdd":
                self._start_tdd(text)
            answer = self.turn(text).content
            if self.workflow == "repair" and self._repair_failed():
                status = "failure"
            if self.workflow == "tdd" and self._tdd_failed():
                status = "failure"
        except IterationLimitReached as limit:
            status, answer = "max_iterations", limit.response.content
        except BudgetExceeded as budget:
            status, answer = "budget_exceeded", budget.message
            self.trace.write("error", {"message": answer})
        except LLMError as error:
            status, answer = "error", str(error)
            self.trace.write("error", {"message": answer})
        if self.workflow == "review":
            self._write_review(answer, outcomes, entries)
        result = {
            "schema_version": 1,
            "task": str(task),
            "status": status,
            "answer": answer,
            "artifacts": self.artifacts,
            "iterations": self.iterations,
            "usage": asdict(self.usage),
            "duration_seconds": round(monotonic() - started, 3),
            "trace_path": str(self.trace.path),
        }
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        self.trace.write("task_result", result)
        self.trace.write("session_end", {"status": status})
        print(answer)
        return 0 if status == "success" else 1

    # ------------------------------------------------------------------- chat

    def _chat_repair(self, report: str) -> bool:
        """Run one repair from chat; return whether the model failed."""

        if not report:
            print("Usage: /repair TASK (the text after /repair is the report)")
            return False
        refusal = repair.refusal_message(self.workspace)
        if refusal is not None:
            print(refusal)
            return False
        self.workflow = "repair"
        self._start_repair(report)
        try:
            answer, failed = self._chat_turn(report)
        finally:
            self.workflow = "chat"
        status = "error" if failed else "success"
        if not failed and self._repair_failed():
            status = "failure"
        self.repair = None
        self.trace.write("task_result", {"status": status, "answer": answer})
        return failed

    def _chat_tdd(self, task: str) -> bool:
        """Run one TDD task from chat; return whether the model failed."""

        if not task:
            print("Usage: /tdd TASK (the text after /tdd is the task)")
            return False
        self.workflow = "tdd"
        self._start_tdd(task)
        try:
            answer, failed = self._chat_turn(task)
        finally:
            self.workflow = "chat"
        status = "error" if failed else "success"
        if not failed and self._tdd_failed():
            status = "failure"
        self.tdd = None
        self.trace.write("task_result", {"status": status, "answer": answer})
        return failed

    def _chat_turn(self, text: str) -> tuple[str, bool]:
        """Run one streamed chat turn; return the answer and whether the model failed."""

        try:
            return self.turn(text, stream=True).content, False
        except ResponseInterrupted:
            print("Response interrupted. You can continue chatting.")
        except IterationLimitReached:
            print("Iteration limit reached.")
        except BudgetExceeded as budget:
            self.trace.write("error", {"message": budget.message})
            print(f"Budget exceeded: {budget.message}")
        except LLMError as error:
            self.trace.write("error", {"message": str(error)})
            print(f"Model error: {error}")
            return "", True
        return "", False

    def chat(self) -> None:
        self.trace.write("session_start", {"mode": "chat"})
        session_status = "success"
        try:
            while True:
                text = input("[chat] > ")
                # Strip only to recognise commands and blank lines; send messages as typed.
                command = text.strip()
                if command == "/exit":
                    break
                if command == "/help":
                    print(
                        "Commands: /help /status /reset /undo /review /chat /repair TASK /plan "
                        "/compact /tdd TASK /trace /exit"
                    )
                elif command == "/status":
                    status = {
                        "workspace": str(self.workspace),
                        "model": self.model_name,
                        "context_messages": len(self.history),
                        **asdict(self.usage),
                    }
                    print(json.dumps(status, indent=2))
                elif command == "/reset":
                    self.history.clear()
                    self.usage = Usage()
                    self.undo.clear()
                    self.plan = []
                    self.workflow = "chat"
                    print("Conversation reset.")
                elif command == "/plan":
                    print(json.dumps(self.plan))
                elif command == "/compact":
                    outcome_c = compaction.compact(self.history)
                    if outcome_c is None:
                        print("Nothing to compact.")
                    else:
                        self.history, count, summary = outcome_c
                        self.trace.write(
                            "compaction", {"compacted_messages": count, "summary": summary}
                        )
                        print(f"Compacted {count} messages.")
                elif command == "/undo":
                    outcome = self.undo.undo()
                    print(outcome.message)
                    if outcome.restored:
                        self.trace.write("undo", {"restored": True})
                elif command == "/review":
                    self.workflow = "review"
                    outcomes, entries = self._review_preflight()
                    request = _REVIEW_REQUEST + review.observation_text(outcomes, entries)
                    answer, failed = self._chat_turn(request)
                    if failed:
                        session_status = "error"
                    self._write_review(answer, outcomes, entries)
                    print("Review written to REVIEW.md.")
                elif command == "/repair" or command.startswith("/repair "):
                    failed = self._chat_repair(command[len("/repair") :].strip())
                    if failed:
                        session_status = "error"
                elif command == "/tdd" or command.startswith("/tdd "):
                    failed = self._chat_tdd(command[len("/tdd") :].strip())
                    if failed:
                        session_status = "error"
                elif command == "/chat":
                    self.workflow = "chat"
                    print("Chat mode.")
                elif command == "/trace":
                    print(self.trace.path)
                elif command.startswith("/"):
                    print(f"Unknown command: {command.split(maxsplit=1)[0]}")
                elif command:
                    _, failed = self._chat_turn(text)
                    if failed:
                        session_status = "error"
        except EOFError:
            pass
        except KeyboardInterrupt:
            session_status = "error"
        finally:
            self.trace.write("session_end", {"status": session_status})


_REVIEW_REQUEST = (
    "Review the pending Git changes in this workspace. Read each changed file and its "
    "callers with read_file or view_symbol, then state a verdict and findings with "
    "severity and file:line locations, and note anything you could not check.\n"
)


def _completed_prefix(messages: list[Message]) -> list[Message]:
    """Drop a trailing assistant message whose tool replies are incomplete."""

    if messages[-1].get("role") == "assistant":
        return messages[:-1]
    return messages
