import pytest

from agent_framework.permissions import PermissionPolicy

ARGS = {"path": "draft.txt", "content": "x"}


def feed(monkeypatch, answers):
    iterator = iter(answers)

    def fake_input(prompt=""):
        value = next(iterator)
        if isinstance(value, BaseException):
            raise value
        return value

    monkeypatch.setattr("builtins.input", fake_input)


def never_read(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *a: pytest.fail("stdin was read"))


def test_allow_and_deny_never_read_stdin(monkeypatch):
    never_read(monkeypatch)
    assert PermissionPolicy("allow", True).decide("write_file", ARGS).decision == "allow"
    assert PermissionPolicy("deny", True).decide("write_file", ARGS).decision == "deny"


def test_prompt_in_run_denies_without_reading(monkeypatch):
    never_read(monkeypatch)
    assert PermissionPolicy("prompt", False).decide("write_file", ARGS).decision == "deny"


@pytest.mark.parametrize(
    "answer,expected",
    [
        ("a", "allow"),
        (" ALLOW ", "allow"),
        ("d", "deny"),
        ("Deny", "deny"),
        ("", "deny"),
        ("  ", "deny"),
    ],
)
def test_prompt_answers(monkeypatch, answer, expected):
    feed(monkeypatch, [answer])
    assert PermissionPolicy("prompt", True).decide("write_file", ARGS).decision == expected


def test_prompt_prints_name_and_arguments_as_json(monkeypatch, capsys):
    feed(monkeypatch, ["d"])
    PermissionPolicy("prompt", True).decide("write_file", ARGS)
    out = capsys.readouterr().out
    assert "write_file" in out and '"path": "draft.txt"' in out


def test_unrecognised_input_asks_again(monkeypatch):
    feed(monkeypatch, ["maybe", "?", "a"])
    assert PermissionPolicy("prompt", True).decide("write_file", ARGS).decision == "allow"


def test_modify_reads_a_second_line(monkeypatch):
    feed(monkeypatch, ["M", '{"path": "new.txt", "content": "y"}'])
    decision = PermissionPolicy("prompt", True).decide("write_file", ARGS)
    assert decision.decision == "modify"
    assert decision.replacement == '{"path": "new.txt", "content": "y"}'


def test_eof_denies_at_either_prompt(monkeypatch):
    feed(monkeypatch, [EOFError()])
    assert PermissionPolicy("prompt", True).decide("write_file", ARGS).decision == "deny"
    feed(monkeypatch, ["m", EOFError()])
    assert PermissionPolicy("prompt", True).decide("write_file", ARGS).decision == "deny"
