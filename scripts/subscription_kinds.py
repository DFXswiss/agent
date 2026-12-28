"""Find the places that treat one kind of subscription apart from the others (ADR-3383).

`contracts/subscriptions/kinds.json` is the one registry of the kinds, and the only place that may name one. This
script scans the platform's code (`ROOTS`) for everything else that names or singles out a kind:

- `kind`: a registered kind in a string, in SQL text, in a catalog key or as an object key;
- `built`: a kind put together from its parts (`f"{family}_subscription"`);
- `alias`: a use of a constant that holds some of the registered kinds, but not all of them, also through imports;
- `provider`: a comparison with the family, the agent program or the agent name of some kinds, but not of all, and a
  table with such keys;
- `value`: such a name in a list of allowed values (`Literal`, a union of texts, the choices of a command), as a default
  (of an argument, a class field, an option, a lookup, `or`, a conditional expression) or, in a script, as a field;
- `term`: a code or field name that means one kind (`first_program_only`, `program_records`);
- `text`: a text that calls a kind "first program", "second program" or "program record".

Comments and docstrings decide nothing and are not scanned. Excluded by rule, never by an entry (`excluded`): applied
SQL migrations, raise files and records of contract changes, which are immutable history; generated files, which say
so in their first lines; and the shipped copies of a contract. `contracts/` itself is not scanned, since a schema has
to list its values.

What is still to be repaired stands in the allow-list `tests/platform/subscription_kinds/<owner>/`, one file per
source file with the number of places of each shape. The names of functions and constants do not count, so a move or a
rename inside a file changes nothing. The check fails on what the branch itself added: more places of a shape in a file
than its entry allows and also more than the merge base with `origin/develop` has. Above the list alone is a hint, so
two pull requests that pass one by one never turn develop, or the branch of somebody else, red together. When the
merge base cannot be read the list alone decides, and the output says why. Fewer places than listed are a hint as
well. The list only shrinks: one that allows more than the list of the merge base fails (`growth`), so nobody lists
the place they add.

`make platform-lint` runs this script, so it is part of the static checks of every pull request.

    python3 scripts/subscription_kinds.py            # what this branch added or listed anew fails, the rest is a hint
    python3 scripts/subscription_kinds.py --all      # every place found, with its line
    python3 scripts/subscription_kinds.py --shrink   # takes repaired places off the allow-list; it never adds one
"""

from __future__ import annotations

import ast
import io
import json
import os
import re
import signal
import subprocess
import sys
import time
from bisect import bisect_left
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path, PurePosixPath
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = "contracts/subscriptions/kinds.json"
PACKAGES = ("src/agent_hub", "src/agent_runner")
"""The packages that ship a byte copy of the registry (`subscription_kinds.json`) and the same reader of it
(`subscription_kinds.py`): neither may import the other."""
TWIN = "web/src/core/subscriptions/kinds.ts"
"""The registry of the web client, a typed module that a test keeps equal to `REGISTRY`."""
ROOTS = ("src/agent_hub", "src/agent_runner", "src/agent_platform", "src/agent_guest", "web/src")
"""The platform's code. The legacy packages (`agent_cli`, `agent_core`) know no subscription record, and
`agent_doubles` imitates the providers for tests."""
AREAS = ("contracts", *ROOTS)
"""Every folder the scan reads. The platform check `static` starts for a change of any of them (`STATIC_PATHS` of
`scripts/agent_ci_check.py`; `tests/platform/test_agent_ci_check.py` compares the two)."""
SUFFIXES = frozenset({".py", ".ts", ".tsx", ".json", ".md", ".sql"})
ALLOW_LIST = "tests/platform/subscription_kinds"
CHECK = "scripts/subscription_kinds.py"
"""This script: a merge base without it is from before the allow-list."""
SHRINK = "python3 scripts/subscription_kinds.py --shrink"
BASE_REF = "origin/develop"
FETCH = ("fetch", "--quiet", "--no-tags")
FETCH_SECONDS = 60.0
"""How long one git command that may fetch for the merge base takes at most; then the allow-list alone decides."""
FETCH_ATTEMPTS = 3
"""How often a git command that fetches for the merge base runs at most: a fetch in GitHub Actions fails now and then
for a reason of the network that a later attempt no longer meets."""
FETCH_PAUSES = (5.0, 15.0)
"""The pause before the second and before every further attempt."""
REPEAT_SECONDS = 140.0
"""How long all repeats of one comparison with the merge base take together at most, pauses included: two of one
command (5 + 60 + 15 + 60 s). The part `platform` of platform-pr-check, which runs the check in its static step, took
308 s at its longest and is ended after 10 minutes."""
STDERR_CHARS = 300
"""How much of the error output of a failed git command its reason quotes, from the end."""
OWNERS = {
    "part-a": "choosing, placing and running sessions, and quota",
    "part-b": "personal subscriptions, login, renewal and the shape of the API",
    "part-c": "value overview, hourly chart #3385, web texts #3386 and audit #3387",
    "part-d": "the records of an organization's subscriptions, #3322, #3327 and #3329",
}
"""Who repairs the places of a directory of the allow-list."""
FIELDS = ("kind", "family", "program", "agent", "api_key_kind", "name")
KIND = re.compile(r"[a-z]+(?:_[a-z]+)*_subscription")
"""The form of a kind: the scan finds a kind put together from its parts by its ending."""
PROVIDER_FIELDS = ("family", "program", "agent")
OTHER_PROVIDERS = frozenset({"google", "openrouter", "antigravity-cli", "agy"})
"""The providers without a registered kind. An object of a script is a table of providers when each of its keys is
one of them or of the registry; the colour `claude` of a theme makes none."""

TERM = re.compile(
    r"(?<![a-z])(?:first|second)_program|(?<![a-z])program_records?(?![a-z])|(?<![a-z])org_program(?![a-z])"
)
"""A code, field or switch name that means one kind."""
TEXT = re.compile(
    r"\b(?:first|second)[ -](?:agent )?programs?\b|\bprogram records?\b"
    r"|\b(?:erste[nrs]?|zweite[nrs]?) (?:Agent(?:en)?-?)?Programm(?:s|e|en)?\b|\bProgramm-?Datens[aä]tz",
    re.IGNORECASE,
)
STATEMENT = re.compile(r"\s*(?:SELECT|INSERT|UPDATE|DELETE|WITH)\b")
"""A whole SQL statement: naming the kind there is the finding, and running the statement is none of its own."""
SHAPES = ("kind", "built", "alias", "provider", "value", "term", "text")
"""The shapes of a finding (module docstring), which an entry of the allow-list counts."""
HISTORY = ("/migrations/", "/runner_raises/", "/contract_changes/")
"""Folders of files that are never changed after their merge."""
GENERATED = re.compile(r"generated[^\n]{0,40}do not edit", re.IGNORECASE)
LOOKUPS = {"get": 2, "pop": 2, "setdefault": 2, "getattr": 3}
"""The calls whose last argument is a default, with their number of arguments then."""
WRAPPERS = frozenset({"frozenset", "set", "tuple", "list", "sorted", "join"})
"""The calls that loop over their argument, so a set of a table holds its keys; `join` puts a text together."""
COPIES = frozenset({"dict", "MappingProxyType"})


