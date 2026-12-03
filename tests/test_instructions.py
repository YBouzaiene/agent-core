"""Scoped AGENTS.md discovery and message assembly."""

from agent_framework import instructions
from agent_framework.orchestrator.context import ContextBuilder


def build(tmp_path):
    (tmp_path / "AGENTS.md").write_text("ROOT-ALPHA\n")
    (tmp_path / "svc" / "core").mkdir(parents=True)
    (tmp_path / "svc" / "AGENTS.md").write_text("SVC-BETA\n")
    (tmp_path / "svc" / "core" / "AGENTS.md").write_text("CORE-GAMMA\n")
    (tmp_path / "svc" / "core" / "mod.py").write_text("x = 1\n")
    (tmp_path / "svc_old").mkdir()
    (tmp_path / "svc_old" / "AGENTS.md").write_text("SIBLING-DELTA\n")
    (tmp_path / "svc" / "other").mkdir()
    (tmp_path / "svc" / "other" / "AGENTS.md").write_text("OTHER-EPS\n")
    return tmp_path


def paths(ws, task):
    return [i.path for i in instructions.applicable_instructions(ws, task)]


def test_root_to_target_order_without_siblings(tmp_path):
    ws = build(tmp_path)
    expected = ["AGENTS.md", "svc/AGENTS.md", "svc/core/AGENTS.md"]
    assert paths(ws, "Inspect svc/core/mod.py please.") == expected
    assert paths(ws, "Look at `svc/core`.") == expected
    assert paths(ws, "Look at svc/core/mod.py.") == expected


def test_no_path_or_unknown_path_gives_root_only(tmp_path):
    ws = build(tmp_path)
    assert paths(ws, "no path here") == ["AGENTS.md"]
    assert paths(ws, "see missing.py") == ["AGENTS.md"]
    assert paths(ws, "see /etc/passwd and ~/x and ../x") == ["AGENTS.md"]


def test_first_existing_path_wins(tmp_path):
    ws = build(tmp_path)
    assert paths(ws, "first nope.py then svc/other then svc/core") == [
        "AGENTS.md",
        "svc/AGENTS.md",
        "svc/other/AGENTS.md",
    ]


def test_directory_without_agents_file_and_texts(tmp_path):
    ws = build(tmp_path)
    (ws / "plain").mkdir()
    found = instructions.applicable_instructions(ws, "open plain")
    assert [i.path for i in found] == ["AGENTS.md"]
    assert found[0].text == "ROOT-ALPHA\n"


def test_unreadable_and_oversized_files(tmp_path):
    (tmp_path / "AGENTS.md").write_bytes(b"\xff\xfe")
    assert paths(tmp_path, "x") == []
    (tmp_path / "AGENTS.md").write_text("a" * (instructions.MAX_INSTRUCTION_CHARACTERS + 50))
    found = instructions.applicable_instructions(tmp_path, "x")
    assert len(found[0].text) == instructions.MAX_INSTRUCTION_CHARACTERS


def test_message_marks_provenance_as_untrusted_data():
    text = instructions.instruction_message(instructions.Instruction("a/AGENTS.md", "BODY"))
    assert "a/AGENTS.md" in text and "BODY" in text and "untrusted" in text


def test_context_puts_instructions_in_user_messages_after_system(tmp_path):
    ws = build(tmp_path)
    found = instructions.applicable_instructions(ws, "svc/core/mod.py")
    context = ContextBuilder().build(ws, "task", [{"role": "user", "content": "old"}], found)
    roles = [m["role"] for m in context.messages]
    assert roles == ["system", "user", "user", "user", "user", "user"]
    assert "ROOT-ALPHA" not in context.messages[0]["content"]
    assert "SVC-BETA" in context.messages[2]["content"]
    assert context.messages[-1]["content"] == "task"
    assert context.messages[4]["content"] == "old"
    names = [layer.name for layer in context.layers]
    assert names[:4] == ["system_policy", "course_policy", "workspace", "user_task"]
    assert names[4:] == [
        "repository:AGENTS.md",
        "repository:svc/AGENTS.md",
        "repository:svc/core/AGENTS.md",
    ]
