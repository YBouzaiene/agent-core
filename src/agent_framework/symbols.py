"""Python symbol indexing with the ast module: imports, classes, functions, methods."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import repository


@dataclass(frozen=True)
class SyntaxEvidence:
    path: str
    line: int
    message: str

    def as_record(self) -> dict[str, Any]:
        return {"path": self.path, "line": self.line, "message": self.message}


def parse_source(relative: str, text: str) -> tuple[ast.Module | None, SyntaxEvidence | None]:
    """Parse text; return the tree or the syntax evidence, never both."""

    try:
        return ast.parse(text), None
    except SyntaxError as error:
        line = error.lineno if error.lineno and error.lineno > 0 else 1
        return None, SyntaxEvidence(relative, line, error.msg or "syntax error")
    except ValueError as error:
        return None, SyntaxEvidence(relative, 1, str(error) or "source cannot be parsed")


def _record(name: str, kind: str, path: str, node: ast.AST) -> dict[str, Any]:
    return {
        "name": name,
        "kind": kind,
        "path": path,
        "line_start": node.lineno,  # type: ignore[attr-defined]
        "line_end": node.end_lineno or node.lineno,  # type: ignore[attr-defined]
    }


def _walk(body: list[ast.stmt], path: str, prefix: str, in_class: bool, out: list) -> None:
    for node in body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                out.append(_record(alias.name, "import", path, node))
        elif isinstance(node, ast.ImportFrom):
            module = "." * node.level + (node.module or "")
            for alias in node.names:
                out.append(_record(f"{module}.{alias.name}".lstrip("."), "import", path, node))
        elif isinstance(node, ast.ClassDef):
            name = prefix + node.name
            out.append(_record(name, "class", path, node))
            _walk(node.body, path, name + ".", True, out)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            name = prefix + node.name
            out.append(_record(name, "method" if in_class else "function", path, node))
            _walk(node.body, path, name + ".", False, out)
        else:
            for field in ("body", "orelse", "finalbody"):
                inner = getattr(node, field, None)
                if isinstance(inner, list) and inner and isinstance(inner[0], ast.stmt):
                    _walk(inner, path, prefix, in_class, out)
            for handler in getattr(node, "handlers", []):
                _walk(handler.body, path, prefix, in_class, out)


def index_file(relative: str, text: str) -> tuple[list[dict[str, Any]], SyntaxEvidence | None]:
    tree, evidence = parse_source(relative, text)
    if tree is None:
        return [], evidence
    symbols: list[dict[str, Any]] = []
    _walk(tree.body, relative, "", False, symbols)
    return symbols, None


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None


def list_symbols(workspace: Path, scope: Path) -> dict[str, Any]:
    """Index every Python file at or below scope; report files that do not parse."""

    root = workspace.resolve()
    if scope.is_file():
        files = [(scope.relative_to(root).as_posix(), scope)]
    else:
        files = [(rel, p) for rel, p in repository.iter_files(workspace, scope)]
    symbols: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for relative, path in sorted(files):
        if not relative.endswith(".py"):
            continue
        text = _read(path)
        if text is None:
            continue
        found, evidence = index_file(relative, text)
        symbols.extend(found)
        if evidence is not None:
            errors.append(evidence.as_record())
    return {"symbols": symbols, "syntax_errors": errors}


class SymbolProblem(Exception):
    """A view_symbol failure: kind is not_found, ambiguous or syntax_error."""

    def __init__(self, kind: str, message: str, evidence: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.evidence = evidence


def _first_line(node: ast.AST) -> int:
    decorators = getattr(node, "decorator_list", [])
    return min([node.lineno, *[d.lineno for d in decorators]])  # type: ignore[attr-defined]


def view_symbol(workspace: Path, target: Path, name: str) -> dict[str, Any]:
    """Return the record and source of one definition, or raise SymbolProblem."""

    relative = target.relative_to(workspace.resolve()).as_posix()
    text = _read(target)
    if text is None:
        raise SymbolProblem("not_found", f"cannot read {relative} as UTF-8 text")
    tree, evidence = parse_source(relative, text)
    if tree is None:
        assert evidence is not None
        raise SymbolProblem(
            "syntax_error",
            f"{relative} does not parse: line {evidence.line}: {evidence.message}",
            evidence.as_record(),
        )
    records: list[dict[str, Any]] = []
    _walk(tree.body, relative, "", False, records)
    wanted = [r for r in records if r["kind"] != "import"]
    exact = [r for r in wanted if r["name"] == name]
    matches = exact or [r for r in wanted if r["name"].rsplit(".", 1)[-1] == name]
    if not matches:
        raise SymbolProblem("not_found", f"no symbol {name!r} in {relative}")
    if len(matches) > 1:
        names = ", ".join(r["name"] for r in matches)
        raise SymbolProblem("ambiguous", f"{name!r} is ambiguous in {relative}: {names}")
    record = matches[0]
    node = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
        and n.lineno == record["line_start"]
        and n.name == record["name"].rsplit(".", 1)[-1]
    )
    lines = text.splitlines()
    first = _first_line(node)
    source = "\n".join(lines[first - 1 : record["line_end"]])
    return {**record, "source": source}