@dataclass(frozen=True)
class Registry:
    """The entries of the registry, in its order."""

    entries: tuple[Mapping[str, str], ...]

    @cached_property
    def kinds(self) -> tuple[str, ...]:
        return tuple(entry["kind"] for entry in self.entries)

    @cached_property
    def marks(self) -> dict[str, str]:
        """The family, program and agent names, each with its kind."""
        return {entry[name]: entry["kind"] for entry in self.entries for name in PROVIDER_FIELDS}

    @cached_property
    def pattern(self) -> re.Pattern[str]:
        return re.compile(rf"(?<![\w$])(?:{'|'.join(self.kinds)})(?![\w$])")

    def named(self, text: str) -> frozenset[str]:
        """The kinds a text names as whole words."""
        return frozenset(self.pattern.findall(text)) if "_subscription" in text else frozenset()

    def some(self, found: Iterable[str]) -> bool:
        """Whether these are some of the kinds, but not all of them."""
        kinds = set(found)
        return bool(kinds) and len(kinds) < len(self.kinds)

    def shown(self, values: Iterable[str]) -> str:
        """The family, program and agent names among `values`."""
        return ",".join(sorted(set(values) & self.marks.keys()))

    def providers(self, values: Iterable[str]) -> frozenset[str]:
        """The kinds whose family, program or agent name is one of `values`."""
        return frozenset(self.marks[value] for value in values if value in self.marks)


@dataclass(frozen=True)
class Found:
    source: str
    where: str
    shape: str
    what: str
    line: int

    def __str__(self) -> str:
        return f"{self.source}:{self.line}: {self.where} | {self.shape} | {self.what}"


def load_registry(root: Path = ROOT) -> Registry:
    return registry_of((root / REGISTRY).read_bytes())


def registry_of(document: bytes) -> Registry:
    return Registry(tuple(json.loads(document)["kinds"]))


def registry_problems(root: Path = ROOT) -> list[str]:
    """What is wrong with the registry itself or with a shipped copy of it. `web/tests/core/subscriptions/kinds.test.ts`
    compares the twin of the web."""
    problems: list[str] = []
    entries = load_registry(root).entries
    for number, entry in enumerate(entries):
        if tuple(entry) != FIELDS or not all(isinstance(value, str) and value for value in entry.values()):
            problems.append(f"{REGISTRY}: entry {number} does not hold exactly the texts {', '.join(FIELDS)}")
        elif not KIND.fullmatch(entry["kind"]):
            problems.append(f"{REGISTRY}: {entry['kind']} is no name of the form <provider>_subscription")
    for name in FIELDS:
        values = [entry.get(name) for entry in entries]
        problems += [f"{REGISTRY}: two entries with the {name} {value}" for value in values if values.count(value) > 1][
            :1
        ]
    for package in PACKAGES:
        if (root / package / "subscription_kinds.json").read_bytes() != (root / REGISTRY).read_bytes():
            problems.append(f"{package}/subscription_kinds.json is no byte copy of {REGISTRY}")
    readers = {(root / package / "subscription_kinds.py").read_bytes() for package in PACKAGES}
    if len(readers) > 1:
        problems.append(f"the readers subscription_kinds.py of {' and '.join(PACKAGES)} differ")
    return problems


def excluded(source: str, text: str, copied: bool) -> bool:
    """The rule for what is no place to repair (module docstring); `copied` says that `contracts/` holds the same
    bytes."""
    if source == TWIN or any(folder in source for folder in HISTORY):
        return True
    return copied or bool(GENERATED.search(text[:600]))


def relevant(
    registry: Registry, texts: Mapping[str, str], holders: Callable[[Mapping[str, str]], Iterable[str]]
) -> dict[str, str]:
    """The modules that can hold a finding, so the others need no parsing: those whose text shows a kind, a provider,
    a term or a word for one kind, and those that name a constant holding one. `holders` gives the constants of some
    modules that name a kind or a provider."""
    marks = "|".join(re.escape(mark) for mark in registry.marks)
    seed = re.compile(rf"_subscription\b|['\"`](?:{marks})['\"`]|\b(?:{marks}):|{TERM.pattern}")
    chosen = {name for name, text in texts.items() if seed.search(text) or TEXT.search(text)}
    words = {name: frozenset(re.findall(r"[\w$]+", text)) for name, text in texts.items() if name not in chosen}
    known: set[str] = set()
    while new := set(holders({name: texts[name] for name in texts if name in chosen})) - known:
        known |= new
        reached = {name for name, used in words.items() if used & new}
        chosen |= reached
        words = {name: used for name, used in words.items() if name not in reached}
    return {name: text for name, text in texts.items() if name in chosen}


# --- Python -----------------------------------------------------------------------------------------------------------


@dataclass
class Module:
    """What a module binds at its top level: its constants and its imports."""

    tree: ast.Module
    constants: dict[str, ast.expr] = field(default_factory=dict)
    imports: dict[str, tuple[str, str | None]] = field(default_factory=dict)


def bound(target: ast.expr, value: ast.expr) -> Iterator[tuple[str, ast.expr]]:
    """Each name an assignment binds with its value (`A = 1`, `A, B = 1, 2`)."""
    if isinstance(target, ast.Name):
        yield target.id, value
    elif isinstance(target, ast.Tuple) and isinstance(value, ast.Tuple) and len(target.elts) == len(value.elts):
        for name, part in zip(target.elts, value.elts, strict=True):
            yield from bound(name, part)


