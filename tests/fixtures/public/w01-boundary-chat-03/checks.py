"""W1.5: initial context layering -- ordered layers with per-layer evidence.

`docs/agent-contract.md` ("Trace v1") and the capability matrix (W1.5) commit
to a `context_assembled` trace event whose `data.layers` is an array of
`{"name", "tokens"}` objects. The required layers `system_policy`,
`course_policy`, `workspace`, and `user_task` each appear exactly once in that
relative order; additional named layers may appear between them. The event also
records total `message_count` and prior `history_messages`. Prompt prose and the
exact token estimator are not part of that contract, so this module checks
structure and positive per-layer token evidence, never exact counts or content.

The event is already produced by this task's own non-interactive `agent run`
(the run the shared runner performs for every task), so this reads
`context.trace` directly rather than driving another process.
"""

from __future__ import annotations

from assessments.harness import AssessmentContext, CheckResult, failed, passed

EXPECTED_LAYER_ORDER = ("system_policy", "course_policy", "workspace", "user_task")


def check(context: AssessmentContext) -> list[CheckResult]:
    events = [
        event for event in context.trace if event.get("event") == "context_assembled"
    ]
    if not events:
        return [
            failed(
                "context_layers_present",
                "no context_assembled trace event was recorded",
                "W1.5",
            )
        ]
    data = events[0].get("data", {})
    layers = data.get("layers") if isinstance(data, dict) else None
    if not isinstance(layers, list) or not layers:
        return [
            failed(
                "context_layers_present",
                f"data.layers missing or empty: {data!r}",
                "W1.5",
            )
        ]

    results = [passed("context_layers_present", "W1.5")]
    results.append(_ordered_layer_names(layers))
    results.append(_positive_layer_tokens(layers))
    results.append(_workspace_layer_evidence(layers))
    results.append(_message_accounting(data))
    return results


def _ordered_layer_names(layers: list[object]) -> CheckResult:
    observed = []
    malformed = []
    for index, layer in enumerate(layers):
        name = layer.get("name") if isinstance(layer, dict) else None
        if not isinstance(name, str) or not name.strip():
            malformed.append(index)
        observed.append(name)

    required_observed = tuple(name for name in observed if name in EXPECTED_LAYER_ORDER)
    required_counts = {
        name: required_observed.count(name) for name in EXPECTED_LAYER_ORDER
    }
    if (
        not malformed
        and required_observed == EXPECTED_LAYER_ORDER
        and all(count == 1 for count in required_counts.values())
    ):
        return passed("context_layers_ordered", "W1.5")
    return failed(
        "context_layers_ordered",
        f"required layers must occur once in order {EXPECTED_LAYER_ORDER}; "
        f"observed {tuple(observed)}, malformed layer indexes={malformed}",
        "W1.5",
    )


def _positive_layer_tokens(layers: list[object]) -> CheckResult:
    issues = [
        layer.get("name") if isinstance(layer, dict) else repr(layer)
        for layer in layers
        if not isinstance(layer, dict) or not _positive_int(layer.get("tokens"))
    ]
    if issues:
        return failed(
            "context_layer_token_evidence",
            f"layers missing positive integer tokens: {issues}",
            "W1.5",
        )
    return passed("context_layer_token_evidence", "W1.5")


def _workspace_layer_evidence(layers: list[object]) -> CheckResult:
    workspace_layer = next(
        (
            layer
            for layer in layers
            if isinstance(layer, dict) and layer.get("name") == "workspace"
        ),
        None,
    )
    if workspace_layer is not None and _positive_int(workspace_layer.get("tokens")):
        return passed("context_workspace_layer_evidence", "W1.5")
    return failed(
        "context_workspace_layer_evidence",
        f"workspace layer missing token evidence: {workspace_layer!r}",
        "W1.5",
    )


def _message_accounting(data: dict[str, object]) -> CheckResult:
    message_count = data.get("message_count")
    history_messages = data.get("history_messages")
    if _nonnegative_int(message_count) and _nonnegative_int(history_messages):
        return passed("context_message_accounting", "W1.5")
    return failed(
        "context_message_accounting",
        "message_count/history_messages missing or not non-negative integers: "
        f"message_count={message_count!r}, history_messages={history_messages!r}",
        "W1.5",
    )


def _positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _nonnegative_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0
