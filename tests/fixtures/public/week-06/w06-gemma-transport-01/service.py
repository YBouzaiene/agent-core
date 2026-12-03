"""Run the task-owned complete-response endpoint simulator."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

from assessments.harness_lib import endpoint_environment, openai_endpoint


@contextmanager
def start(workspace: Path, _metadata: object) -> Iterator[Mapping[str, str]]:
    """Yield agent configuration while the local endpoint is available."""

    script = Path(__file__).parent / "support/main-endpoint.json"
    log = workspace / "endpoint-requests.jsonl"
    with openai_endpoint(script, log_path=log) as endpoint:
        yield endpoint_environment(endpoint)
