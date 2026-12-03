"""Permission decisions for risky tool calls."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

_ALLOW = {"a", "allow"}
_DENY = {"d", "deny"}
_MODIFY = {"m", "modify"}


@dataclass(frozen=True)
class Decision:
    decision: str  # "allow", "deny" or "modify"
    reason: str = ""
    replacement: str | None = None  # raw JSON line, only for "modify"


class PermissionPolicy:
    """Decide whether a risky call may run, depending on the configured mode."""

    def __init__(self, mode: str, interactive: bool) -> None:
        self.mode = mode
        self.interactive = interactive

    def decide(self, name: str, arguments: dict[str, Any], preview: str = "") -> Decision:
        if self.mode == "allow":
            return Decision("allow", "allow mode")
        if self.mode == "deny":
            return Decision("deny", "deny mode")
        if not self.interactive:
            return Decision("deny", "prompt mode cannot ask in run")
        return self._ask(name, arguments, preview)

    def _ask(self, name: str, arguments: dict[str, Any], preview: str) -> Decision:
        print(f"Tool: {name}")
        print(f"Arguments: {json.dumps(arguments, ensure_ascii=False)}")
        if preview:
            print(preview, end="")
        while True:
            try:
                answer = input("Allow? [a]llow / [d]eny / [m]odify: ")
            except EOFError:
                return Decision("deny", "no input")
            choice = answer.strip().lower()
            if choice == "":
                return Decision("deny", "empty input")
            if choice in _ALLOW:
                return Decision("allow", "user allowed")
            if choice in _DENY:
                return Decision("deny", "user denied")
            if choice in _MODIFY:
                try:
                    line = input("Replacement arguments (JSON object): ")
                except EOFError:
                    return Decision("deny", "no input")
                return Decision("modify", "user modified", line)
            print("Please answer a, d or m.")
