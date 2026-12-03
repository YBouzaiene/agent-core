"""Remaining small branches: directory-only ignore rules, undecodable search files, stream parts."""

from types import SimpleNamespace

from agent_framework import repository
from agent_framework.llm.openai_compatible import _CallAssembler


def test_directory_only_rule_does_not_ignore_a_file_of_that_name():
    ignores = repository._Ignores()
    ignores.add((), repository.parse_gitignore("build/\n"))
    assert ignores.ignored(("build",), is_directory=True) is True
    assert ignores.ignored(("build",), is_directory=False) is False


def test_search_skips_a_file_that_is_not_utf8(tmp_path):
    (tmp_path / "bad.txt").write_bytes(b"\xff\xfe hit")
    (tmp_path / "ok.txt").write_text("hit\n")
    found = repository.search_text(
        tmp_path, tmp_path, "hit", max_results=5, regex=False, include=None
    )
    assert found == [{"path": "ok.txt", "line": 1, "text": "hit"}]


def fragment(index=None, identifier=None, name=None, arguments=None):
    function = SimpleNamespace(name=name, arguments=arguments)
    return SimpleNamespace(index=index, id=identifier, function=function)


def test_stream_fragments_without_id_or_name_keep_earlier_values():
    assembler = _CallAssembler()
    assembler.add([fragment(0, "call-1", "read_file", '{"path":')])
    assembler.add([fragment(0, None, None, '"a.txt"}')])
    assembler.add([fragment(1, "call-2", "list_files", None)])
    calls = assembler.calls()
    assert [c.id for c in calls] == ["call-1", "call-2"]
    assert calls[0].name == "read_file"
    assert calls[0].arguments == '{"path":"a.txt"}'


def test_search_skips_file_with_invalid_bytes_after_the_sampled_prefix(tmp_path):
    prefix = b"hit\n" + b"x" * repository.SAMPLE_BYTES + b"\n"
    (tmp_path / "late.txt").write_bytes(prefix + b"\xff\xfe\n")
    (tmp_path / "ok.txt").write_text("hit\n")
    found = repository.search_text(
        tmp_path, tmp_path, "hit", max_results=5, regex=False, include=None
    )
    assert found == [{"path": "ok.txt", "line": 1, "text": "hit"}]


def test_ignores_layer_not_applicable():
    from agent_framework import repository as r

    ig = r._Ignores()
    ig.add(("sub",), r.parse_gitignore("*.log\n"))

    # chemin hors de la couche : parts[:1] != base
    assert ig.ignored(("other", "a.log"), False) is False
    # chemin égal au dossier de base : len(parts) == len(base)
    assert ig.ignored(("sub",), True) is False
    # chemin dans la couche : la règle s'applique
    assert ig.ignored(("sub", "a.log"), False) is True


def test_call_assembler_fragment_without_function():
    from types import SimpleNamespace

    from agent_framework.llm.openai_compatible import _CallAssembler

    assembler = _CallAssembler()
    assembler.add([SimpleNamespace(index=0, id="call_1", function=None)])
    assembler.add(None)


def test_search_file_without_trailing_newline(tmp_path):
    (tmp_path / "a.txt").write_text("alpha")
    found = repository.search_text(
        tmp_path, tmp_path, "alpha", max_results=5, regex=False, include=None
    )
    assert found == [{"path": "a.txt", "line": 1, "text": "alpha"}]
