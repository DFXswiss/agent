"""The mark of the reader of the lists (`agent_hub.pulls.lists.READER`, ADR-2784 point 7): it changes with every rule
that turns GitHub's answer into rows, so a hub with other rules reads each list once more.

The rules are the source of `STARTS` and of everything of the hub's own code they use, over all modules, without the
docstrings of the functions. Whoever changes one of them gets the new value of `READER` from the failing test."""

from __future__ import annotations

import ast
import hashlib
import symtable
from functools import cache
from pathlib import Path

import pytest

from agent_hub.pulls import lists

SOURCES = Path(lists.__file__).parents[2]
LISTS, ENTRIES = "agent_hub.pulls.lists", "agent_hub.pulls.list_entries"
STARTS = (("agent_hub.pulls.graphql", "parse_lists"), (LISTS, "read"))
"""What `agent_hub.pulls.reader` calls between GitHub's answer and the write."""

Place = tuple[str, str]
"""A module and a name on its top level."""


def _file(module: str) -> Path | None:
    place = SOURCES / module.replace(".", "/")
    return next((file for file in (place.with_suffix(".py"), place / "__init__.py") if file.is_file()), None)


def _kept(lines: list[str], node: ast.stmt) -> tuple[str, str]:
    """The source of a statement without its docstring, and whole."""
    first = min([node.lineno, *(one.lineno for one in getattr(node, "decorator_list", []))])
    last = node.end_lineno or node.lineno
    said = range(0)
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) and ast.get_docstring(node) is not None:
        said = range(node.body[0].lineno, (node.body[0].end_lineno or 0) + 1)
    own = [line for number, line in enumerate(lines[first - 1 : last], first) if number not in said]
    return "\n".join(own), "\n".join(lines[first - 1 : last])


@cache
def _module(module: str) -> tuple[dict[str, list[tuple[str, str]]], dict[str, Place]]:
    """The statements of the top level by the names they set, and what the module takes from the hub's own code."""
    file = _file(module)
    text = "" if file is None else file.read_text(encoding="utf-8")
    set_here: dict[str, list[tuple[str, str]]] = {}
    beside: dict[str, Place] = {}
    for node in ast.parse(text).body:
        if isinstance(node, ast.ImportFrom):
            if (node.module or "").startswith("agent_hub"):
                beside |= {one.asname or one.name: (str(node.module), one.name) for one in node.names}
            continue
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names = {node.name}
        else:
            names = {one.id for one in ast.walk(node) if isinstance(one, ast.Name) and isinstance(one.ctx, ast.Store)}
        for name in names:
            set_here.setdefault(name, []).append(_kept(text.splitlines(), node))
    return set_here, beside


def _used(source: str) -> set[str]:
    """The names of the module a statement uses, none of a function's own ones."""
    tables = [symtable.symtable(source, "rule", "exec")]
    found: set[str] = set()
    for table in tables:
        whole = table.get_type() == "module"
        found |= {one.get_name() for one in table.get_symbols() if whole or one.is_global()}
        tables += table.get_children()
    return found


def rules() -> dict[Place, str]:
    found: dict[Place, str] = {}
    waiting: list[Place] = list(STARTS)
    while waiting:
        module, name = waiting.pop()
        if (module, name) in found:
            continue
        set_here, beside = _module(module)
        if name not in set_here:
            if name in beside:
                waiting.append(beside[name])
            continue
        found[module, name] = "\n".join(own for own, _whole in set_here[name])
        for _own, source in set_here[name]:
            waiting += [(module, used) for used in _used(source)]
            for one in ast.walk(ast.parse(source)):
                if isinstance(one, ast.Attribute) and isinstance(one.value, ast.Name) and one.value.id in beside:
                    waiting.append((".".join(beside[one.value.id]), one.attr))
    return found


def digest(found: dict[Place, str]) -> str:
    text = "\n".join(f"{module}.{name}\n{found[module, name]}" for module, name in sorted(found))
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def test_the_mark_of_the_reader_is_the_one_of_its_rules() -> None:
    now = digest(rules())
    assert now == lists.READER, f'the reader of the lists changed: set READER = "{now}" in agent_hub/pulls/lists.py'


@pytest.mark.parametrize(
    "place",
    [
        (LISTS, "read"),
        (LISTS, "texts"),
        (LISTS, "parse"),
        (LISTS, "_row"),
        (LISTS, "_columns"),
        (LISTS, "HEADERS"),
        (LISTS, "MAX_ROWS"),
        (LISTS, "MAX_FILES"),
        (LISTS, "Row"),
        (LISTS, "_UNTIL"),
        (ENTRIES, "TIMES"),
        (ENTRIES, "_milliseconds"),
        (ENTRIES, "_one"),
        (ENTRIES, "CLOCKS"),
        ("agent_hub.pulls.derive", "storable"),
        ("agent_hub.pulls.graphql", "_entry_texts"),
    ],
    ids=".".join,
)
def test_a_changed_rule_changes_the_mark(place: Place) -> None:
    """Of every kind of rule one: a function, a constant and a class of the reader, of the entries, of a helper beside
    it and of the parser of GitHub's answer."""
    found = rules()
    assert digest({**found, place: found[place] + "  # changed"}) != digest(found)


def test_what_reads_no_list_does_not_move_the_mark() -> None:
    """The writes of the rows, and what the scripts alone use of the entries."""
    assert not rules().keys() & {(LISTS, "write"), (LISTS, "see"), (LISTS, "READER"), (ENTRIES, "write")}
