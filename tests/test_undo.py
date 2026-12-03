"""Tests for the undo journal: restore, conflicts and the no-overwrite rule."""

import os
import stat

from agent_framework.undo import Change, PathChange, UndoJournal, snapshot


def mode_of(path):
    return stat.S_IMODE(path.stat().st_mode)


def edit(journal, path, new):
    before = snapshot(path)
    path.write_bytes(new)
    journal.record(Change("apply_patch", (PathChange(path, before, snapshot(path)),)))


def test_empty_journal_reports_nothing_to_undo():
    outcome = UndoJournal().undo()
    assert outcome.restored is False
    assert "Nothing to undo" in outcome.message


def test_undo_restores_bytes_and_mode(tmp_path):
    path = tmp_path / "a.py"
    path.write_bytes(b"one\r\n")
    path.chmod(0o751)
    journal = UndoJournal()
    before = snapshot(path)
    path.write_bytes(b"two\r\n")
    path.chmod(0o600)
    journal.record(Change("apply_patch", (PathChange(path, before, snapshot(path)),)))
    assert journal.undo().restored is True
    assert path.read_bytes() == b"one\r\n"
    assert mode_of(path) == 0o751
    assert journal.changes == []


def test_later_write_is_a_conflict_and_is_kept(tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes(b"first\n")
    journal = UndoJournal()
    edit(journal, path, b"second\n")
    path.write_bytes(b"later\n")
    outcome = journal.undo()
    assert outcome.restored is False
    assert "conflict" in outcome.message.lower()
    assert path.read_bytes() == b"later\n"
    assert len(journal.changes) == 1


def test_mode_change_alone_is_a_conflict(tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes(b"first\n")
    journal = UndoJournal()
    edit(journal, path, b"second\n")
    path.chmod(0o755)
    assert journal.undo().restored is False
    assert path.read_bytes() == b"second\n"


def test_undo_takes_most_recent_first(tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes(b"1\n")
    journal = UndoJournal()
    edit(journal, path, b"2\n")
    edit(journal, path, b"3\n")
    assert journal.undo().restored is True
    assert path.read_bytes() == b"2\n"
    assert journal.undo().restored is True
    assert path.read_bytes() == b"1\n"


def test_move_undo_restores_source_and_removes_destination(tmp_path):
    source, dest = tmp_path / "s.txt", tmp_path / "d.txt"
    source.write_bytes(b"x\n")
    before_source, before_dest = snapshot(source), snapshot(dest)
    os.replace(source, dest)
    journal = UndoJournal()
    journal.record(
        Change(
            "move_path",
            (
                PathChange(source, before_source, snapshot(source)),
                PathChange(dest, before_dest, snapshot(dest)),
            ),
        )
    )
    assert journal.undo().restored is True
    assert source.read_bytes() == b"x\n"
    assert not dest.exists()


def test_move_undo_conflicts_when_source_is_occupied(tmp_path):
    source, dest = tmp_path / "s.txt", tmp_path / "d.txt"
    source.write_bytes(b"x\n")
    before_source, before_dest = snapshot(source), snapshot(dest)
    os.replace(source, dest)
    journal = UndoJournal()
    journal.record(
        Change(
            "move_path",
            (
                PathChange(source, before_source, snapshot(source)),
                PathChange(dest, before_dest, snapshot(dest)),
            ),
        )
    )
    source.write_bytes(b"new\n")
    assert journal.undo().restored is False
    assert source.read_bytes() == b"new\n"
    assert dest.read_bytes() == b"x\n"


def test_removal_undo_restores_only_when_path_is_vacant(tmp_path):
    path = tmp_path / "gone.txt"
    path.write_bytes(b"data\n")
    path.chmod(0o640)
    before = snapshot(path)
    path.unlink()
    journal = UndoJournal()
    journal.record(Change("remove_path", (PathChange(path, before, snapshot(path)),)))
    path.write_bytes(b"occupied\n")
    assert journal.undo().restored is False
    assert path.read_bytes() == b"occupied\n"
    path.unlink()
    assert journal.undo().restored is True
    assert path.read_bytes() == b"data\n"
    assert mode_of(path) == 0o640


def test_directory_at_path_is_not_treated_as_vacant(tmp_path):
    path = tmp_path / "gone.txt"
    path.write_bytes(b"data\n")
    before = snapshot(path)
    path.unlink()
    journal = UndoJournal()
    journal.record(Change("remove_path", (PathChange(path, before, snapshot(path)),)))
    path.mkdir()
    assert journal.undo().restored is False
    assert path.is_dir()


def test_clear_empties_the_stack(tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes(b"1\n")
    journal = UndoJournal()
    edit(journal, path, b"2\n")
    journal.clear()
    assert journal.undo().restored is False
    assert path.read_bytes() == b"2\n"


def test_failed_restore_leaves_no_temporary_file(tmp_path, monkeypatch):
    path = tmp_path / "a.txt"
    path.write_bytes(b"1\n")
    journal = UndoJournal()
    edit(journal, path, b"2\n")

    def boom(*_):
        raise OSError("disk")

    monkeypatch.setattr(os, "replace", boom)
    try:
        journal.undo()
    except OSError:
        pass
    assert path.read_bytes() == b"2\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.txt"]