def module_of(name: str, text: str) -> Module:
    """`name` is the dotted name of the module, which a relative import starts from."""
    module = Module(ast.parse(text))
    for node in ast.walk(module.tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    module.imports[alias.asname] = (alias.name, None)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                base = ".".join([*name.split(".")[: -node.level], *([base] if base else [])])
            for alias in node.names:
                module.imports[alias.asname or alias.name] = (base, alias.name)
    for statement in module.tree.body:
        if isinstance(statement, ast.Assign):
            for target in statement.targets:
                module.constants.update(bound(target, statement.value))
        elif isinstance(statement, ast.AnnAssign) and statement.value and isinstance(statement.target, ast.Name):
            module.constants[statement.target.id] = statement.value
    return module


class Python:
    """The modules of the scan, by dotted name, and what a constant of one of them holds."""

    def __init__(self, texts: Mapping[str, str], parsed: dict[str, Module] | None = None) -> None:
        """`parsed` keeps the modules of an earlier scan of the same texts."""
        parsed = {} if parsed is None else parsed
        for name, text in texts.items():
            if name not in parsed:
                parsed[name] = module_of(name, text)
        self.modules = {name: parsed[name] for name in texts}
        self._held: dict[tuple[str, str], frozenset[str]] = {}

    def constant(self, module: str, name: str) -> frozenset[str]:
        """The strings the constant `name` of `module` holds, followed through its imports."""
        key = (module, name)
        if key not in self._held:
            self._held[key] = frozenset()  # a cycle holds nothing
            found = self.modules.get(module)
            if found is None:
                return frozenset()
            if name in found.constants:
                self._held[key] = self.strings(module, found.constants[name])
            elif name in found.imports:
                base, attribute = found.imports[name]
                self._held[key] = self.constant(base, attribute) if attribute else frozenset()
        return self._held[key]

    def holders(self, registry: Registry) -> Iterator[str]:
        """The constants that name a kind or a provider."""
        for module, found in self.modules.items():
            for name in found.constants:
                held = self.constant(module, name)
                if registry.providers(held) or any(registry.named(text) for text in held):
                    yield name

    def strings(self, module: str, node: ast.expr | None) -> frozenset[str]:
        """The strings an expression holds, as far as it is made of constants."""
        if isinstance(node, ast.Constant):
            return frozenset({node.value}) if isinstance(node.value, str) else frozenset()
        if isinstance(node, ast.Name | ast.Attribute):
            return self._named(module, node)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Sub):
            return self.strings(module, node.left) - self.strings(module, node.right)
        if isinstance(node, ast.JoinedStr):
            return frozenset({"".join(" ".join(sorted(self.strings(module, part))) for part in node.values)})
        parts: Sequence[ast.expr | None] = ()
        if isinstance(node, ast.BinOp):
            parts = (node.left, node.right)
        elif isinstance(node, ast.Tuple | ast.List | ast.Set):
            parts = node.elts
        elif isinstance(node, ast.Dict):
            parts = (*node.keys, *node.values)
        elif isinstance(node, ast.FormattedValue | ast.Starred):
            parts = (node.value,)
        elif isinstance(node, ast.Call) and called(node.func) in COPIES:
            parts = node.args
        elif isinstance(node, ast.Call) and called(node.func) in WRAPPERS:
            return frozenset[str]().union(*(self.iterated(module, part) for part in node.args))
        elif isinstance(node, ast.Subscript):
            module, row = self.defined(module, node)
            parts = (row,)
        return frozenset[str]().union(*(self.strings(module, part) for part in parts))

    def iterated(self, module: str, node: ast.expr) -> frozenset[str]:
        """The strings a loop over an expression meets: of a table its keys alone, of a generator
        (`repr(kind) for kind in KINDS`) what it loops over."""
        if isinstance(node, ast.GeneratorExp):
            return frozenset[str]().union(*(self.iterated(module, loop.iter) for loop in node.generators))
        if rows := self.rows(module, node):
            return frozenset[str]().union(*(self.strings(place, key) for place, key, _value in rows))
        return self.strings(module, node)

    def rows(self, module: str, node: ast.expr, steps: int = 8) -> list[tuple[str, ast.expr, ast.expr]]:
        """The rows of a constant table, each with the module it is written in, a later one of the same key last: of a
        table by itself, wrapped by one of `COPIES`, joined with `|` or taken in by `**`. Nothing for anything else."""
        place, table = self.defined(module, node, steps)
        if isinstance(table, ast.Dict):
            found: list[tuple[str, ast.expr, ast.expr]] = []
            for key, value in zip(table.keys, table.values, strict=True):
                found += [(place, key, value)] if key else self.rows(place, value, steps - 1)
            return found
        parts: Sequence[ast.expr] = ()
        if isinstance(table, ast.Call) and called(table.func) in COPIES:
            parts = table.args
        elif isinstance(table, ast.BinOp) and isinstance(table.op, ast.BitOr):
            parts = (table.left, table.right)
        return [row for part in parts for row in self.rows(place, part, steps - 1)]

    def defined(self, module: str, node: ast.expr, steps: int = 8) -> tuple[str, ast.expr | None]:
        """What a name or a lookup in a constant table (`KINDS[FAMILY]["subscription"]`) stands for, with the module it
        is written in; nothing when a key is no constant. `steps` ends a cycle."""
        found = self.modules.get(module)
        if found is None or steps == 0:
            return module, None
        if isinstance(node, ast.Name) and node.id in found.constants:
            return self.defined(module, found.constants[node.id], steps - 1)
        if isinstance(node, ast.Name):
            package, attribute = found.imports.get(node.id, ("", None))
            return self.defined(package, ast.Name(attribute or ""), steps - 1)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            package, attribute = found.imports.get(node.value.id, ("", None))
            package = f"{package}.{attribute}" if attribute else package
            return self.defined(package, ast.Name(node.attr), steps - 1)
        if isinstance(node, ast.Subscript):
            keys = self.strings(module, node.slice)
            rows = reversed(self.rows(module, node.value, steps - 1)) if len(keys) == 1 else ()
            row = next(((place, value) for place, key, value in rows if self.strings(place, key) == keys), None)
            return self.defined(*row, steps - 1) if row else (module, None)
        return module, node

    def _named(self, module: str, node: ast.Name | ast.Attribute) -> frozenset[str]:
        if isinstance(node, ast.Name):
            return self.constant(module, node.id)
        found = self.modules[module].imports.get(node.value.id) if isinstance(node.value, ast.Name) else None
        if found is None:
            return frozenset()
        package, attribute = found
        return self.constant(f"{package}.{attribute}" if attribute else package, node.attr)


def python_docstrings(tree: ast.Module) -> set[int]:
    """The IDs of the string nodes that only document: every string that is a statement of its own."""
    return {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)
    }


