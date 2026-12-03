"""Python symbol indexing and source retrieval."""

import json

import pytest

from agent_framework import symbols, tools

SOURCE = '''import os
from collections.abc import Callable
from . import sibling
from .pkg import thing as other
import a.b as ab

@labelled
class Outer:
    """Doc."""

    def method(self):
        def deep():
            return 1
        return deep

    async def amethod(self):
        pass

    class Inner:
        def go(self):
            pass


async def top():
    pass


def dup():
    pass


class Other:
    def dup(self):
        pass

    def twin(self):
        pass


class Another:
    def twin(self):
        pass


if True:
    def conditional():
        pass
else:
    def alternative():
        pass

try:
    def guarded():
        pass
except ValueError:
    def handler():
        pass
finally:
    def last():
        pass
'''


def run(ws, name, args):
    return tools.execute(ws, tools.validate(ws, name, json.dumps(args)))


def fail(ws, name, args):
    with pytest.raises(tools.ToolFailure) as caught:
        run(ws, name, args)
    return caught.value.message


@pytest.fixture
def ws(tmp_path):
    (tmp_path / "m.py").write_text(SOURCE)
    (tmp_path / "bad.py").write_text("def f(:\n    pass\n")
    (tmp_path / "nul.py").write_bytes(b"x = 1\x00\n")
    (tmp_path / "notes.txt").write_text("class Fake:\n")
    (tmp_path / "latin.py").write_bytes(b"# \xff\n")
    return tmp_path


def by_name(result):
    return {s["name"]: s for s in result["symbols"] if s["path"] == "m.py"}


def test_list_symbols_kinds_names_and_inclusive_ranges(ws):
    found = by_name(run(ws, "list_symbols", {"path": "m.py"}))
    assert found["os"] == {
        "name": "os",
        "kind": "import",
        "path": "m.py",
        "line_start": 1,
        "line_end": 1,
    }
    assert found["collections.abc.Callable"]["kind"] == "import"
    assert found["sibling"]["kind"] == "import"
    assert found["Outer"]["kind"] == "class"
    assert (found["Outer"]["line_start"], found["Outer"]["line_end"]) == (8, 21)
    assert found["Outer.method"]["kind"] == "method"
    assert (found["Outer.method"]["line_start"], found["Outer.method"]["line_end"]) == (11, 14)
    assert found["Outer.method.deep"]["kind"] == "function"
    assert (found["Outer.method.deep"]["line_start"], found["Outer.method.deep"]["line_end"]) == (
        12,
        13,
    )
    assert found["Outer.amethod"]["kind"] == "method"
    assert found["Outer.Inner"]["kind"] == "class"
    assert found["Outer.Inner.go"]["kind"] == "method"
    assert found["top"]["kind"] == "function"
    assert (found["top"]["line_start"], found["top"]["line_end"]) == (24, 25)
    for name in ("conditional", "alternative", "guarded", "handler", "last"):
        assert found[name]["kind"] == "function"


def test_decorator_line_is_not_the_class_start(ws):
    found = by_name(run(ws, "list_symbols", {"path": "m.py"}))
    assert found["Outer"]["line_start"] == 8
    viewed = run(ws, "view_symbol", {"path": "m.py", "name": "Outer"})
    assert viewed["line_start"] == 8
    assert viewed["source"].splitlines()[0] == "@labelled"
    assert viewed["source"].splitlines()[1] == "class Outer:"
    assert viewed["source"].splitlines()[-1] == "            pass"


def test_syntax_errors_are_reported_and_indexing_continues(ws):
    result = run(ws, "list_symbols", {})
    errors = {e["path"]: e for e in result["syntax_errors"]}
    assert set(errors) == {"bad.py"}
    assert errors["bad.py"]["line"] == 1 and errors["bad.py"]["message"]
    direct = run(ws, "list_symbols", {"path": "nul.py"})
    assert direct["symbols"] == [] and direct["syntax_errors"][0]["path"] == "nul.py"
    assert direct["syntax_errors"][0]["line"] == 1
    assert "m.py" in {s["path"] for s in result["symbols"]}
    assert all(s["path"] != "notes.txt" for s in result["symbols"])


def test_list_symbols_single_and_missing_path(ws):
    assert run(ws, "list_symbols", {"path": "bad.py"})["symbols"] == []
    assert fail(ws, "list_symbols", {"path": "nope"}).startswith("path not found")
    assert run(ws, "list_symbols", {"path": "latin.py"}) == {"symbols": [], "syntax_errors": []}


def test_view_symbol_qualified_bare_and_nested(ws):
    nested = run(ws, "view_symbol", {"path": "m.py", "name": "deep"})
    assert nested["name"] == "Outer.method.deep"
    assert nested["source"] == "        def deep():\n            return 1"
    assert run(ws, "view_symbol", {"path": "m.py", "name": "Outer.Inner.go"})["kind"] == "method"
    asynchronous = run(ws, "view_symbol", {"path": "m.py", "name": "top"})
    assert asynchronous["source"] == "async def top():\n    pass"


def test_view_symbol_ambiguous_missing_and_unparsable(ws):
    assert "ambiguous" in fail(ws, "view_symbol", {"path": "m.py", "name": "twin"})
    assert run(ws, "view_symbol", {"path": "m.py", "name": "dup"})["kind"] == "function"
    assert run(ws, "view_symbol", {"path": "m.py", "name": "Other.dup"})["kind"] == "method"
    assert "no symbol" in fail(ws, "view_symbol", {"path": "m.py", "name": "Nope"})
    assert "no symbol" in fail(ws, "view_symbol", {"path": "m.py", "name": "os"})
    message = fail(ws, "view_symbol", {"path": "bad.py", "name": "f"})
    assert "does not parse" in message and "line 1" in message
    assert "line_start" not in message
    assert "cannot read" in fail(ws, "view_symbol", {"path": "latin.py", "name": "f"})
    assert fail(ws, "view_symbol", {"path": "nope.py", "name": "f"}).startswith("not a file")
    assert fail(ws, "view_symbol", {"path": ".", "name": "f"}).startswith("not a file")


def test_parse_source_reports_value_error_and_default_line():
    tree, evidence = symbols.parse_source("x.py", "a = 1\x00")
    assert tree is None and evidence.line == 1
    tree, evidence = symbols.parse_source("x.py", "x = (\n")
    assert tree is None and evidence.path == "x.py" and evidence.line >= 1
