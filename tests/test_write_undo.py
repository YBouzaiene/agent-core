"""write_file is recorded in the undo journal."""

import json
import os

from tests.test_chat_review_commands import feed
from tests.test_review_mode import make


def write_call(identifier, path, content):
    arguments = json.dumps({"path": path, "content": content})
    return {"id": identifier, "name": "write_file", "arguments": arguments}


def test_new_file_is_removed_by_undo(tmp_path, monkeypatch, capsys):
    script = [{"tool_calls": [write_call("w1", "new.txt", "hello")]}, {"content": "ok"}]
    app, _client, _trace, ws = make(tmp_path, script, "chat")
    feed(monkeypatch, ["write it", "/undo"])
    app.chat()
    assert not (ws / "new.txt").exists()
    assert "Undid write_file." in capsys.readouterr().out


def test_existing_file_bytes_and_mode_are_restored(tmp_path, monkeypatch):
    script = [{"tool_calls": [write_call("w1", "a.txt", "changed")]}, {"content": "ok"}]
    app, _client, _trace, ws = make(tmp_path, script, "chat")
    (ws / "a.txt").write_bytes(b"one\r\ntwo\r\n")
    os.chmod(ws / "a.txt", 0o751)
    feed(monkeypatch, ["write it", "/undo"])
    app.chat()
    assert (ws / "a.txt").read_bytes() == b"one\r\ntwo\r\n"
    assert (ws / "a.txt").stat().st_mode & 0o777 == 0o751


def test_later_edit_makes_undo_a_conflict(tmp_path, monkeypatch, capsys):
    script = [{"tool_calls": [write_call("w1", "a.txt", "agent")]}, {"content": "ok"}]
    app, _client, _trace, ws = make(tmp_path, script, "chat")
    (ws / "a.txt").write_text("orig")
    feed(monkeypatch, ["write it"])
    app.chat()
    (ws / "a.txt").write_text("outside")
    app.undo.undo()
    assert (ws / "a.txt").read_text() == "outside"
    assert "conflict" in app.undo.undo().message