class PythonScan:
    """The findings of one Python module."""

    def __init__(self, registry: Registry, python: Python, module: str, source: str) -> None:
        self.registry, self.python, self.module, self.source = registry, python, module, source
        self.found: list[Found] = []
        self.silent = python_docstrings(python.modules[module].tree)

    def run(self) -> list[Found]:
        for statement in self.python.modules[self.module].tree.body:
            self.visit(statement, "")
        return self.found

    def add(self, node: ast.AST, where: str, shape: str, what: str) -> None:
        self.found.append(Found(self.source, where or "(module)", shape, what, getattr(node, "lineno", 0)))

    def visit(self, node: ast.AST, where: str) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            where = f"{where}.{node.name}" if where else node.name
        elif not where and isinstance(node, ast.Assign | ast.AnnAssign):
            target = node.targets[0] if isinstance(node, ast.Assign) else node.target
            where = ",".join(name.id for name in ast.walk(target) if isinstance(name, ast.Name))
        self.judge(node, where)
        self.judge_values(node, where)
        if isinstance(node, ast.Import | ast.ImportFrom):
            return
        for child in ast.iter_child_nodes(node):
            self.visit(child, where)

    def judge(self, node: ast.AST, where: str) -> None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in self.silent:
            for shape, what in texts_of(self.registry, node.value):
                self.add(node, where, shape, what)
        elif isinstance(node, ast.JoinedStr):
            if any(
                isinstance(part, ast.Constant) and str(part.value).startswith("_subscription") for part in node.values
            ):
                self.add(node, where, "built", "_subscription")
        elif isinstance(node, ast.Name | ast.Attribute) and isinstance(node.ctx, ast.Load):
            if self.one_kind(node):
                self.add(node, where, "alias", node.id if isinstance(node, ast.Name) else node.attr)
        elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load):
            # a row of a table of every kind; a table that is itself a finding is counted where it is named
            if self.one_kind(node) and not self.one_kind(node.value):
                self.add(node, where, "alias", ast.unparse(node))
        elif isinstance(node, ast.Compare):
            for side in (node.left, *node.comparators):
                self.provider(side, where, self.python.strings(self.module, side))
        elif isinstance(node, ast.MatchValue):
            self.provider(node, where, self.python.strings(self.module, node.value))
        elif isinstance(node, ast.Dict):
            keys = [self.python.strings(self.module, key) for key in node.keys if key is not None]
            self.provider(node, where, frozenset[str]().union(*keys))

    def one_kind(self, node: ast.expr) -> bool:
        """Whether the expression holds some of the kinds, but not all of them."""
        held = [text for text in self.python.strings(self.module, node) if not STATEMENT.match(text)]
        return self.registry.some(kind for text in held for kind in self.registry.named(text))

    def judge_values(self, node: ast.AST, where: str) -> None:
        """The names of providers `node` fixes: allowed values and defaults."""
        for value in listed_values(node):
            self.provider(value, where, self.python.strings(self.module, value), "value")
        for value in defaults(node):
            if isinstance(value, ast.Constant | ast.Name | ast.Attribute):
                names = self.python.strings(self.module, value)
                if len(names) == 1:  # a name, not a table or a command line that holds it
                    self.provider(value, where, names, "value")

    def provider(self, node: ast.AST, where: str, values: frozenset[str], shape: str = "provider") -> None:
        kinds = self.registry.providers(values)
        if self.registry.some(kinds):
            self.add(node, where, shape, self.registry.shown(values))


def called(node: ast.expr) -> str:
    """The last name of what is called or subscribed: `get` of `row.get`."""
    return node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ""


def listed_values(node: ast.AST) -> Iterator[ast.expr]:
    """The expressions of `node` that list the values allowed: the texts of a `Literal` and the choices of a command."""
    if isinstance(node, ast.Subscript) and called(node.value) == "Literal":
        yield node.slice
    elif isinstance(node, ast.Call):
        yield from (keyword.value for keyword in node.keywords if keyword.arg == "choices")


def defaults(node: ast.AST) -> Iterator[ast.expr]:
    """The expressions of `node` that stand in for a missing value: the default of an argument, a class field, an
    option or a lookup, the sides of an `or` and the branches of a conditional expression."""
    if isinstance(node, ast.arguments):
        yield from (value for value in (*node.defaults, *node.kw_defaults) if value is not None)
    elif isinstance(node, ast.ClassDef):
        for statement in node.body:
            if isinstance(statement, ast.Assign | ast.AnnAssign) and statement.value is not None:
                yield statement.value
    elif isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
        yield from node.values
    elif isinstance(node, ast.IfExp):
        yield from (node.body, node.orelse)
    elif isinstance(node, ast.Call):
        if len(node.args) == LOOKUPS.get(called(node.func)):
            yield node.args[-1]
        yield from (keyword.value for keyword in node.keywords if keyword.arg == "default")


def texts_of(registry: Registry, text: str) -> Iterator[tuple[str, str]]:
    """The shapes a text shows by itself: the kinds it names, the terms and the words for one kind."""
    for kind in sorted(registry.named(text)):
        yield "kind", kind
    for match in sorted({match.group(0) for match in TERM.finditer(text)}):
        yield "term", match
    for match in sorted({match.group(0).lower() for match in TEXT.finditer(text)}):
        yield "text", match


# --- TypeScript -------------------------------------------------------------------------------------------------------

TOKEN = re.compile(
    r"(?P<string>'(?:\\.|[^'\\\n])*'|\"(?:\\.|[^\"\\\n])*\")"
    r"|(?P<template>`(?:\\.|[^`\\])*`)"
    r"|(?P<name>[A-Za-z_$][\w$]*)"
    r"|(?P<sign>[=!]==?|=>|[^\s\w])"
)
COMMENT_OR_TEXT = re.compile(
    r"'(?:\\.|[^'\\\n])*'|\"(?:\\.|[^\"\\\n])*\"|`(?:\\.|[^`\\])*`"
    r"|(?<=[(,=:\[!&|?{};])(?P<gap>\s*)/(?![/*])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n\[])+/"
    r"|(?P<comment>//[^\n]*|/\*.*?\*/)",
    re.DOTALL,
)
DECLARED = re.compile(
    r"^(?:export )?(?:default )?(?:declare )?(?:async )?(?:const enum|const|let|function\*?|class|interface|type|enum) "
    r"(?P<name>[\w$]+)",
    re.MULTILINE,
)
CONSTANT = re.compile(r"^(?:export )?const (?P<name>[\w$]+)", re.MULTILINE)
IMPORTED = re.compile(
    r"^(?:import|export) (?:type )?(?:[\w$]+, )?\{(?P<names>[^}]*)\} from '(?P<path>[^']+)'", re.MULTILINE
)
NAMESPACE = re.compile(r"^import \* as (?P<name>[\w$]+) from '(?P<path>[^']+)'", re.MULTILINE)


@dataclass(frozen=True)
class Token:
    form: str
    text: str
    start: int

    @property
    def value(self) -> str:
        return self.text[1:-1] if self.form in {"string", "template"} else self.text


def without_comments(text: str) -> str:
    """The source with its comments blanked, so every offset and line stays."""

    def blank(match: re.Match[str]) -> str:
        if match.group("comment") is None:
            return match.group(0)
        return re.sub(r"[^\n]", " ", match.group(0))

    return COMMENT_OR_TEXT.sub(blank, text)


def tokens_of(code: str) -> list[Token]:
    return [Token(str(match.lastgroup), match.group(0), match.start()) for match in TOKEN.finditer(code)]


