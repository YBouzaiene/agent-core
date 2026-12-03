"""Versioned JSON Lines trace output."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4


class TraceWriter:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.session_id = str(uuid4())

    def write(self, event: str, data: dict[str, Any]) -> dict[str, Any]:
        """Append this versioned envelope as one UTF-8 JSON line and return it."""

        envelope = {
            "schema_version": 1,
            "ts": datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "session_id": self.session_id,
            "event": event,
            "data": data,
        }
        with self.path.open("a", encoding="utf-8") as trace_file:
            trace_file.write(json.dumps(envelope, ensure_ascii=False) + "\n")
        return envelope

    def tail(self, count: int = 10) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        lines = self.path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines[-count:]]
