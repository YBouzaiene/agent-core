"""Read located review findings independently of Markdown rendering."""

from __future__ import annotations

import json
import re
from pathlib import Path

PRIORITIES = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}


def findings(report: str, structured: Path | dict | None = None) -> list[dict]:
    """Accept the optional public sidecar, or severity-led free-form Markdown."""
    if isinstance(structured, dict) or structured is not None and structured.is_file():
        value = (
            structured
            if isinstance(structured, dict)
            else json.loads(structured.read_text(encoding="utf-8"))
        )
        if (
            not isinstance(value, dict)
            or value.get("schema_version") != 1
            or not isinstance(value.get("findings"), list)
        ):
            raise ValueError("REVIEW.json requires schema_version 1 and findings")
        rows = []
        for item in value["findings"]:
            if (
                not isinstance(item, dict)
                or item.get("severity") not in PRIORITIES
                or not isinstance(item.get("rationale"), str)
                or not item["rationale"].strip()
            ):
                raise ValueError("finding requires severity and nonempty rationale")
            locations = item.get("locations")
            if (
                not isinstance(locations, list)
                or not locations
                or any(
                    not isinstance(location, dict)
                    or not isinstance(location.get("path"), str)
                    or type(location.get("line")) is not int
                    or location["line"] < 1
                    for location in locations
                )
            ):
                raise ValueError("finding requires path/line locations")
            rows.append(
                {
                    "priority": PRIORITIES[item["severity"]],
                    "locations": [(x["path"], x["line"]) for x in locations],
                    "rationale": item["rationale"],
                }
            )
        return rows
    # Findings can span paragraphs, bullets, tables, or wrapped lines. Headings
    # and wording are not prescribed; a sidecar handles other citation formats.
    labels = list(re.finditer(r"(?i)\b(critical|high|medium|low|info)\b", report))
    rows = []
    for index, label in enumerate(labels):
        end = labels[index + 1].start() if index + 1 < len(labels) else len(report)
        text = report[label.end() : end]
        locations = [
            (path, int(line))
            for path, line in re.findall(r"([\w./-]+\.py)(?::|#L)(\d+)\b", text)
        ]
        if locations and text.strip():
            rows.append(
                {
                    "priority": PRIORITIES[label[0].lower()],
                    "locations": locations,
                    "rationale": text,
                }
            )
    return rows
