from pathlib import Path

from agent_framework.orchestrator.context import (
    COURSE_POLICY,
    SYSTEM_POLICY,
    ContextBuilder,
    estimate_tokens,
)


def test_first_request_has_one_system_message_and_the_task(tmp_path):
    result = ContextBuilder().build(tmp_path, "Explain this.", [])
    assert [m["role"] for m in result.messages] == ["system", "user"]
    assert result.messages[1] == {"role": "user", "content": "Explain this."}


def test_system_message_joins_policy_course_and_workspace_in_order(tmp_path):
    result = ContextBuilder().build(tmp_path, "task", [])
    expected = "\n".join([SYSTEM_POLICY, COURSE_POLICY, f"Workspace: {tmp_path.resolve()}"])
    assert result.messages[0] == {"role": "system", "content": expected}


def test_layers_are_in_order_with_positive_token_estimates(tmp_path):
    result = ContextBuilder().build(tmp_path, "task", [])
    assert [layer.name for layer in result.layers] == [
        "system_policy",
        "course_policy",
        "workspace",
        "user_task",
    ]
    assert all(layer.tokens > 0 for layer in result.layers)
    assert result.layers[3].content == "task"


def test_empty_task_still_has_a_positive_token_estimate(tmp_path):
    result = ContextBuilder().build(tmp_path, "", [])
    assert result.layers[3].tokens == 1


def test_history_comes_between_system_message_and_current_turn(tmp_path):
    history = [
        {"role": "user", "content": "Remember blue."},
        {"role": "assistant", "content": "Saved blue."},
    ]
    result = ContextBuilder().build(tmp_path, "Which colour?", history)
    assert [m["role"] for m in result.messages] == ["system", "user", "assistant", "user"]
    assert [m["content"] for m in result.messages[1:]] == [
        "Remember blue.",
        "Saved blue.",
        "Which colour?",
    ]
    assert len(result.messages) == 4


def test_history_is_copied_not_mutated(tmp_path):
    history = [{"role": "user", "content": "q"}, {"role": "assistant", "content": "a"}]
    snapshot = [m.copy() for m in history]
    result = ContextBuilder().build(tmp_path, "next", history)
    result.messages[1]["content"] = "changed"
    result.messages.append({"role": "user", "content": "extra"})
    assert history == snapshot
    assert len(history) == 2


def test_workspace_is_resolved_and_never_read(tmp_path):
    (tmp_path / "secret.txt").write_text("DO NOT READ", encoding="utf-8")
    result = ContextBuilder().build(tmp_path, "task", [])
    assert "DO NOT READ" not in result.messages[0]["content"]
    assert "secret.txt" not in result.messages[0]["content"]
    assert str(tmp_path.resolve()) in result.messages[0]["content"]


def test_relative_workspace_path_is_made_absolute(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = ContextBuilder().build(Path("."), "task", [])
    assert f"Workspace: {tmp_path.resolve()}" in result.messages[0]["content"]


def test_estimate_tokens_is_deterministic_and_at_least_one():
    assert estimate_tokens("") == 1
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("abcde") == 2
    assert estimate_tokens("abcde") == estimate_tokens("abcde")