class Script:
    """One TypeScript module: its code without comments, its tokens, its declarations and its imports."""

    def __init__(self, source: str, text: str) -> None:
        self.source = source
        self.code = without_comments(text)
        self.tokens = tokens_of(self.code)
        self.starts = [token.start for token in self.tokens]
        self.constants = {match.group("name"): match.end() for match in CONSTANT.finditer(self.code)}
        self.declared = [(match.start(), match.group("name")) for match in DECLARED.finditer(self.code)]
        self.imports: dict[str, tuple[str, str]] = {}
        self.silent: list[tuple[int, int]] = []
        for match in IMPORTED.finditer(self.code):
            self.silent.append(match.span())
            for part in match.group("names").split(","):
                names = part.replace("type ", "").split(" as ")
                if names[0].strip():
                    self.imports[names[-1].strip()] = (match.group("path"), names[0].strip())
        self.namespaces = {match.group("name"): match.group("path") for match in NAMESPACE.finditer(self.code)}

    def where(self, offset: int) -> str:
        """The top-level declaration a place stands in."""
        before = [name for start, name in self.declared if start <= offset]
        return before[-1] if before else "(module)"

    def line(self, offset: int) -> int:
        return self.code.count("\n", 0, offset) + 1

    def near(self, index: int, count: int) -> list[str]:
        """The texts of `count` tokens from `index` on, empty beyond the ends."""
        size = len(self.tokens)
        return [self.tokens[at].text if 0 <= at < size else "" for at in range(index, index + count)]

    def fixed(self, index: int) -> bool:
        """Whether the token is the whole value of a field, a type, a branch or a default (`??`, `||`, `= value` of an
        argument), but no part of a union (`unions`) and no value of a constant or of an attribute."""
        *start, first, before = self.near(index - 6, 6)
        [after] = self.near(index + 1, 1)
        if after in {"|", ".", "(", "["} or (after == ":" and before != "?"):
            return False
        if before == "=":
            # `name = value` or `name: Type = value`, with what stands before the name
            opener = start[-3] if start[-1] == ":" else start[-1]
            return first != "" and opener in {"(", ",", "{", "type"}
        return before in {":", "?"} or (first, before) == ("|", "|")

    def asked(self, index: int) -> bool:
        """Whether the token is a named list that is asked for a value (`NAMES.includes(...)`)."""
        return self.near(index + 1, 3) == [".", "includes", "("]

    def unions(self) -> Iterator[tuple[int, frozenset[str]]]:
        """The types that list texts (`'a' | 'b'`), with their place."""
        at, size = 0, len(self.tokens)
        while at < size:
            end = at
            while end + 2 < size and self.near(end + 1, 1) == ["|"] and self.tokens[end + 2].form == "string":
                end += 2
            texts = frozenset(token.value for token in self.tokens[at : end + 1 : 2])
            sign, following = self.near(end + 1, 2)
            if self.tokens[at].form == "string" and (end > at or (sign == "|" and following not in {"|", ""})):
                yield self.tokens[at].start, texts
            at = end + 1

    def objects(self) -> Iterator[tuple[int, frozenset[str]]]:
        """The keys written as `key: value` of every pair of braces that has some, with its place."""
        stack: list[tuple[str, int, set[str]]] = []
        for index, token in enumerate(self.tokens):
            if token.text in {"(", "[", "{"}:
                stack.append((token.text, token.start, set()))
            elif token.text in {")", "]", "}"} and stack:
                _, start, keys = stack.pop()
                if keys:
                    yield start, frozenset(keys)
            elif stack and stack[-1][0] == "{" and token.form in {"name", "string"}:
                [before], [after] = self.near(index - 1, 1), self.near(index + 1, 1)
                if before in {"{", ","} and after == ":":
                    stack[-1][2].add(token.value)

    def constant(self, name: str) -> list[Token] | None:
        """The tokens of the value of a top-level constant, None for a function or no constant."""
        if name not in self.constants:
            return None
        rest = self.tokens[bisect_left(self.starts, self.constants[name]) :]
        depth, value = 0, None
        for position, token in enumerate(rest):
            if token.text in {"(", "[", "{", "<"}:
                depth += 1
            elif token.text in {")", "]", "}", ">"}:
                depth -= 1
            elif token.text == "=>":
                return None
            elif token.text == "=" and depth == 0 and value is None:
                value = position + 1
            elif token.text == ";" and depth == 0:
                return rest[value:position] if value is not None else None
        return None


class Scripts:
    """The TypeScript modules of the scan and what a constant of one of them holds."""

    def __init__(self, texts: Mapping[str, str], parsed: dict[str, Script] | None = None) -> None:
        """`parsed` keeps the modules of an earlier scan of the same texts."""
        parsed = {} if parsed is None else parsed
        for source, text in texts.items():
            if source not in parsed:
                parsed[source] = Script(source, text)
        self.modules = {source: parsed[source] for source in texts}
        self._held: dict[tuple[str, str], frozenset[str]] = {}

    def resolve(self, source: str, path: str) -> str | None:
        """The module a relative import names."""
        if not path.startswith("."):
            return None
        parts = source.split("/")[:-1]
        for step in path.split("/"):
            if step == "..":
                parts = parts[:-1]
            elif step != ".":
                parts = [*parts, step]
        base = "/".join(parts)
        return next(
            (
                name
                for name in (f"{base}.ts", f"{base}.tsx", f"{base}/index.ts", f"{base}/index.tsx")
                if name in self.modules
            ),
            None,
        )

    def held(self, source: str | None, name: str) -> frozenset[str]:
        """The strings the constant `name` of a module holds, followed through its imports."""
        if source is None:
            return frozenset()
        key = (source, name)
        if key not in self._held:
            self._held[key] = frozenset()  # a cycle holds nothing
            script = self.modules[source]
            value = script.constant(name)
            if value is not None:
                parts = [
                    frozenset({token.value}) if token.form in {"string", "template"} else self.held(source, token.text)
                    for token in value
                    if token.form != "sign"
                ]
                self._held[key] = frozenset[str]().union(*parts)
            elif name in script.imports:
                path, original = script.imports[name]
                self._held[key] = self.held(self.resolve(source, path), original)
        return self._held[key]

    def holders(self, registry: Registry) -> Iterator[str]:
        """The constants that name a kind or a provider."""
        for source, script in self.modules.items():
            for name in script.constants:
                held = self.held(source, name)
                if registry.providers(held) or any(registry.named(text) for text in held):
                    yield name

    def scan(self, registry: Registry, source: str) -> list[Found]:
        script = self.modules[source]
        found: list[Found] = []

        def add(offset: int, shape: str, what: str) -> None:
            found.append(Found(source, script.where(offset), shape, what, script.line(offset)))

        def values(token: Token, before: Token | None, first: Token | None) -> frozenset[str]:
            if token.form in {"string", "template"}:
                return frozenset({token.value})
            if token.form != "name":
                return frozenset()
            spread = first is not None and first.text == "."
            if before is not None and before.text == "." and not spread:
                path = script.namespaces.get(first.text) if first is not None else None
                return self.held(self.resolve(source, path), token.text) if path is not None else frozenset()
            return self.held(source, token.text)

        for place in (*words_of(registry, script.code), *lists_of(registry, script)):
            add(*place)
        padded: list[Token | None] = [None, None, *script.tokens, None, None]
        for index, token in enumerate(script.tokens, start=2):
            first, before, after = padded[index - 2], padded[index - 1], padded[index + 1]
            held = values(token, before, first)
            if token.form == "name" and not any(start <= token.start < end for start, end in script.silent):
                declares = before is not None and before.text in {"const", "let"}
                if not declares and registry.some(kind for text in held for kind in registry.named(text)):
                    add(token.start, "alias", token.text)
            signs = {side.text for side in (before, after) if side is not None}
            if signs & {"===", "!==", "==", "!=", "case"} and registry.some(registry.providers(held)):
                add(token.start, "provider", registry.shown(held))
            elif len(held) == 1 and script.fixed(index - 2) and registry.some(registry.providers(held)):
                add(token.start, "value", registry.shown(held))
            elif script.asked(index - 2) and registry.some(registry.providers(held)):
                add(token.start, "provider", registry.shown(held))
        return found


def words_of(registry: Registry, code: str) -> Iterator[tuple[int, str, str]]:
    """The kinds, terms and words for one kind in the code of a script: place, shape and what stands there."""
    for match in registry.pattern.finditer(code):
        yield match.start(), "kind", match.group(0)
    for match in TERM.finditer(code):
        yield match.start(), "term", match.group(0)
    for match in TEXT.finditer(code):
        yield match.start(), "text", match.group(0).lower()
    for match in re.finditer(r"\}_subscription\b", code):
        yield match.start(), "built", "_subscription"


def lists_of(registry: Registry, script: Script) -> Iterator[tuple[int, str, str]]:
    """The tables, types and lists of a script that name some providers, but not all: place, shape and names."""
    listed = [
        (start, "provider", keys) for start, keys in script.objects() if keys <= registry.marks.keys() | OTHER_PROVIDERS
    ]
    listed += [(start, "value", texts) for start, texts in script.unions()]
    for match in re.finditer(r"\[([^\[\]]*)\](?: as const)?\)?\.includes\(", script.code):
        texts = frozenset(token.value for token in tokens_of(match.group(1)) if token.form == "string")
        listed.append((match.start(), "provider", texts))
    for start, shape, names in listed:
        if registry.some(registry.providers(names)):
            yield start, shape, registry.shown(names)


# --- catalogs and other texts -----------------------------------------------------------------------------------------


def catalog_scan(registry: Registry, source: str, text: str) -> list[Found]:
    """A JSON file: its keys and its texts. A key may name a kind when the same key stands there for every kind, which
    is how a catalog holds the words of each."""
    found: list[Found] = []
    lines = text.splitlines()

    def add(key: str, shape: str, what: str) -> None:
        line = next((number for number, content in enumerate(lines, start=1) if json.dumps(key)[1:-1] in content), 0)
        found.append(Found(source, key, shape, what, line))

    def visit(value: Any, path: str) -> None:
        if isinstance(value, dict):
            for key, part in value.items():
                named = registry.named(key)
                complete = all(key.replace(kind, other) in value for kind in named for other in registry.kinds)
                for shape, what in texts_of(registry, key):
                    if shape != "kind" or not complete:
                        add(key, shape, what)
                visit(part, key)
        elif isinstance(value, list):
            for part in value:
                visit(part, path)
        elif isinstance(value, str):
            for shape, what in texts_of(registry, value):
                add(path, shape, what)

    visit(json.loads(text), "(file)")
    return found


def prose_scan(registry: Registry, source: str, text: str) -> list[Found]:
    """A Markdown file the platform ships, by the heading a line stands under."""
    found: list[Found] = []
    heading, fenced = "(top)", False
    for number, line in enumerate(text.splitlines(), start=1):
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif line.startswith("#") and not fenced:
            heading = line.lstrip("# ").strip()
        found += [Found(source, heading, shape, what, number) for shape, what in texts_of(registry, line)]
    return found


# --- the whole tree ---------------------------------------------------------------------------------------------------


def read_tree(root: Path) -> dict[str, bytes]:
    """The files of the working tree the scan reads, by their path from the root: the contracts and the code."""
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for area in AREAS
        for path in sorted((root / area).rglob("*"))
        if path.suffix in SUFFIXES and path.is_file()
    }


def chosen(files: Mapping[str, bytes]) -> dict[str, str]:
    """The scanned files among `files` with their texts."""
    contracts = {data for name, data in files.items() if name.startswith("contracts/") and name.endswith(".json")}
    texts = {name: data.decode("utf-8") for name, data in files.items() if not name.startswith("contracts/")}
    return {
        name: text
        for name, text in texts.items()
        if not excluded(name, text, name.endswith(".json") and files[name] in contracts)
    }


def sources(root: Path = ROOT) -> dict[str, str]:
    """The scanned files of the working tree with their texts, by their path from the root."""
    return chosen(read_tree(root))


def module_name(source: str) -> str:
    return source.removeprefix("src/").removesuffix(".py").removesuffix("/__init__").replace("/", ".")


def scan(registry: Registry, texts: Mapping[str, str]) -> list[Found]:
    """Every place of `texts` that names or singles out a kind."""
    modules: dict[str, Module] = {}
    pages: dict[str, Script] = {}
    python = Python(
        relevant(
            registry,
            {module_name(source): text for source, text in texts.items() if source.endswith(".py")},
            lambda some: Python(some, modules).holders(registry),
        ),
        modules,
    )
    scripts = Scripts(
        relevant(
            registry,
            {source: text for source, text in texts.items() if source.endswith((".ts", ".tsx"))},
            lambda some: Scripts(some, pages).holders(registry),
        ),
        pages,
    )
    found: list[Found] = []
    for source, text in texts.items():
        if source.endswith(".py"):
            if module_name(source) in python.modules:
                found += PythonScan(registry, python, module_name(source), source).run()
        elif source.endswith((".ts", ".tsx")):
            if source in scripts.modules:
                found += scripts.scan(registry, source)
        elif source.endswith(".json"):
            found += catalog_scan(registry, source, text)
        else:
            found += prose_scan(registry, source, text)
    return found


def counted(found: Iterable[Found]) -> dict[str, Counter[str]]:
    """Source -> how many places of each shape were found there."""
    counts: dict[str, Counter[str]] = {}
    for place in found:
        counts.setdefault(place.source, Counter())[place.shape] += 1
    return counts


# --- the allow-list ---------------------------------------------------------------------------------------------------


def entry_name(source: str) -> str:
    """The name of the entry of a source file: its path, with `__` for `/`."""
    return f"{source.replace('/', '__')}.json"


def load_allow_list(root: Path = ROOT) -> dict[str, dict[str, Any]]:
    """`<owner>/<file name>` -> the entry."""
    folder = root / ALLOW_LIST
    return {
        path.relative_to(folder).as_posix(): json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(folder.rglob("*.json"))
    }


def list_problems(entries: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """What breaks the form of the allow-list."""
    problems: list[str] = []
    seen: dict[str, str] = {}
    for name, entry in entries.items():
        owner, _, file = name.partition("/")
        if owner not in OWNERS:
            problems.append(f"{name}: no owner {owner}")
        if set(entry) != {"source", "why", "found"}:
            problems.append(f"{name}: the fields are source, why and found")
            continue
        if file != entry_name(entry["source"]):
            problems.append(f"{name}: the file of {entry['source']} is {entry_name(entry['source'])}")
        if not str(entry["why"]).strip():
            problems.append(f"{name}: no reason")
        if not entry["found"]:
            problems.append(f"{name}: no place left, delete the file")
        for shape, count in entry["found"].items():
            if shape not in SHAPES:
                problems.append(f"{name}: {shape} is no shape of a finding")
            if type(count) is not int or count < 1:
                problems.append(f"{name}: {shape}: {count!r} is no count")
        if entry["source"] in seen:
            problems.append(f"{name}: {entry['source']} stands in {seen[entry['source']]} as well")
        seen[entry["source"]] = name
    return problems


def listed(entries: Mapping[str, Mapping[str, Any]]) -> dict[str, Counter[str]]:
    """Source -> how many places of each shape its entry allows."""
    return {entry["source"]: Counter(entry["found"]) for entry in entries.values()}


def more(left: Mapping[str, Counter[str]], right: Mapping[str, Counter[str]]) -> list[tuple[str, str, int, int]]:
    """What `left` holds more often than `right`: source, shape and both numbers."""
    return [
        (source, shape, count, right.get(source, Counter())[shape])
        for source, shapes in sorted(left.items())
        for shape, count in sorted(shapes.items())
        if count > right.get(source, Counter())[shape]
    ]


def growth(base: Mapping[str, Mapping[str, Any]], head: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """What the list `head` allows beyond the list `base`: more in an entry, or more of a shape in all files together.
    A file `base` does not list takes what other entries give up, so a renamed or split file keeps its places."""
    before, after = listed(base), listed(head)
    totals = [{"all files": sum(lists.values(), Counter[str]())} for lists in (before, after)]
    rows = [row for row in more(after, before) if row[0] in before] + more(totals[1], totals[0])
    return [f"{source}: {shape} {count}, {there} at the base" for source, shape, count, there in rows]


def shrink(root: Path, found: Mapping[str, Counter[str]]) -> list[str]:
    """Take what is no longer found off the allow-list, and name the files changed; nothing is ever added."""
    changed: list[str] = []
    for name, entry in load_allow_list(root).items():
        here = found.get(entry["source"], Counter())
        kept = {shape: min(count, here[shape]) for shape, count in entry["found"].items() if here[shape]}
        if kept == entry["found"]:
            continue
        path = root / ALLOW_LIST / name
        if kept:
            write_entry(path, {**entry, "found": kept})
        else:
            path.unlink()
        changed.append(name)
    return changed


def write_entry(path: Path, entry: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entry, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


# --- the merge base with develop --------------------------------------------------------------------------------------


def git(root: Path, *args: str) -> bytes | None:
    """The output of a git command in `root`, None when it failed."""
    done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=False)
    return done.stdout if done.returncode == 0 else None


class NoBaseError(Exception):
    """Why the merge base cannot be compared with: the allow-list alone decides then."""


@dataclass
class Repeats:
    """The seconds the repeats of the current comparison with the merge base took so far (`REPEAT_SECONDS`);
    `merge_base` starts a comparison."""

    spent: float = 0.0


REPEATS = Repeats()
USERINFO = re.compile(r"(?<=://)[^/\s@]+@")
"""The user name and password in a URL, which a reason never quotes."""


def git_said(code: int, error: bytes) -> str:
    """What a failed git command said: its exit code and the end of its error output on one line, without the user
    name or password of a URL."""
    text = " ".join(USERINFO.sub("", error.decode("utf-8", "replace")).split())
    if len(text) > STDERR_CHARS:
        text = f"...{text[-STDERR_CHARS:]}"
    return f"exit {code}: {text}" if text else f"exit {code}"


def attempted(root: Path, args: Sequence[str], stdin: bytes) -> tuple[bytes | None, str]:
    """One run of a git command for `limited`: its output, or None with what git said (`git_said`), nothing when it
    took longer than `FETCH_SECONDS`. One that takes longer is ended with every process it started, by a signal git
    still removes its lock files on: a later fetch of the same checkout has to work."""
    command = ["git", "-C", str(root), *args]
    pipe = subprocess.PIPE
    # `communicate` reads both pipes at once, so a full one never blocks git; leaving the block reaps it, ended or not
    with subprocess.Popen(command, stdin=pipe, stdout=pipe, stderr=pipe, start_new_session=True) as running:
        try:
            output, error = running.communicate(stdin, timeout=FETCH_SECONDS)
        except subprocess.TimeoutExpired:
            os.killpg(running.pid, signal.SIGTERM)
            return None, ""
    return (output, "") if running.returncode == 0 else (None, git_said(running.returncode, error))


def limited(
    root: Path,
    what: str,
    *args: str,
    stdin: bytes = b"",
    attempts: int = 1,
    again: Callable[[], Sequence[str] | None] | None = None,
) -> bytes:
    """The output of a git command in `root` that may fetch, named `what`; NoBaseError when it failed or took longer
    than `FETCH_SECONDS` in each of its `attempts`, naming how often it ran and what git said the last time. A repeat
    waits `FETCH_PAUSES` first and starts only while `REPEAT_SECONDS` leave room for it; every attempt is a new process
    that gets the whole of `stdin`. `again` gives the arguments of a repeat from the state of the clone then, None when
    the clone needs none any more: the output is empty then."""
    number = 1
    while True:
        started = time.monotonic()
        output, said = attempted(root, args, stdin)
        if number > 1:
            REPEATS.spent += time.monotonic() - started
        if output is not None:
            return output
        pause = FETCH_PAUSES[min(number, len(FETCH_PAUSES)) - 1]
        if number >= attempts or REPEATS.spent + pause + FETCH_SECONDS > REPEAT_SECONDS:
            tries = f" after {number} attempts" if number > 1 else ""
            last = f" in the last of {number} attempts" if number > 1 else ""
            reason = f"failed{tries} ({said})" if said else f"took longer than {FETCH_SECONDS:g} s{last}"
            raise NoBaseError(f"{what} {reason}")
        time.sleep(pause)
        REPEATS.spent += pause
        following = again() if again else args
        if following is None:
            return b""
        args, number = tuple(following), number + 1


def merge_base(root: Path) -> str:
    """The merge base of `origin/develop` and HEAD, NoBaseError without one; it starts the repeats of a comparison
    anew (`REPEATS`). In GitHub Actions the checkout is shallow, so develop's history is fetched there without file
    contents, as `scripts/runner_raises.py --fetch` does; a clone of a person is never turned into a partial one. A
    repeat of the fetch reads first whether the attempt before already brought the merge base, and whether the clone
    is still shallow: `--unshallow` fails on a complete one."""
    REPEATS.spent = 0.0
    found = git(root, "merge-base", BASE_REF, "HEAD")
    if found is None and os.environ.get("GITHUB_ACTIONS") == "true":
        source = ("origin", f"+refs/heads/develop:refs/remotes/{BASE_REF}")

        def fetch() -> tuple[str, ...]:
            shallow = git(root, "rev-parse", "--is-shallow-repository") == b"true\n"
            return (*FETCH, "--filter=blob:none", *(["--unshallow"] if shallow else []), *source)

        def again() -> tuple[str, ...] | None:
            return None if git(root, "merge-base", BASE_REF, "HEAD") else fetch()

        limited(root, f"the fetch of {BASE_REF}", *fetch(), attempts=FETCH_ATTEMPTS, again=again)
        found = git(root, "merge-base", BASE_REF, "HEAD")
    if not found:
        raise NoBaseError(f"no merge base with {BASE_REF} found")
    return found.decode().strip()


def blobs(root: Path, commit: str, *areas: str) -> dict[str, str]:
    """The files below `areas` in `commit` that this script reads, each with the ID of its contents."""
    listing = git(root, "ls-tree", "-r", "-z", commit, "--", *areas) or b""
    rows = (row.split("\t", 1) for row in listing.decode().split("\0") if row)
    return {name: meta.split()[2] for meta, name in rows if PurePosixPath(name).suffix in SUFFIXES}


def read_commit(root: Path, commit: str, *areas: str) -> dict[str, bytes]:
    """The files below `areas` in a commit with their contents. A partial clone fetches the contents HEAD does not have
    in one batch first, never one by one, in up to `FETCH_ATTEMPTS` attempts; NoBaseError when it cannot."""
    wanted = blobs(root, commit, *areas)
    absent = sorted(set(wanted.values()) - set(blobs(root, "HEAD", *areas).values()))
    if absent and git(root, "config", "--get", "remote.origin.promisor") == b"true\n":
        # names no commit this clone has, or the server leaves the contents out (`scripts/runner_raises.py`)
        fetch = ("-c", "fetch.negotiationAlgorithm=noop", *FETCH, "--no-write-fetch-head", "origin")
        # without the contents `cat-file` would fetch them one by one, without a limit; a repeat asks for the same
        # contents again and keeps what an attempt before brought
        limited(root, "the fetch of the files of the merge base", *fetch, *absent, attempts=FETCH_ATTEMPTS)
    # no repeat: after the fetch every content is in the clone, so a failure is a missing object or a broken clone and a
    # repeat would meet it again, and one that takes longer fetches one by one and would do so again
    asked = "".join(f"{blob}\n" for blob in wanted.values()).encode()
    data = io.BytesIO(limited(root, "reading the files of the merge base", "cat-file", "--batch", stdin=asked))
    found: dict[str, bytes] = {}
    for name in wanted:
        found[name] = data.read(int(data.readline().split()[2]))
        data.readline()
    return found


def raised(root: Path, base: str, entries: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """What `entries` allow beyond the allow-list of the commit `base` (`growth`): nothing when `base` has no check yet,
    NoBaseError when its list cannot be read."""
    if not git(root, "ls-tree", base, "--", CHECK):
        return []
    files = read_commit(root, base, ALLOW_LIST)
    return growth({name: json.loads(data) for name, data in files.items() if name.endswith(".json")}, entries)


def base_counts(root: Path, registry: Registry, base: str) -> dict[str, Counter[str]]:
    """The places of `base`, the merge base, found by this scan with the registry of the base (`registry` before
    there was one), so a kind the branch registers makes the lists that leave it out its own findings. A renamed file
    counts under its new name. NoBaseError when the contents of the base cannot be read."""
    files = read_commit(root, base, *AREAS)
    counts = counted(scan(registry_of(files[REGISTRY]) if REGISTRY in files else registry, chosen(files)))
    # in a partial clone git fetches here what it compares and this script does not read, a moved picture for example;
    # that fetch meets the network like the others, and a repeat only reads again and keeps what came before
    diff = ("diff", "--name-status", "-z", "-M", "--diff-filter=R", base, "--", *ROOTS)
    renamed = limited(root, "the comparison of renamed files", *diff, attempts=FETCH_ATTEMPTS)
    parts = renamed.decode().split("\0")  # R<likeness>, old name, new name, ...
    for old, new in zip(parts[1::3], parts[2::3], strict=True):
        counts[new] = counts.get(old, Counter())
    return counts


def main(argv: Sequence[str], root: Path = ROOT) -> int:
    if len(argv) > 1 or not set(argv) <= {"--all", "--shrink"}:
        print(__doc__)
        return 2
    registry = load_registry(root)
    places = scan(registry, sources(root))
    if "--all" in argv:
        for place in places:
            print(place)
        return 0
    found = counted(places)
    if "--shrink" in argv:
        for name in shrink(root, found):
            print(f"shortened {ALLOW_LIST}/{name}")
    entries = load_allow_list(root)
    problems = registry_problems(root) + list_problems(entries)
    if problems:  # the numbers of a broken list say nothing
        print(*problems, sep="\n")
        return 1
    for source, shape, count, there in more(listed(entries), found):
        print(f"hint: {source}: {there} places of the shape {shape}, {count} listed; shorten the list with {SHRINK}")
    above = more(found, listed(entries))
    grown: list[str] = []
    before = None
    try:
        base = merge_base(root)
        grown = raised(root, base, entries)
        before = base_counts(root, registry, base) if above else None
    except NoBaseError as reason:
        print(f"{reason}: compared with the allow-list alone")
    for problem in grown:
        print(f"{ALLOW_LIST}: {problem}: a new place is repaired and never listed")
    return 1 if added(above, before, places) or grown else 0


def added(
    above: Iterable[tuple[str, str, int, int]], base: Mapping[str, Counter[str]] | None, places: Sequence[Found]
) -> bool:
    """Report what stands above the allow-list, and whether this branch added any of it: only that fails. `base` holds
    the counts of the merge base, None when there is none; then the list alone decides."""
    failed = False
    for source, shape, count, allowed in above:
        before = None if base is None else base.get(source, Counter())[shape]
        figures = f"{source}: {count} places of the shape {shape}, {allowed} allowed"
        if before is not None:
            figures += f", {before} at the merge base with {BASE_REF}"
            if count <= before:
                print(f"hint: {figures}: not added by this branch, still to be repaired")
                continue
        failed = True
        print(f"{figures}:")
        for place in places:
            if (place.source, place.shape) == (source, shape):
                print(f"  {place}")
    return failed


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
