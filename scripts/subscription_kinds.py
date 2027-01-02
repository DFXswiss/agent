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
so in their first lines; and the shipped copies of a contract, which is read at its source. Of `contracts/` the schemas
and lists are read (`contract`): a description or a constraint for some of the kinds is a finding, a complete
enumeration is none.

In doubt a place is a finding, and a repair of this script never takes one away: where a name, a sign or a text has
several readings, the place is found when one of them makes it one. A place is left out only when every reading says
so. A file that has one reading to its end is read.

What is still to be repaired stands in the allow-list `tests/platform/subscription_kinds/<owner>/`, one file per
source file with the number of places of each shape. The names of functions and constants do not count, so a move or a
rename inside a file changes nothing. The check fails on what the branch itself added: more places of a shape in a file
than its entry allows and also more than the merge base with `origin/develop` has. Above the list alone is a hint, so
two pull requests that pass one by one never turn develop, or the branch of somebody else, red together. When the
merge base cannot be read the list alone decides, and the output says why. Fewer places than listed are a hint as
well. The list only shrinks: one that allows more than the list of the merge base fails (`growth`), so nobody lists
the place they add. A place moved from one listed file to another counts as added there.

`make platform-lint` runs this script, so it is part of the static checks of every pull request.

    python3 scripts/subscription_kinds.py            # what this branch added or listed anew fails, the rest is a hint
    python3 scripts/subscription_kinds.py --all      # every place found, with its line
    python3 scripts/subscription_kinds.py --shrink   # takes repaired places off the allow-list; it never adds one
"""

from __future__ import annotations

import ast
import gc
import io
import json
import multiprocessing
import os
import re
import signal
import subprocess
import sys
import time
from bisect import bisect_left
from collections import Counter
from collections.abc import Callable, Container, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import astuple, dataclass, field
from functools import cache, cached_property, partial
from itertools import takewhile
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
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
BASE_NAME = "origin/develop"
BASE_REF = f"refs/remotes/{BASE_NAME}"
"""The remote-tracking reference in full: a local branch or a tag named `origin/develop` would win over the short
name, and what it holds would count as inherited."""
GROWN = "a new place is repaired and never listed, also one that moved here from another listed file"
NO_PART = "without an entry"
"""Where the summary counts the places of a file the allow-list does not name, so no part answers for it yet."""
INHERITED = "still to be repaired above the allow-list, inherited from develop"
FETCH = ("fetch", "--quiet", "--no-tags")
FETCH_SECONDS = 60.0
"""How long one attempt of a git command that may fetch for the merge base takes at most; it is ended then, and when no
attempt is left (`FETCH_ATTEMPTS`, `REPEAT_SECONDS`) the allow-list alone decides."""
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
FIELDS = ("kind", "family", "program", "agent", "api_key_kind", "name", "company")
KIND = re.compile(r"[a-z]+(?:_[a-z]+)*_subscription")
"""The form of a kind: the scan finds a kind put together from its parts by its ending."""
SUFFIX = r"_subscription(?!\w)"
"""The ending of a kind, as a whole: `_subscriptions` is a word of its own. A `$` may stand behind it, which begins the
next expression of a template or ends a pattern."""
ENDING = re.compile(SUFFIX)
FILLED = re.compile(r"(?:%(?:\(\w+\))?[-#0 +\d.*]*[sr]|\{(?:[^{}\n]|\{[^{}\n]*\})*\})" + SUFFIX)
"""A kind that `%` or `format` of Python puts together. Whatever stands between the braces fills a part of it: a field
(`{0.family}`), a conversion, a width, also one that is a field itself (`{0:{1: >1}}`)."""
GAP = "\0"
"""What stands for a part of a text that is no constant (`Python.pieces`)."""
WORD = "_subscription"
PARTS = tuple(WORD[start:] for start in range(1, len(WORD))), tuple(WORD[:end] for end in range(1, len(WORD)))
"""What the ending of a kind may end and begin with when it is put together from parts."""
REST = re.compile(
    rf"['\"`}}](?:(?:{'|'.join(PARTS[0])})(?!\w)"
    rf"|(?:{'|'.join(sorted({part[start:] for part in PARTS[1] for start in range(len(part))}))})['\"`{{$])"
)
"""A text that begins with the end of the ending, or is a piece of it."""
WAYS = 256
"""How many readings of one text put together are told apart; when it has more, one of them is taken for a kind."""
TOLD = "\1"
"""What stands before the ending of a kind that `words_of` has reported, so it is not counted again."""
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
CONTRACTS = "contracts/"
NO_CONTRACT = tuple(f"{CONTRACTS}{folder}/" for folder in ("changes", "fixtures", "vectors"))
"""Below `contracts/`: the records of changes, which are history, and the examples of tests."""
PLAIN_KEYS = frozenset({"$schema", "$id", "$ref", "type", "format", "examples"})
"""The keywords of a schema that state no rule about a value of their own."""
VALUE_KEYS = frozenset({"enum", "const"})
"""The keywords that list the values allowed. Side by side they hold together, and the branches of a schema may share
an enumeration out."""
IN_PLACE = frozenset({"allOf", "anyOf", "oneOf", "if", "then", "else", "not"})
"""The keywords whose schemas are about the same value as the schema they stand in."""
PATTERN_SIGN = re.compile(r"\\.|\$")
"""The signs of a pattern that stand for no letter of a name, such as `\b` and the `$` at its end."""
BRANCHES = frozenset({("oneOf",), ("anyOf",)})
"""The keywords of which one branch is enough, so together they allow what each allows."""
ALONE_KEYS = frozenset({"title", "description", "$comment", "default", "pattern"})
"""The keywords whose text stands for itself and is no value of a list."""
GENERATED = re.compile(r"generated[^\n]{0,40}do not edit", re.IGNORECASE)
LOOKUPS = {"get": 2, "pop": 2, "setdefault": 2, "getattr": 3}
"""The calls whose last argument is a default, with their number of arguments then."""
WRAPPERS = frozenset({"frozenset", "set", "tuple", "list", "sorted", "join"})
"""The calls that loop over their argument, so a set of a table holds its keys; `join` puts a text together."""
COPIES = frozenset({"dict", "MappingProxyType"})


@contextmanager
def uncollected() -> Iterator[None]:
    """Without the garbage collection of Python: this script keeps nearly all it makes to its end, and looking through
    it again and again takes a sixth of the time."""
    collects = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if collects:
            gc.enable()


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
        return re.compile(rf"(?<![\w$])(?:{'|'.join(self.kinds)})(?!\w|\$(?!\{{))")

    @cached_property
    def behind_gap(self) -> re.Pattern[str]:
        """The end of a kind behind an unknown text, also one that begins inside the name of the provider."""
        names = [kind.removesuffix(WORD) for kind in self.kinds]
        rests = {name[start:] for name in names for start in range(1, len(name))}
        return re.compile(rf"{GAP}(?:{'|'.join(sorted(rests))})?{SUFFIX}")

    def named(self, text: str) -> frozenset[str]:
        """The kinds a text names as whole words."""
        return frozenset(self.pattern.findall(text)) if "_subscription" in text else frozenset()

    def some(self, found: Iterable[str]) -> bool:
        """Whether these are some of the kinds, but not all of them."""
        kinds = set(found)
        return bool(kinds) and len(kinds) < len(self.kinds)

    def maybe(self, sure: Iterable[str], possible: Iterable[str]) -> bool:
        """Whether a place that surely holds the kinds `sure`, and `possible` ones in some reading, may hold some of the
        kinds but not all."""
        return bool(set(possible)) and len(set(sure)) < len(self.kinds)

    def apart(self, texts: Iterable[str]) -> bool:
        """Whether `texts` name some of the kinds or their providers, but not all."""
        texts = list(texts)
        return self.some(kind for text in texts for kind in self.named(text)) or self.some(self.providers(texts))

    def shown(self, values: Iterable[str]) -> str:
        """The family, program and agent names among `values`."""
        return ",".join(sorted(set(values) & self.marks.keys()))

    @cached_property
    def half(self) -> str:
        """A pattern for the begin of a kind that ends inside `_subscription`, so far that it is hardly another word."""
        names = "|".join(rf"(?<={kind.removesuffix(WORD)[-4:]}_)" for kind in self.kinds)
        return rf"_(?:(?:{names})(?:su?)?|{'|'.join(part[1:] for part in PARTS[1][3:])})"

    def leading(self, texts: Iterable[str]) -> bool:
        """Whether a constant with these texts makes a kind of a text that shows none: `telling`, or its first half."""
        texts = list(texts)
        return self.telling(texts) or any(re.search(rf"{self.half}\Z", text) for text in texts)

    def telling(self, texts: Iterable[str]) -> bool:
        """Whether one of `texts` is a provider or names a kind or the ending of one."""
        return any(text in self.marks or ENDING.search(text) for text in texts)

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


@cache
def words_in(text: str) -> frozenset[str]:
    """The names and other words of a source, kept for the reading of the merge base."""
    return frozenset(re.findall(r"[\w$]+", text))


def relevant(
    registry: Registry, texts: Mapping[str, str], holders: Callable[[Mapping[str, str]], Iterable[str]]
) -> dict[str, str]:
    """The modules that can hold a finding, so the others need no parsing: those whose text shows a kind, a provider,
    a term or a word for one kind, those with a rest of the ending when another one holds the begin of a kind, and those
    that name a constant holding one. `holders` gives the constants of some modules that name a kind, the ending or the
    begin of one or a provider."""
    marks = "|".join(re.escape(mark) for mark in registry.marks)
    seed = re.compile(
        rf"_subscription\b|['\"`](?:{marks})['\"`]|\b(?:{marks}):|{TERM.pattern}|{registry.half}['\"`{{$]"
    )
    chosen = {name for name, text in texts.items() if seed.search(text) or TEXT.search(text)}
    if any(re.search(rf"{registry.half}['\"`{{$]", texts[name]) for name in chosen):
        chosen |= {name for name, text in texts.items() if REST.search(text)}
    words = {name: words_in(text) for name, text in texts.items() if name not in chosen}
    known: set[str] = set()
    while new := set(holders({name: texts[name] for name in texts if name in chosen})) - known:
        known |= new
        reached = {name for name, used in words.items() if used & new}
        chosen |= reached
        words = {name: used for name, used in words.items() if name not in reached}
    return {name: text for name, text in texts.items() if name in chosen}


# --- Python -----------------------------------------------------------------------------------------------------------


Imports = dict[str, tuple[tuple[str, str | None], ...]]
"""The names that imports bind, each with the module and the name there of every import that binds it, in order."""


@dataclass
class Module:
    """What a module binds at its top level: its constants and its imports. A function, a class or a comprehension
    that binds names is a module of its own (`Python.scope`) whose other names are those around it."""

    tree: ast.Module = field(default_factory=lambda: ast.Module([], []))
    constants: dict[str, ast.expr] = field(default_factory=dict)
    imports: Imports = field(default_factory=dict)
    names: Counter[str] = field(default_factory=Counter)
    """How often a scope binds a name."""
    settled: set[str] | None = None
    """Of a class the names that the statements passed so far have bound for certain."""
    values: dict[str, list[ast.expr]] = field(default_factory=dict)
    """What a module or a scope binds its names to, as far as that is an expression: a loop to what it goes over."""
    rebound: frozenset[str] = frozenset()
    """The names a module binds more than once or lets a function bind (`global`): no text is certain for them."""
    outside: frozenset[str] = frozenset()
    """The names a function takes from the module by `global`."""
    unproven: frozenset[str] = frozenset()
    """The names that only a `:=` in what runs around a function, a class or a lambda (`ahead`) binds in a scope: they
    are uncertain and hide no constant."""
    outer: str = ""
    """The scope around, none for a module."""
    lends: bool = False
    """Whether a function in the module takes a name of another one by `nonlocal`."""


NOTHING = Module()
"""What stands for a module the scan does not read."""


def bound(target: ast.expr, value: ast.expr) -> Iterator[tuple[str, ast.expr]]:
    """Each name an assignment binds with its value (`A = 1`, `A, B = 1, 2`)."""
    if isinstance(target, ast.Name):
        yield target.id, value
    elif isinstance(target, ast.Tuple) and isinstance(value, ast.Tuple) and len(target.elts) == len(value.elts):
        for name, part in zip(target.elts, value.elts, strict=True):
            yield from bound(name, part)


Scope = ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda | ast.ClassDef
Loop = ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp


def parts_of(node: ast.AST) -> list[ast.AST]:
    """The parts of a node in their order, as `ast.iter_child_nodes` gives them. The scan asks some twenty million
    times, and the two generators that function is made of took a tenth of its time."""
    found: list[ast.AST] = []
    for name in node._fields:
        value = getattr(node, name, None)
        if isinstance(value, list):
            found += [item for item in value if isinstance(item, ast.AST)]
        elif isinstance(value, ast.AST):
            found.append(value)
    return found


def all_of(node: ast.AST) -> list[ast.AST]:
    """A node and everything in it, in the order of `ast.walk`."""
    found = [node]
    for one in found:  # it grows by the parts of each
        found += parts_of(one)
    return found


def children(node: ast.AST) -> Iterator[ast.AST]:
    """The parts of a node, without those that are a mere sign and hold nothing, such as `ast.Load` and `ast.Add`."""
    return (child for child in parts_of(node) if child._fields)


def own_nodes(nodes: Iterable[ast.AST], around: bool = True) -> Iterator[ast.AST]:
    """The nodes that belong to a scope itself: of a function, class or lambda in it the node and, with `around`, what
    runs around it (`ahead`), and of a comprehension only what it reads and `:=`."""
    rest = [*nodes][::-1]
    while rest:
        node = rest.pop()
        yield node
        if isinstance(node, Loop):
            yield from assignments([node], around)
        elif not isinstance(node, Scope):
            rest += [*children(node)][::-1]
        elif around:
            rest += [*ahead(node)][::-1]


def assignments(nodes: Iterable[ast.AST], around: bool = True) -> Iterator[ast.AST]:
    """Every `:=` in the expressions `nodes` and its target. One in the body of a lambda binds a name of that lambda
    alone, and one in its defaults is left out without `around`."""
    for node in nodes:
        if isinstance(node, ast.NamedExpr):
            yield node
            yield node.target
        if not isinstance(node, ast.Lambda):
            yield from assignments(parts_of(node), around)
        elif around:
            yield from assignments(ahead(node))


def ahead(node: Scope) -> Iterator[ast.AST]:
    """The parts of a function, a class or a lambda that run around it, before its body does: decorators, bases,
    defaults and annotations."""
    if not isinstance(node, ast.Lambda):
        yield from node.decorator_list
    if isinstance(node, ast.ClassDef):
        yield from (*node.bases, *node.keywords)
        return
    notes = [argument.annotation for argument in arguments(node.args)]
    if not isinstance(node, ast.Lambda):
        notes.append(node.returns)
    yield from (part for part in (*node.args.defaults, *node.args.kw_defaults, *notes) if part is not None)


def arguments(node: ast.arguments) -> Iterator[ast.arg]:
    """The arguments a function takes itself: a lambda in a default has its own."""
    for argument in (*node.posonlyargs, *node.args, *node.kwonlyargs, node.vararg, node.kwarg):
        if argument is not None:
            yield argument


def imports_of(name: str, nodes: Iterable[ast.AST]) -> Imports:
    """The names the imports among `nodes` bind; `name` is the dotted name of the module they stand in, which a relative
    import starts from."""
    found: Imports = {}
    for node in nodes:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    add_imports(found, alias.asname, (alias.name, None))
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                base = ".".join([*name.split(".")[: -node.level], *([base] if base else [])])
            for alias in node.names:
                add_imports(found, alias.asname or alias.name, (base, alias.name))
    return found


def add_imports(found: Imports, word: str, *more: tuple[str, str | None]) -> None:
    """Note further imports that bind `word`, each once."""
    found[word] = tuple(dict.fromkeys((*found.get(word, ()), *more)))


def names_of(nodes: Iterable[ast.AST]) -> Iterator[str]:
    """The names the statements among `nodes` bind."""
    for node in nodes:
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store | ast.Del):
            yield node.id
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            yield node.name
        elif isinstance(node, ast.Import | ast.ImportFrom):
            yield from (alias.asname or alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ExceptHandler | ast.MatchAs | ast.MatchStar) and node.name:
            yield node.name
        elif isinstance(node, ast.MatchMapping) and node.rest:
            yield node.rest


def given(node: ast.AST) -> Iterator[tuple[ast.AST, ast.expr | None]]:
    """What a node binds names in, each with what they come from: a value, or what a loop goes over."""
    if isinstance(node, ast.Assign):
        yield from ((target, node.value) for target in node.targets)
    elif isinstance(node, ast.AnnAssign | ast.AugAssign | ast.NamedExpr):
        yield node.target, node.value
    elif isinstance(node, ast.For | ast.AsyncFor | ast.comprehension):
        yield node.target, node.iter
    elif isinstance(node, ast.withitem) and node.optional_vars:
        yield node.optional_vars, node.context_expr
    elif isinstance(node, ast.Match):
        yield from ((case.pattern, node.subject) for case in node.cases)
    elif isinstance(node, ast.arguments):
        plain = [*node.posonlyargs, *node.args]
        yield from zip(plain[len(plain) - len(node.defaults) :], node.defaults, strict=True)
        yield from zip(node.kwonlyargs, node.kw_defaults, strict=True)


def values_of(nodes: Iterable[ast.AST]) -> dict[str, list[ast.expr]]:
    """The names bound among `nodes`, each with every expression its value comes from."""
    found: dict[str, list[ast.expr]] = {}
    for target, value in (pair for node in nodes for pair in given(node)):
        parts = all_of(target)
        for name in {*names_of(parts), *(part.arg for part in parts if isinstance(part, ast.arg))}:
            found.setdefault(name, []).extend([value] if value else [])
    return found


def module_of(name: str, text: str) -> Module:
    """`name` is the dotted name of the module, which a relative import starts from."""
    tree = ast.parse(text)
    own, every = list(own_nodes(tree.body)), all_of(tree)
    times = Counter(names_of(own))
    # `NAME: str` alone binds nothing
    typed = [node.target for node in tree.body if isinstance(node, ast.AnnAssign) and node.value is None]
    times.subtract(names_of(typed))
    shared = {word for node in every if isinstance(node, ast.Global) for word in node.names}
    module = Module(tree, imports=imports_of(name, every), values=values_of(own))
    module.lends = any(isinstance(node, ast.Nonlocal) for node in every)
    module.rebound = frozenset({*shared, *(word for word, count in times.items() if count > 1)})
    # an import inside a function counts for a name the module does not import itself, or that the function binds there
    module.imports |= imports_of(name, own)
    for node in every if shared else ():
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            found = scope_of(name, node)
            for word in found.imports.keys() & found.outside:
                add_imports(module.imports, word, *found.imports[word])
            for word in found.values.keys() & found.outside:
                module.values[word] = [*module.values.get(word, []), *found.values[word]]
    module.rebound |= {word for word, bindings in module.imports.items() if len(bindings) > 1}
    for statement in tree.body:
        if isinstance(statement, ast.Assign):
            for target in statement.targets:
                module.constants.update(bound(target, statement.value))
        elif isinstance(statement, ast.AnnAssign) and statement.value and isinstance(statement.target, ast.Name):
            module.constants[statement.target.id] = statement.value
    return module


def scope_of(name: str, node: Scope | Loop, lends: bool = True) -> Module:
    """What a function, a class or a comprehension of the module `name` binds itself. Without `lends` no function in
    it takes a name by `nonlocal`, so none is looked for."""
    if isinstance(node, Loop):
        targets = (part for loop in node.generators for part in all_of(loop.target))
        return Module(names=Counter(names_of(targets)), values=values_of(node.generators))
    body = [node.body] if isinstance(node, ast.Lambda) else node.body
    inside = list(own_nodes(body))
    times, values = Counter(names_of(inside)), values_of(inside)
    unproven = set[str]()
    if any(isinstance(one, ast.NamedExpr) for one in inside):  # nothing else in what runs around a scope binds a name
        unproven = times.keys() - set(names_of(own_nodes(body, around=False)))
    if not isinstance(node, ast.ClassDef):
        taking = [argument.arg for argument in arguments(node.args)]
        times.update(taking)
        unproven -= set(taking)
        for word, standing_in in values_of([node.args]).items():
            values[word] = [*values.get(word, []), *standing_in]
    outside = {word for part in inside if isinstance(part, ast.Global) for word in part.names}
    around = {word for part in inside if isinstance(part, ast.Nonlocal) for word in part.names}
    # a function inside that takes a name by `nonlocal` binds it here
    for part in all_of(node) if lends else ():
        if isinstance(part, ast.FunctionDef | ast.AsyncFunctionDef) and part is not node:
            deeper = list(own_nodes(part.body))
            taken = {word for one in deeper if isinstance(one, ast.Nonlocal) for word in one.names}
            for word, given_there in values_of(deeper).items():
                values[word] = [*values.get(word, []), *(given_there if word in taken else ())]
    for word in outside | around:
        del times[word]
    found = Module(imports=imports_of(name, inside), names=times, values=values, outside=frozenset(outside))
    found.unproven = frozenset(unproven)
    return found


class Names:
    """The names `Python` is reading. A name asked for while it is read itself gives what it has so far, and what other
    names made of that is forgotten when it is read to its end: no answer depends on the name asked for first."""

    def __init__(self) -> None:
        self.open: dict[tuple[object, ...], int] = {}
        """The names being read, each with how many others were at its begin."""
        self._rests = 0
        """The first of them that the name read last asked for, itself when it is complete."""
        self._partial: dict[tuple[object, ...], tuple[dict[Any, Any], int]] = {}
        """The answers that rest on an open name, each with its memory and that name."""

    def asked(self, key: tuple[object, ...]) -> None:
        """Note that the name read last asks for `key`."""
        if key in self.open:
            self._rests = min(self._rests, self.open[key])
        elif key in self._partial:
            self._rests = min(self._rests, self._partial[key][1])

    @contextmanager
    def read(self, memory: dict[Any, Any], key: tuple[object, ...]) -> Iterator[None]:
        """Read `key` and keep the answer in `memory`."""
        own, kept, outer = len(self.open), len(self._partial), self._rests
        self.open[key] = self._rests = own
        yield
        del self.open[key]
        if self._rests < own:
            self._partial[key] = memory, self._rests
        while self._rests == own and len(self._partial) > kept:
            other, (held, _) = self._partial.popitem()
            del held[other]
        self._rests = min(outer, self._rests)


class Python:
    """The modules of the scan, by dotted name, and what a constant of one of them holds.

    A name in a function, a class or a comprehension stands for something other than the constant of the module only
    when that is certain (`around`): in doubt it is the constant, so the place is reported and a person decides.

    A name bound again has several readings: its text is unknown, or it is what one of its bindings gives. `strings` and
    what it is made of read it in one of two ways, by `plain`; who judges a place asks for both (`both`). A text put
    together is read in every way (`readings`)."""

    def __init__(self, registry: Registry, texts: Mapping[str, str], parsed: dict[str, Module] | None = None) -> None:
        """`parsed` keeps the modules of an earlier scan of the same texts."""
        parsed = {} if parsed is None else parsed
        for name, text in texts.items():
            if name not in parsed:
                parsed[name] = module_of(name, text)
        self.registry = registry
        self.modules = {name: parsed[name] for name in texts}
        self.plain = False
        """Whether a name bound again is read as its constant, else its text is unknown."""
        self._held: dict[tuple[str, str, bool], frozenset[str]] = {}
        self._hidden: dict[tuple[str, str], bool] = {}
        self._keys: set[int] = set()
        """The keys of tables that are being read (`exact`)."""
        self._ways: dict[tuple[tuple[str, ...], bool, str, str, bool], list[tuple[str, ...]]] = {}
        """The readings of names (`bound_to`)."""
        self._names = Names()

    @contextmanager
    def read(self, plain: bool) -> Iterator[None]:
        """Read names bound again in this way (`plain`)."""
        before, self.plain = self.plain, plain
        yield
        self.plain = before

    def both(self, module: str, *nodes: ast.expr) -> tuple[frozenset[str], frozenset[str]]:
        """The strings the expressions hold for certain, and those they hold in some reading."""
        before, self.plain = self.plain, False  # `read` takes too long for what is asked most often
        sure = frozenset[str]().union(*[self.strings(module, node) for node in nodes])
        self.plain = True
        possible = sure.union(*[self.strings(module, node) for node in nodes])
        self.plain = before
        return sure, possible

    def scope(self, module: str, node: Scope | Loop) -> str:
        """The name of the scope `node` opens in the module or scope `module`; one that binds nothing opens none."""
        root = module.partition(":")[0]
        found = scope_of(root, node, self.modules[root].lends)
        if not (found.names or found.outside):
            return module
        name = f"{module}:{id(node)}"
        self.modules[name] = found
        found.outer = module
        if isinstance(node, ast.ClassDef):  # its names come one by one (`settle`)
            found.settled = set()
        return name

    def settle(self, scope: str, statement: ast.AST) -> None:
        """Note the names a statement in the body of the class `scope` binds for certain, for the code behind it."""
        settled = self.modules[scope].settled
        if settled is None:  # the class binds nothing
            return
        if isinstance(statement, ast.Assign | ast.AnnAssign) and statement.value:
            targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
            settled |= set(names_of(part for target in targets for part in all_of(target)))
        elif isinstance(statement, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Import | ast.ImportFrom):
            settled |= set(names_of([statement]))
        else:
            # `except ... as` takes its name away again behind the handler
            parts = all_of(statement)
            settled -= {part.id for part in parts if isinstance(part, ast.Name) and isinstance(part.ctx, ast.Del)}
            settled -= {part.name for part in parts if isinstance(part, ast.ExceptHandler) and part.name}

    def around(self, module: str, name: str) -> tuple[tuple[str, ...], bool]:
        """The module or the scope that binds `name` for the code of `module`, by the rules of Python, and whether that
        is certain. In doubt it is the module, because a scope hides its constants only when `hidden` proves it, and
        beside it every scope on the way that imports the name: each of them is a reading."""
        root, colon, _ = module.partition(":")
        if not colon:
            return (module,), True
        doubted, sure = list[str](), True
        while (found := self.modules[module]).outer:
            if name in found.names:
                settled = name not in found.unproven and (found.settled is None or name in found.settled)
                if sure and settled and self.hidden(module, name):
                    return (module,), True
                sure = False
                doubted += [module] if name in found.imports else []
            module = root if name in found.outside else found.outer
        return (*doubted, root), sure

    def imported(self, module: str, name: str) -> Iterator[tuple[str, str | None]]:
        """What the imports bind `name` to for the code of `module`: a module and a name there, or none."""
        for place in self.around(module, name)[0]:
            yield from self.modules.get(place, NOTHING).imports.get(name, ())

    def importing(self, scope: str) -> bool:
        """Whether `scope` or a scope around it imports a name, which its module may not know."""
        while (found := self.modules[scope]).outer:
            if found.imports:
                return True
            scope = found.outer
        return False

    def together(self, readings: Iterable[frozenset[str]]) -> frozenset[str]:
        """What several readings of one name give: the strings of any or, unless `plain`, those all of them have."""
        first, *more = [*readings] or [frozenset[str]()]
        return first.union(*more) if self.plain else first.intersection(*more)

    def hidden(self, scope: str, name: str) -> bool:
        """Whether a name that `scope` binds surely is no constant of the module there: the scope imports it and binds
        it once, or nothing its values come from tells of a kind or a provider or is a module that may."""
        key = (scope, name)
        self._names.asked(key)
        if key not in self._hidden:
            with self._names.read(self._hidden, key):
                found, root = self.modules[scope], scope.partition(":")[0]
                self._hidden[key] = False
                if name in found.imports:
                    self._hidden[key] = found.names[name] == 1
                else:
                    parts = [part for value in found.values.get(name, ()) for part in all_of(value)]
                    places = (root, scope) if self.importing(scope) else (root,)
                    self._hidden[key] = not any(self.tells(place, part) for place in places for part in parts)
        return self._hidden[key]

    def tells(self, module: str, node: ast.AST) -> bool:
        """Whether an expression holds a kind, a part of one or a provider, or names a module."""
        for package, attribute in self.imported(module, node.id) if isinstance(node, ast.Name) else ():
            if attribute is None or f"{package}.{attribute}" in self.modules:
                return True
        held = self.both(module, node)[1] if isinstance(node, ast.expr) else frozenset[str]()
        return self.registry.telling(held) or any(text and touches(text) for text in held)

    def constant(self, module: str, name: str) -> frozenset[str]:
        """The strings the constant `name` of `module` holds, followed through its imports."""
        places, _ = self.around(module, name)
        if len(places) == 1:
            return self.held(places[0], name)
        return self.together(self.held(place, name) for place in places)

    def held(self, module: str, name: str) -> frozenset[str]:
        """The strings of the name that the module or the scope `module` itself binds."""
        key = (module, name, self.plain)
        self._names.asked(key)
        if key not in self._held:
            with self._names.read(self._held, key):
                self._held[key] = frozenset()  # a cycle holds nothing
                self._held[key] = self.gathered(module, name)
        return self._held[key]

    def gathered(self, module: str, name: str) -> frozenset[str]:
        """The strings of the name as `module` binds it (`held`)."""
        found = self.modules.get(module)
        if found is None:
            return frozenset()
        if name in found.rebound:
            return self.rebound(module, name)
        if name in found.constants:
            return self.strings(module, found.constants[name])
        return self.together(
            self.constant(base, attribute) if attribute else frozenset()
            for base, attribute in found.imports.get(name, ())
        )

    def rebound(self, module: str, name: str) -> frozenset[str]:
        """The strings of a name that `module` binds more than once: what any binding gives or, unless `plain`, what
        its constant gives and every other binding too."""
        gives = [self.strings(place, value) for place, value in self.bindings(module, ast.Name(name))]
        if self.plain:
            return frozenset[str]().union(*gives)
        constant = self.modules[module].constants.get(name)
        return self.strings(module, constant).intersection(*gives)

    def holders(self) -> Iterator[str]:
        """The constants, own and imported, that name a kind, the ending of one or a provider."""
        for module, found in self.modules.items():
            for name in (*found.constants, *found.imports):
                if self.registry.leading(self.both(module, ast.Name(name))[1]):
                    yield name

    def strings(self, module: str, node: ast.expr | None) -> frozenset[str]:
        """The strings an expression holds, as far as it is made of constants."""
        if isinstance(node, ast.Constant):
            return frozenset({node.value}) if isinstance(node.value, str) else frozenset()
        if isinstance(node, ast.Name | ast.Attribute):
            return self._named(module, node)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Sub):
            with self.read(not self.plain):  # what may be taken away is not taken away for certain
                taken = self.strings(module, node.right)
            return self.strings(module, node.left) - taken
        text = self.joined(module, node)
        texts = self.texts(module, node) if self.plain else frozenset[str]()
        if text is not None and (isinstance(node, ast.JoinedStr) or STATEMENT.match(text)):
            return texts | {text}
        parts: Sequence[ast.expr | None] = ()
        cells: Sequence[tuple[str, ast.expr | None]] = ()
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
            cells = [*self.cells(module, node)] if self.plain else [self.defined(module, node)]
        # beside a joined text its parts stay: `FAMILY + "/default"` still asks for one provider
        whole = texts.union({text} if text is not None else ())
        return whole.union(*(self.strings(place, part) for place, part in (*((module, one) for one in parts), *cells)))

    def exact(self, module: str, node: ast.expr) -> frozenset[str]:
        """The strings an expression holds, of a joined text that text alone."""
        if id(node) in self._keys:
            return frozenset()  # a cycle holds nothing
        self._keys.add(id(node))
        held = self.strings(module, node)
        if len(held) > 1 and GAP not in (pieces := self.pieces(module, node)):
            held = frozenset({"".join(pieces)})
        self._keys.remove(id(node))
        return held

    def exacts(self, module: str, node: ast.expr) -> set[frozenset[str]]:
        """What an expression is (`exact`) in every reading."""
        found: set[frozenset[str]] = set()
        for plain in (False, True):
            with self.read(plain):
                found |= {self.exact(place, value) for place, value in ((module, node), *self.bindings(module, node))}
        with self.read(True):
            return found | {frozenset({text}) for text in self.texts(module, node)}

    def texts(self, module: str, node: ast.expr | None) -> frozenset[str]:
        """The whole texts an expression may put together (`readings`)."""
        if not isinstance(node, ast.JoinedStr | ast.BinOp | ast.Name | ast.Attribute):
            return frozenset()
        return frozenset("".join(way) for way in self.readings(module, node) if GAP not in way)

    def cells(self, module: str, node: ast.Subscript) -> Iterator[tuple[str, ast.expr]]:
        """The values a lookup in a constant table may give in some reading, each with the module it is written in."""
        keys = self.exacts(module, node.slice)
        for place, table in ((module, node.value), *self.bindings(module, node.value)):
            rows = {self.exact(where, key): (where, value) for where, key, value in self.rows(place, table)}
            yield from (row for held, row in rows.items() if len(held) == 1 and held in keys)

    def joined(self, module: str, node: ast.expr | None) -> str | None:
        """The text of an f-string, or of constant texts joined with `+`."""
        if isinstance(node, ast.JoinedStr):
            return "".join(" ".join(sorted(self.strings(module, part))) for part in node.values)
        if isinstance(node, ast.BinOp) and GAP not in (pieces := self.pieces(module, node)):
            return "".join(pieces)
        return None

    def pieces(self, module: str, node: ast.expr, steps: int = 8) -> list[str]:
        """The texts an expression joins with `+` or in an f-string, in their order; `GAP` for a part that is no
        constant text, or not for certain."""
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return [node.value]
        if isinstance(node, ast.JoinedStr):
            return [piece for part in node.values for piece in self.pieces(module, part, steps)]
        if isinstance(node, ast.FormattedValue):
            return self.pieces(module, node.value, steps)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return self.pieces(module, node.left, steps) + self.pieces(module, node.right, steps)
        if steps and isinstance(node, ast.Name | ast.Attribute):
            place, value = self.defined(module, node, certain=True)
            return self.pieces(place, value, steps - 1) if value is not None else [GAP]
        return [GAP]

    def readings(self, module: str, node: ast.expr) -> list[tuple[str, ...]]:
        """Every way to read the pieces of an expression (`pieces`). A name bound again is a gap in one of them and what
        a binding of it gives in the others; unless `plain`, as far as that may be a part of the ending of a kind: any
        other text shows no more than a gap does."""
        if isinstance(node, ast.FormattedValue):
            return self.readings(module, node.value)
        if isinstance(node, ast.Name | ast.Attribute):
            return self.bound_to(module, node)
        if isinstance(node, ast.JoinedStr):
            parts = node.values
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            parts = [node.left, node.right]
        else:
            return [tuple(piece for piece in self.pieces(module, node) if piece)]
        found: list[tuple[str, ...]] = [()]
        for part in parts:
            ways = self.readings(module, part)
            found = told_apart(before + way for before in found for way in ways)
        return found

    def bound_to(self, module: str, node: ast.Name | ast.Attribute, steps: int = 8) -> list[tuple[str, ...]]:
        """The `readings` of a name. Inside a binding of its own (`text = text + "s"`) it has those its earlier bindings
        gave. `steps` ends a long chain."""
        root, name = (node.value, node.attr) if isinstance(node, ast.Attribute) else (node, "")
        if not isinstance(root, ast.Name):
            return [(GAP,)]
        key = (*self.around(module, root.id), root.id, name, self.plain)
        self._names.asked(key)
        chain = [one for one in self._names.open if len(one) == len(key)]
        if key not in self._ways and len(chain) == steps:
            self._names.asked(chain[0])
            return [(GAP,)]
        if key not in self._ways:
            with self._names.read(self._ways, key):
                self._ways[key] = [(GAP,)]
                with self.read(False):
                    place, value = self.defined(module, node, certain=True)
                if value is not None:
                    self._ways[key] = self.readings(place, value)
                for where, one in self.bindings(module, node) if value is None else ():
                    ways = [
                        *self.readings(where, one),
                        *((text,) if text else () for text in sorted(self.both(where, one)[1])),
                    ]
                    more = [way for way in ways if self.plain or touches("".join(way))]
                    self._ways[key] = told_apart((*self._ways[key], *more))
        return self._ways[key]

    def bindings(self, module: str, node: ast.expr, steps: int = 8) -> list[tuple[str, ast.expr]]:
        """Every expression a name of a module is bound to, also through imports, each with the module it is written
        in. None for what a function binds itself, which the scan does not follow, but for its imports."""
        root = node.value if isinstance(node, ast.Attribute) else node
        if not isinstance(root, ast.Name) or steps == 0:
            return []
        found: list[tuple[str, ast.expr]] = []
        for place in self.around(module, root.id)[0] if root is node else ():
            scope = self.modules.get(place)
            found += [(place, value) for value in scope.values.get(root.id, ())] if scope and not scope.outer else []
        for one in self.imported(module, root.id):
            package, attribute = (inside(*one), node.attr) if isinstance(node, ast.Attribute) else one
            found += self.bindings(package, ast.Name(attribute), steps - 1) if attribute else []
        return [*{(place, id(value)): (place, value) for place, value in found}.values()]

    def iterated(self, module: str, node: ast.expr) -> frozenset[str]:
        """The strings a loop over an expression meets: of a table its keys alone, of a generator
        (`repr(kind) for kind in KINDS`) what it loops over."""
        if isinstance(node, ast.GeneratorExp):
            return frozenset[str]().union(*(self.iterated(module, loop.iter) for loop in node.generators))
        found = frozenset[str]()
        for where, table in ((module, node), *(self.bindings(module, node) if self.plain else ())):
            rows = self.rows(where, table)
            keys = (self.strings(place, key) for place, key, _value in rows)
            found = found.union(*keys) if rows else found | self.strings(where, table)
        return found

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

    def defined(
        self, module: str, node: ast.expr, steps: int = 8, *, certain: bool = False
    ) -> tuple[str, ast.expr | None]:
        """What a name or a lookup in a constant table (`KINDS[FAMILY]["subscription"]`) stands for, with the module it
        is written in; nothing when a key is no constant. `steps` ends a cycle. With `certain` nothing either for a
        name that is bound again, unless it is read as its constant (`plain`)."""
        root = node.value if isinstance(node, ast.Attribute) else node
        places, sure = self.around(module, root.id) if isinstance(root, ast.Name) else ((module,), True)
        module, name = places[-1], root.id if isinstance(root, ast.Name) else ""
        found = self.modules.get(module)
        unsure = len(places) > 1 or (found is not None and name in found.rebound) or (certain and not sure)
        if found is None or steps == 0 or (unsure and not self.plain):
            return module, None
        if len(places) > 1:  # the others are read as well (`bindings`)
            module = next((place for place in places if self.registry.apart(self.held(place, name))), module)
            found = self.modules[module]
        if isinstance(node, ast.Name) and name in found.constants:
            return self.defined(module, found.constants[name], steps - 1, certain=certain)
        if isinstance(root, ast.Name):
            package, attribute = (("", None), *found.imports.get(name, ()))[-1]
            if isinstance(node, ast.Attribute):
                package, attribute = inside(package, attribute), node.attr
            return self.defined(package, ast.Name(attribute or ""), steps - 1, certain=certain)
        if isinstance(node, ast.Subscript):
            keys = self.exact(module, node.slice)
            rows = reversed(self.rows(module, node.value, steps - 1)) if len(keys) == 1 else ()
            row = next(((place, value) for place, key, value in rows if self.exact(place, key) == keys), None)
            return self.defined(*row, steps - 1, certain=certain) if row else (module, None)
        return module, node

    def _named(self, module: str, node: ast.Name | ast.Attribute) -> frozenset[str]:
        if isinstance(node, ast.Name):
            return self.constant(module, node.id)
        if not isinstance(node.value, ast.Name):
            return frozenset()
        packages = [inside(*one) for one in self.imported(module, node.value.id)]
        return self.together(self.constant(package, node.attr) for package in packages)


def inside(package: str, attribute: str | None) -> str:
    """The dotted name of the module that an import binds a name to."""
    return f"{package}.{attribute}" if attribute else package


def operands(node: ast.AST) -> Iterator[ast.AST]:
    """The parts of a text put together that `Python.pieces` reads, itself included. What stands inside a part that is
    a gap for it, such as an argument of a call, is a text of its own."""
    yield node
    parts: Sequence[ast.AST] = ()
    if isinstance(node, ast.JoinedStr):
        parts = node.values
    elif isinstance(node, ast.FormattedValue):
        parts = (node.value,)
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        parts = (node.left, node.right)
    for part in parts:
        yield from operands(part)


def told_apart(ways: Iterable[tuple[str, ...]]) -> list[tuple[str, ...]]:
    """The readings, each once; of more than `WAYS` some, and one that is a kind. Those with
    the most kinds come first, so a text put together from them keeps that one."""
    found: dict[tuple[str, ...], None] = {}
    for way in ways:
        found[way] = None
        if len(found) > WAYS:
            found = dict.fromkeys((*list(found)[: WAYS // 2], (GAP + WORD, GAP)))
            break
    texts = {way: "".join(way) for way in found}
    return sorted(found, key=lambda way: (-texts[way].count(GAP + WORD), -texts[way].count(WORD)))


def touches(text: str) -> bool:
    """Whether a text may be a part of the ending of a kind: it holds the ending, or stands in it or is empty, or
    one begins with what the other ends with. The name of a provider in front of it shows no more than a gap does."""
    tails, heads = PARTS
    return WORD in text or text in WORD or text.startswith(tails) or text.endswith(heads)


def made_of(registry: Registry, pieces: Sequence[str]) -> int:
    """How many kinds a text put together from `pieces` is or holds that none of them names alone."""
    text = "".join(pieces)
    alone = Counter(kind for piece in pieces for kind in registry.pattern.findall(piece))
    return len(registry.behind_gap.findall(text)) + (Counter(registry.pattern.findall(text)) - alone).total()


def ends(node: ast.AST) -> bool:
    """Whether a text of an f-string begins with the ending of a kind: whatever stands before it, it is one."""
    parts = node.values if isinstance(node, ast.JoinedStr) else ()
    return any(isinstance(part, ast.Constant) and ENDING.match(str(part.value)) for part in parts)


def python_docstrings(tree: ast.Module) -> set[int]:
    """The IDs of the string nodes that only document: every string that is a statement of its own."""
    return {
        id(node.value)
        for node in all_of(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)
    }


class PythonScan:
    """The findings of one Python module."""

    def __init__(self, registry: Registry, python: Python, module: str, source: str) -> None:
        self.registry, self.python, self.module, self.source = registry, python, module, source
        self.found: list[Found] = []
        self.silent = python_docstrings(python.modules[module].tree)
        self.inner: set[int] = set()
        """The parts of a text put together, which are judged with the whole."""
        self.classes: set[str] = set()
        """The scopes that are classes."""
        self.reads: dict[int, str] = {}
        """The IDs of expressions that are read in another scope than the one they stand in."""

    def run(self) -> list[Found]:
        for statement in self.python.modules[self.module].tree.body:
            self.visit(statement, "", self.module)
        return self.found

    def add(self, node: ast.AST, where: str, shape: str, what: str) -> None:
        self.found.append(Found(self.source, where or "(module)", shape, what, getattr(node, "lineno", 0)))

    def visit(self, node: ast.AST, where: str, scope: str) -> None:
        """`scope` names what binds the names around `node` (`Python.scope`)."""
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            where = f"{where}.{node.name}" if where else node.name
        elif not where and isinstance(node, ast.Assign | ast.AnnAssign):
            target = node.targets[0] if isinstance(node, ast.Assign) else node.target
            where = ",".join(name.id for name in all_of(target) if isinstance(name, ast.Name))
        self.judge(node, where, scope)
        inner, within = self.opened(node, scope)
        self.judge_values(node, where, scope)
        if isinstance(node, ast.Import | ast.ImportFrom):
            return
        if isinstance(node, Loop):  # the first thing a comprehension loops over is read around it
            self.reads[id(node.generators[0].iter)] = scope
        for child in children(node):
            place = self.reads.get(id(child), inner if id(child) in within else scope)
            if isinstance(node, ast.ClassDef) and isinstance(child, ast.Assign | ast.AnnAssign) and child.value:
                self.judge_default(child.value, where, place)
            self.visit(child, where, place)
            if isinstance(node, ast.ClassDef):
                self.python.settle(place, child)

    def opened(self, node: ast.AST, scope: str) -> tuple[str, set[int]]:
        """The scope `node` opens and the IDs of its parts that stand in it: the defaults, the annotations and the
        decorators of a function stand around it. The names of a class are not seen by the functions, the
        comprehensions and the classes in it."""
        if not isinstance(node, Scope | Loop):
            return scope, set()
        around = scope
        while (found := self.python.modules[around]).outer and around in self.classes:
            around = found.outer
        inner = self.python.scope(around, node)
        if isinstance(node, ast.ClassDef) and inner != around:
            self.classes.add(inner)
        if isinstance(node, Loop):
            return inner, {id(child) for child in parts_of(node)}
        return inner, {id(child) for child in ([node.body] if isinstance(node, ast.Lambda) else node.body)}

    def judge(self, node: ast.AST, where: str, scope: str) -> None:
        if isinstance(node, ast.Constant):
            self.judge_text(node, where)
        elif isinstance(node, ast.JoinedStr | ast.BinOp):
            self.judge_joined(node, node, where, scope)
        elif isinstance(node, ast.AugAssign) and isinstance(node.op, ast.Add):
            self.judge_joined(node, node.value, where, scope, GAP)
        elif isinstance(node, ast.Name | ast.Attribute) and isinstance(node.ctx, ast.Load):
            if self.one_kind(node, scope):
                self.add(node, where, "alias", node.id if isinstance(node, ast.Name) else node.attr)
        elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load):
            # a row of a table of every kind; a table that is itself a finding is counted where it is named
            if self.one_kind(node, scope) and not self.one_kind(node.value, scope):
                self.add(node, where, "alias", ast.unparse(node))
        elif isinstance(node, ast.Compare):
            for side in (node.left, *node.comparators):
                self.provider(side, where, scope, side)
        elif isinstance(node, ast.MatchValue):
            self.provider(node, where, scope, node.value)
        elif isinstance(node, ast.Dict):
            self.provider(node, where, scope, *(key for key in node.keys if key is not None))

    def judge_text(self, node: ast.Constant, where: str) -> None:
        if isinstance(node.value, str) and id(node) not in self.silent:
            for shape, what in texts_of(self.registry, node.value):
                self.add(node, where, shape, what)
            if FILLED.search(node.value):
                self.add(node, where, "built", "_subscription")

    def judge_joined(self, node: ast.AST, text: ast.expr, where: str, scope: str, *before: str) -> None:
        """The text `node` puts together (`Python.pieces`), behind the pieces `before`: the reading with the most
        kinds counts."""
        if id(node) not in self.inner:
            self.inner |= {id(part) for part in operands(text)}
            made = max(made_of(self.registry, [*before, *way]) for way in self.python.readings(scope, text))
            for _ in range(max(made, sum(map(ends, operands(text))))):
                self.add(node, where, "built", "_subscription")

    def one_kind(self, node: ast.expr, scope: str) -> bool:
        """Whether the expression holds some of the kinds, but not all of them, in some reading."""
        sure, possible = (
            {kind for text in held if not STATEMENT.match(text) for kind in self.registry.named(text)}
            for held in self.python.both(scope, node)
        )
        return self.registry.maybe(sure, possible)

    def judge_values(self, node: ast.AST, where: str, scope: str) -> None:
        """The names of providers `node` fixes: allowed values and defaults."""
        for value in listed_values(node):
            self.provider(value, where, scope, value, shape="value")
        for value in defaults(node):
            self.judge_default(value, where, scope)

    def judge_default(self, value: ast.expr, where: str, scope: str) -> None:
        if isinstance(value, ast.Constant | ast.Name | ast.Attribute):
            # a name, not a table or a command line that holds it
            names = {name for held in self.python.exacts(scope, value) if len(held) == 1 for name in held}
            if self.registry.maybe((), self.registry.providers(names)):
                self.add(value, where, "value", self.registry.shown(names))

    def provider(self, node: ast.AST, where: str, scope: str, *values: ast.expr, shape: str = "provider") -> None:
        """Report `node` when `values` hold the names of some providers, but not of all, in some reading."""
        sure, possible = self.python.both(scope, *values)
        if self.registry.maybe(self.registry.providers(sure), self.registry.providers(possible)):
            self.add(node, where, shape, self.registry.shown(possible))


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
    """The expressions of `node` that stand in for a missing value: the default of an argument, an option or a lookup,
    the sides of an `or` and the branches of a conditional expression. `PythonScan.visit` adds the fields of a class."""
    if isinstance(node, ast.arguments):
        yield from (value for value in (*node.defaults, *node.kw_defaults) if value is not None)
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

LETTER = r"\\u[0-9A-Fa-f]{4}|\\u\{[0-9A-Fa-f]+\}|[^\x00-\x7f\s]"
"""What a name may hold beside ASCII letters, digits, `_` and `$`: a letter written by its number, and every
further sign of Unicode."""
READ = re.compile(
    r"(?P<space>\s+)"
    r"|(?P<comment>//[^\n]*|/\*.*?\*/)"
    r"|(?P<string>'(?:\\.|[^'\\\n])*'|\"(?:\\.|[^\"\\\n])*\")"
    r"|(?P<number>\d[\w.]*)"
    rf"|(?P<name>(?:[^\W\d]|\$|{LETTER})(?:[\w$]|{LETTER})*)"
    r"|(?P<sign>[=!]==?|=>|\+[+=]|--|/\*|.)",
    re.DOTALL,
)
"""The next token of a script. A quote or `/*` that is a sign has no end."""
REGEX = re.compile(r"/(?:\\[^\n]|\[(?:\\[^\n]|[^\]\\\n])*\]|[^/\\\n\[])+/\w*")
TEMPLATE_TEXT = re.compile(r"(?:\\.|\$(?!\{)|[^`\\$])*", re.DOTALL)
ELEMENT = re.compile(r"<(?P<name>(?!const\s)[A-Za-z_$][\w$.:-]*(?=[\s/><])(?!\s*(?:extends\b|[,=]))|(?=>))")
"""The begin of an element in a `.tsx` file. `<T,>`, `<T extends X>` and `<const T>` begin a function."""
ELEMENT_TEXT = re.compile(r"[^{<]*")
TYPED = re.compile(r">(?:\s|//[^\n]*|/\*.*?\*/)*\(", re.DOTALL)
"""What stands behind the name of a type parameter: `<T>(value: T) => ...`."""
CLOSED = re.compile(r"</\s*(?P<name>[\w$.:-]*)\s*>")
QUOTED = re.compile(r"\"[^\"]*\"|'[^']*'")
"""The text of an attribute: it knows no escape and may hold line breaks."""
PAIRS = {"(": ")", "[": "]", "{": "}", "${": "}"}
HEADS = frozenset({"if", "while", "for", "with"})
"""The words whose parentheses end before a statement, so a `/` behind them begins a regular expression."""
MEMBER = frozenset({".", "#"})
"""The signs before a member of an object: whatever its name is, it is no word of the language and no constant."""
BEFORE_VALUE = frozenset(
    {"return", "typeof", "case", "in", "of", "delete", "void", "throw", "new", "else", "do", "yield", "await"}
    | {"instanceof", "default"}
)
"""The words that are no value, so what follows them is none that `/` divides or `<` compares; `of` is one only in the
head of a loop (`Reader.loops`)."""
DECLARES = frozenset({"const", "let", "var"})
"""The words that declare a name, unless they are one themselves; `using` declares one behind `await`
(`Reader.declares`)."""
PASSED = DECLARES | {"!", "of", "using", "await"}
"""What `Reader.divides`, `Reader.loops` and `Reader.declares` look past, at the tokens before it."""
DOUBTFUL = frozenset({"}", ">", "of", "yield", "await"})
"""What may end a value or stand before one, so that the `/` behind it has two readings (`Reader.either`)."""
APART = re.compile(r"\\.|\[(?:\\.|[^\]\\])*\]")
"""The signs of a regular expression that pair with nothing: an escaped one and a class (`[)]`)."""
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
    parts: tuple[str | tuple[Token, ...], ...] = ()
    """Of a template its texts and between them the tokens of its expressions: a text stands first and last."""
    places: tuple[int, ...] = ()
    """Of a template where each of its texts begins."""

    @property
    def value(self) -> str:
        return self.text[1:-1] if self.form in {"string", "template"} else self.text

    @property
    def nested(self) -> list[Token]:
        """The templates that are an expression of this one alone."""
        found = (part[0] for part in self.parts if not isinstance(part, str) and len(part) == 1)
        return [token for token in found if token.form == "template"]


@dataclass(frozen=True)
class Saved:
    """A place of a script with two readings, and how far everything had been read there (`Reader.either`)."""

    at: int
    levels: tuple[tuple[Level, str, int, int], ...]
    """Every open level with its opener and the number of its tokens and of its parts."""
    comments: int
    doubted: int


@dataclass
class Level:
    """What is open at a place of a script: a bracket, a template, the expression of one (`${`), the tag of an element
    (`<`), the types that tag names (`<T`) or its contents (`>`)."""

    opener: str
    start: int
    tokens: list[Token]
    """Where its tokens go: an expression of a template has its own list, anything else that of the level around."""
    name: str = ""
    parts: list[str | tuple[Token, ...]] = field(default_factory=list)
    places: list[int] = field(default_factory=list)
    """Of a template what `Token.parts` and `Token.places` hold."""


class Reader:
    """Reads a TypeScript source from its start to its end. A stack of what is open says what a character means: a
    quote, `//` or a backtick is another thing in a text, a template, a regular expression, a comment and the contents
    of an element. A few places have two readings (`either`): the reader takes the usual one first. When it cannot go
    on, it goes back to the last such place that has another reading left, so it reads every source that has a reading
    to its end. What failed from a place once is not tried from there again, so the number of such places does not
    matter. `problem` says why the first reading stopped before the end; nothing after that place is read."""

    def __init__(self, text: str, elements: bool) -> None:
        """`elements` says that the source is a `.tsx` file."""
        self.text, self.elements = text, elements
        self.at = 0
        self.saved: list[Saved] = []
        """The places read in the usual way that have another one."""
        self.failing: set[tuple[object, ...]] = set()
        """What was open at each of them (`state`)."""
        self.turned = -1
        """The place to read in the other way now."""
        self.doubted: list[tuple[int, str]] = []
        """The regular expressions that may be divisions, each with its place: what they hold is read as code too."""
        self.tokens: list[Token] = []
        self.levels = [Level("", 0, self.tokens)]
        self.comments: list[tuple[int, int]] = []
        self.heads: set[int] = set()
        """The places of the `)` that close the head of a statement (`HEADS`)."""
        self.problem = ""
        self.read()
        first = self.problem
        while self.problem and self.saved:
            self.back(self.saved.pop())
            self.read()
        self.problem = first if self.problem else ""

    def read(self) -> None:
        """Read on, up to the end or to a problem."""
        reads = {"`": self.template, "<": self.tag, "<T": self.types, ">": self.contents}
        while self.at < len(self.text) and not self.problem:
            reads.get(self.levels[-1].opener, self.code)()
        if len(self.levels) > 1 and not self.problem:
            self.stop(self.levels[-1].start, f"{self.levels[-1].opener} has no end")

    def either(self, at: int, usual: bool) -> bool:
        """The reading of the place `at`, which has two: the usual one, unless the source has no end that way."""
        if at == self.turned:
            self.turned = -1
            return not usual
        state = self.state(at)
        if state in self.failing:
            self.stop(at, "no reading from here has an end")
            return usual
        self.failing.add(state)
        levels = tuple((level, level.opener, len(level.tokens), len(level.parts)) for level in self.levels)
        self.saved.append(Saved(at, levels, len(self.comments), len(self.doubted)))
        return usual

    def state(self, at: int) -> tuple[object, ...]:
        """All that decides how the source is read from the place `at` on."""
        opened = tuple(
            (one.opener, one.name, frozenset(self.signs(one) & {"<", "=", ";"}) if one.name == "for" else None)
            for one in self.levels
        )
        lists = {id(one.tokens): one.tokens for one in self.levels}
        return at, opened, *(tuple(self.latest(tokens)) for tokens in lists.values())

    def latest(self, tokens: Sequence[Token]) -> Iterator[tuple[str, bool]]:
        """The last tokens that decide what follows them, and whether each closes the head of a statement: three, and
        between them the words and signs behind which the reader looks further back."""
        left = 3
        for token in reversed(tokens):
            yield token.text, token.start in self.heads
            left -= token.text not in PASSED
            if not left:
                return

    def back(self, saved: Saved) -> None:
        """Go back to a place, to read it in the other way."""
        self.at = self.turned = saved.at
        self.levels = []
        for level, opener, tokens, parts in saved.levels:
            level.opener = opener
            del level.tokens[tokens:], level.parts[parts:], level.places[parts:]
            self.levels.append(level)
        del self.comments[saved.comments :], self.doubted[saved.doubted :]
        self.heads = {place for place in self.heads if place < saved.at}
        self.problem = ""

    def stop(self, at: int, why: str) -> None:
        self.problem = f"line {self.text.count(chr(10), 0, at) + 1}: {why}"

    def without_comments(self) -> str:
        """The source with its comments blanked, so every offset and line stays."""
        pieces, at = [], 0
        for start, end in self.comments:
            pieces += [self.text[at:start], re.sub(r"[^\n]", " ", self.text[start:end])]
            at = end
        return "".join((*pieces, self.text[at:]))

    def template(self) -> None:
        """One text of a template, up to its end or to its next expression."""
        level = self.levels[-1]
        end = matched(TEMPLATE_TEXT, self.text, self.at).end()
        level.parts.append(self.text[self.at : end])
        level.places.append(self.at)
        if self.text.startswith("${", end):
            self.levels.append(Level("${", end, []))
            self.at = end + 2
            return
        self.at = end + 1
        if self.text.startswith("`", end):
            self.levels.pop()
            text = GAP.join(part for part in level.parts if isinstance(part, str))
            level.tokens.append(Token("template", f"`{text}`", level.start, tuple(level.parts), tuple(level.places)))

    def contents(self) -> None:
        """The contents of an element: a text up to an expression, another element or the end of this one."""
        self.at = matched(ELEMENT_TEXT, self.text, self.at).end()
        if self.text.startswith("{", self.at):
            self.code()
        elif closed := CLOSED.match(self.text, self.at):
            level, self.at = self.levels.pop(), closed.end()
            if closed["name"] != level.name:
                self.stop(level.start, f"<{level.name}> is closed by </{closed['name']}>")
        elif self.at < len(self.text) and not self.element():
            self.stop(self.at, "< begins no element")

    def element(self) -> bool:
        """Go into the tag that begins here; false when none does."""
        found = ELEMENT.match(self.text, self.at)
        if found is None:
            return False
        name, after, tokens = found["name"], found.end(), self.levels[-1].tokens
        if TYPED.match(self.text, after):  # a text in parentheses, or the type parameter of a function
            closed = re.compile(rf"</\s*{re.escape(name)}").search(self.text, after)
            if closed is None or not self.either(self.at, True):
                return False
        tokens.append(Token("sign", "<", self.at))
        self.levels.append(Level("<", self.at, tokens, name))
        self.at += 1
        return True

    def tag(self) -> None:
        """The next token of a tag: its name, its attributes or its end."""
        level = self.levels[-1]
        if quoted := QUOTED.match(self.text, self.at):
            level.tokens.append(Token("string", quoted.group(), self.at))
            self.at = quoted.end()
        elif self.text.startswith(("/>", ">"), self.at):
            level.tokens.append(Token("sign", ">", self.at))
            if self.text[self.at] == "/":
                self.levels.pop()
                self.at += 1
            level.opener = ">"
            self.at += 1
        elif self.text.startswith("<", self.at):
            self.types()
        else:
            self.code()

    def types(self) -> None:
        """The next token of the types a tag names (`<List<Row>`)."""
        level, sign = self.levels[-1], self.text[self.at]
        if sign not in "<>":
            return self.code()
        if sign == "<":
            self.levels.append(Level("<T", self.at, level.tokens))
        else:
            self.levels.pop()
        level.tokens.append(Token("sign", sign, self.at))
        self.at += 1
        return None

    def code(self) -> None:
        """The next token of code."""
        match, tokens = matched(READ, self.text, self.at), self.levels[-1].tokens
        form, word, start = str(match.lastgroup), match.group(), self.at
        if form == "sign" and word in {"/", "<"} and self.levels[-1].opener != "<":
            begins = not self.divides(tokens)
            if word == "<" and begins and self.elements and self.element():
                return None
            if word == "/":
                expression, doubt = REGEX.match(self.text, start), self.doubts(tokens)
                if expression is None and begins and not doubt:
                    return self.stop(start, "the regular expression has no end")
                if expression is not None and doubt:
                    begins = self.regex(expression.group(), start, begins)
                if expression is not None and begins:
                    match, form = expression, "regex"
                    self.doubted += [(start + 1, expression.group()[1:])] if doubt else []
        self.at = match.end()
        if form == "comment":
            self.comments.append(match.span())
        elif form == "sign":
            self.sign(word, start)
        elif form != "space":
            tokens.append(Token(form, match.group(), start))
        return None

    def sign(self, word: str, start: int) -> None:
        level = self.levels[-1]
        if word in {"'", '"', "/*"}:
            return self.stop(start, f"{word} has no end")
        if word in PAIRS.values():
            if PAIRS.get(level.opener) != word:
                return self.stop(start, f"{word} closes nothing")
            self.levels.pop()
            if level.opener == "${":
                return self.levels[-1].parts.append(tuple(level.tokens))
            if level.name in HEADS:
                self.heads.add(start)
        elif word in PAIRS or word == "`":
            *_, dot, before = "", "", *(token.text for token in level.tokens[-2:])
            name = "for" if (dot, before) == ("for", "await") else before
            self.levels.append(Level(word, start, level.tokens, "" if dot in MEMBER else name))
            if word == "`":
                return None
        level.tokens.append(Token("sign", word, start))
        return None

    def regex(self, found: str, start: int, usual: bool) -> bool:
        """Whether a doubtful `/` begins the regular expression `found`. None has a round bracket without its other one.
        One that would take the end of another bracket away is the less usual reading."""
        bare = APART.sub("", found)
        if unpaired(bare, "()") or unpaired(bare[::-1], ")("):
            return False
        return self.either(start, usual and not unpaired(bare, "[]") and not unpaired(bare, "{}"))

    def divides(self, tokens: Sequence[Token]) -> bool:
        """Whether a value ends with `tokens`, so that a `/` or `<` behind them is an operator."""
        *_, before, last = Token("sign", "", 0), Token("sign", "", 0), *tokens[-2:]
        if last.text == "!":  # `value!` or `!condition`
            return self.divides(tokens[:-1])
        if last.form == "sign":
            return last.text in {"]", "++", "--"} or (last.text == ")" and last.start not in self.heads)
        if last.form != "name" or last.text not in BEFORE_VALUE or before.text in MEMBER:
            return True
        return last.text == "of" and not self.loops(tokens[:-1])

    def loops(self, tokens: Sequence[Token]) -> bool:
        """Whether the `of` behind `tokens` is the word of a loop (`for (const x of xs)`) and no name: what the loop
        binds, or a value, ends in front of it.

        A known limit: only what stands before the `of` counts, so in `for (i < b, a > of / 2 / 3; ;)` the name `of` is
        taken for the word and `/ 2 /` for a regular expression. That hides no kind, because such a stretch is also
        read as code (`doubted`)."""
        if not self.looping() or self.declares(tokens):
            return False
        if tokens[-1].text == ">":  # it closes a type (`for (a as Array<b> of xs)`) and compares nothing
            return self.signs(self.levels[-1]) & {"<", "=", ";"} == {"<"}
        return tokens[-1].text == "}" or self.declares(tokens[:-1]) or self.divides(tokens)

    def looping(self) -> bool:
        """Whether the reader stands in the head of a loop itself, in no bracket in it."""
        return (self.levels[-1].opener, self.levels[-1].name) == ("(", "for")

    def signs(self, level: Level) -> set[str]:
        """The tokens so far of the head of a loop that `level` opens, without what stands in brackets."""
        depth, found = 0, set[str]()
        head = takewhile(lambda token: token.start > level.start, reversed(level.tokens))
        for token in reversed([*head]):
            depth -= token.text in {")", "]", "}"}
            if depth == 0:
                found.add(token.text)
            depth += token.text in {"(", "[", "{"}
        return found

    def declares(self, tokens: Sequence[Token]) -> bool:
        """Whether `tokens` end with the word that declares the name behind it. Such a word is a name itself behind
        another one (`const using`), behind a `.` and, `using` before the `of` of a loop, without `await`."""
        *_, before, last = Token("sign", "", 0), Token("sign", "", 0), *tokens[-2:]
        if last.text == "using":
            return before.text == "await"
        return last.text in DECLARES and before.text not in MEMBER and not self.declares(tokens[:-1])

    def doubts(self, tokens: Sequence[Token]) -> bool:
        """Whether a `/` behind `tokens` may divide and may begin a regular expression as well. Outside the head of a
        loop `of` is a name."""
        *_, before, last = Token("sign", "", 0), Token("sign", "", 0), *tokens[-2:]
        if last.text == "of" and not self.looping():
            return False
        return last.form in {"sign", "name"} and last.text in DOUBTFUL and before.text not in MEMBER


def unpaired(text: str, pair: str) -> bool:
    """Whether a closing bracket stands in `text` without the opening one before it."""
    depth = 0
    for sign in text:
        depth += (sign == pair[0]) - (sign == pair[1])
        if depth < 0:
            return True
    return False


def matched(pattern: re.Pattern[str], text: str, at: int) -> re.Match[str]:
    """The match of a pattern that fits at every place."""
    found = pattern.match(text, at)
    assert found is not None
    return found


def loose(start: int, text: str) -> Iterator[Token]:
    """The names, the texts and the signs in a part of a script that may be code, without what opens or closes."""
    for match in READ.finditer(text):
        form, word = str(match.lastgroup), match.group()
        if form not in {"space", "comment"} and word not in {*PAIRS, *PAIRS.values(), "`", "'", '"', "/*"}:
            yield Token(form, word, start + match.start())


def expressions(tokens: Iterable[Token]) -> Iterator[Sequence[Token]]:
    """The tokens of every expression in the templates among `tokens`, also in the templates of an expression."""
    for token in tokens:
        for part in token.parts:
            if not isinstance(part, str):
                yield part
                yield from expressions(part)


class Script:
    """One TypeScript module: its code without comments, its tokens, its declarations and its imports."""

    def __init__(self, source: str, text: str) -> None:
        self.source = source
        reader = Reader(text, source.endswith(".tsx"))
        self.problem, self.code, self.tokens = reader.problem, reader.without_comments(), reader.tokens
        self.starts = [token.start for token in self.tokens]
        # the expressions of the templates stand behind the code, each behind a sign that belongs to neither side
        for inner in expressions(tuple(self.tokens)):
            self.tokens += [Token("sign", ";", inner[0].start if inner else 0), *inner]
        for start, inside in reader.doubted:
            self.tokens += [Token("sign", ";", start), *loose(start, inside)]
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
            elif token.text in {")", "]", "}"}:
                _, start, keys = stack.pop()
                if keys:
                    yield start, frozenset(keys)
            elif stack and stack[-1][0] == "{" and token.form in {"name", "string"}:
                [before], [after] = self.near(index - 1, 1), self.near(index + 1, 1)
                if before in {"{", ","} and after == ":":
                    stack[-1][2].add(token.value)

    def asked_lists(self) -> Iterator[tuple[int, frozenset[str]]]:
        """The texts of every list that is written where it is asked for a value (`['a', 'b'].includes(...)`), with
        its place."""
        opened: list[int] = []
        for index, token in enumerate(self.tokens):
            if token.text == "[":
                opened.append(index)
            elif token.text == "]":
                start, after = opened.pop(), self.near(index + 1, 6)
                after = after[2:] if after[:2] == ["as", "const"] else after
                if after[after[0] == ")" :][:3] == [".", "includes", "("]:
                    listed = self.tokens[start:index]
                    yield self.tokens[start].start, frozenset(part.value for part in listed if part.form == "string")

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


def joined_with(tokens: Sequence[Token]) -> Iterator[list[int]]:
    """The operands of every chain of `+`, by their place among `tokens`; -1 for one that is more than one name or
    text, such as a call or a field, which also ends the chain, and for what `+=` goes on with."""
    chain: list[int] = []
    ends = {"string", "template", "name"}
    padded = [*tokens, Token("sign", "", 0), Token("sign", "", 0)]
    for index, token in enumerate(tokens):
        if token.text not in {"+", "+="} or index == 0:
            continue
        if not chain:
            alone = token.text == "+" and tokens[index - 1].form in ends
            alone = alone and (index < 2 or tokens[index - 2].text not in MEMBER)
            chain = [index - 1 if alone else -1]
        after, sign = padded[index + 1], padded[index + 2]
        whole = after.form in ends and sign.text not in {".", "(", "["}
        chain.append(index + 1 if whole else -1)
        if not whole or sign.text != "+":
            yield chain
            chain = []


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
        self._whole: dict[tuple[str, str], str] = {}
        """The text of each constant that joins some."""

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
                text = self.sum_of(source, value)
                if text:
                    self._whole[key] = text
                parts = [
                    frozenset({token.value}) if token.form in {"string", "template"} else self.held(source, token.text)
                    for part in (value, *expressions(value))
                    for token in part
                    if token.form != "sign"
                ]
                # beside a joined text its parts stay, but for a whole SQL statement
                kept = () if STATEMENT.match(text) else parts
                self._held[key] = frozenset({text} if text else ()).union(*kept)
            elif name in script.imports:
                path, original = script.imports[name]
                place = self.resolve(source, path)
                self._held[key] = self.held(place, original)
                if place is not None and (place, original) in self._whole:
                    self._whole[key] = self._whole[place, original]
        return self._held[key]

    def exact(self, source: str | None, name: str) -> frozenset[str]:
        """The strings the constant `name` holds, of a joined text that text alone."""
        held = self.held(source, name)
        whole = self._whole.get((source, name)) if source is not None else None
        return held if whole is None or len(held) == 1 else frozenset({whole})

    def pieces(
        self, source: str, tokens: Sequence[Token], chain: Iterable[int], seen: Container[int] = ()
    ) -> list[str]:
        """The texts a chain of `+` joins; `GAP` for an operand that is no constant text."""
        return [piece for at in chain for piece in (self.texts(source, tokens[at], seen) if at >= 0 else [GAP])]

    def texts(self, source: str, token: Token, seen: Container[int] = ()) -> list[str]:
        """The texts a token stands for: its own, that of a constant or those of a template, there with `TOLD` before
        a text behind one of the places `seen`."""
        if token.form == "string":
            return [token.value]
        if token.form == "template":
            found: list[str] = []
            for number, part in enumerate(token.parts):
                if isinstance(part, str):
                    found.append(TOLD + part if token.places[number // 2] - 1 in seen else part)
                else:
                    found += self.texts(source, part[0], seen) if len(part) == 1 else [GAP]
            return found
        held = self.exact(source, token.text) if token.form == "name" else frozenset[str]()
        return list(held) if len(held) == 1 else [GAP]

    def sum_of(self, source: str, value: Sequence[Token]) -> str:
        """The text of a constant that is one template or one chain of `+` of constant texts, empty for any other."""
        chains = list(joined_with(value))
        if len(value) == 1 and value[0].form == "template":
            chains = [[0]]
        if len(chains) != 1 or len(value) != 2 * len(chains[0]) - 1:
            return ""
        pieces = self.pieces(source, value, chains[0])
        return "" if GAP in pieces else "".join(pieces)

    def built(self, registry: Registry, source: str, seen: Container[int]) -> Iterator[int]:
        """The places of the kinds put together with `+` or in a template, but for those at the places `seen`, each the
        `}` before the ending of a kind, which `words_of` has reported."""
        tokens = self.modules[source].tokens
        read: set[int] = set()
        for chain in joined_with(tokens):
            if made := made_of(registry, self.pieces(source, tokens, chain, seen)):
                read |= {tokens[at].start for at in chain if at >= 0 and tokens[at].form == "template"}
                yield from [tokens[max(chain)].start] * made
        for token in tokens:  # an expression of a template stands behind it
            if token.start in read:
                read |= {part.start for part in token.nested}
            elif token.form == "template" and (made := made_of(registry, self.texts(source, token, seen))):
                read |= {part.start for part in token.nested}
                yield from [token.start] * made

    def holders(self, registry: Registry) -> Iterator[str]:
        """The constants, own and imported, that name a kind, the ending of one or a provider."""
        for source, script in self.modules.items():
            for name in (*script.constants, *script.imports):
                if registry.leading(self.held(source, name)):
                    yield name

    def scan(self, registry: Registry, source: str) -> list[Found]:
        script = self.modules[source]
        found: list[Found] = []

        def add(offset: int, shape: str, what: str) -> None:
            found.append(Found(source, script.where(offset), shape, what, script.line(offset)))

        def values(token: Token, before: Token | None, first: Token | None) -> tuple[frozenset[str], frozenset[str]]:
            """The texts a token holds, and those it is (`exact`)."""
            if token.form in {"string", "template"}:
                return frozenset({token.value}), frozenset({token.value})
            place: str | None = source if token.form == "name" else None
            spread = first is not None and first.text == "."
            if before is not None and before.text == "." and not spread:
                path = script.namespaces.get(first.text) if first is not None else None
                place = self.resolve(source, path) if path is not None else None
            return self.held(place, token.text), self.exact(place, token.text)

        words = list(words_of(registry, script.code))
        for place in (*words, *lists_of(registry, script)):
            add(*place)
        for start in self.built(registry, source, {start for start, shape, _what in words if shape == "built"}):
            add(start, "built", "_subscription")
        padded: list[Token | None] = [None, None, *script.tokens, None, None]
        for index, token in enumerate(script.tokens, start=2):
            first, before, after = padded[index - 2], padded[index - 1], padded[index + 1]
            held, exact = values(token, before, first)
            if token.form == "name" and not any(start <= token.start < end for start, end in script.silent):
                declares = before is not None and before.text in {"const", "let"}
                if not declares and registry.some(kind for text in held for kind in registry.named(text)):
                    add(token.start, "alias", token.text)
            signs = {side.text for side in (before, after) if side is not None}
            if signs & {"===", "!==", "==", "!=", "case"} and registry.some(registry.providers(held)):
                add(token.start, "provider", registry.shown(held))
            elif len(exact) == 1 and script.fixed(index - 2) and registry.some(registry.providers(exact)):
                add(token.start, "value", registry.shown(exact))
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
    for match in re.finditer(rf"\}}{SUFFIX}", code):
        yield match.start(), "built", "_subscription"


def lists_of(registry: Registry, script: Script) -> Iterator[tuple[int, str, str]]:
    """The tables, types and lists of a script that name some providers, but not all: place, shape and names."""
    listed = [
        (start, "provider", keys) for start, keys in script.objects() if keys <= registry.marks.keys() | OTHER_PROVIDERS
    ]
    listed += [(start, "value", texts) for start, texts in script.unions()]
    listed += [(start, "provider", texts) for start, texts in script.asked_lists()]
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


class ContractScan:
    """The findings of one JSON file of `contracts/`: a description, a list of values or another rule that names some of
    the kinds, but not all of them, and the words for one kind."""

    def __init__(self, registry: Registry, source: str, text: str) -> None:
        self.registry, self.source = registry, source
        self.document, self.lines = json.loads(text), text.splitlines()
        self.found: list[Found] = []
        self.line = 0
        """How many lines the walk has passed; it meets the names and texts in the order they are written."""
        self.listed: dict[tuple[str, ...], set[str]] = {}
        """The texts that stand at each place (`steps`)."""
        self.allowed: dict[tuple[str, ...], set[str]] = {}
        """The values each schema allows by all of its `VALUE_KEYS` together, those of alternatives joined."""
        self.names: dict[tuple[str, ...], tuple[frozenset[str], frozenset[str]]] = {}
        """The kinds each place names and those whose providers it names (`together`)."""

    def run(self) -> list[Found]:
        self.collect(self.document, ())
        self.visit(self.document, (), True, frozenset())
        return self.found

    def add(self, path: tuple[str, ...], shape: str, what: str) -> None:
        self.found.append(Found(self.source, ".".join(path) or "(file)", shape, what, self.line))

    def reach(self, text: str, after: str = "") -> None:
        """Move on to the line that holds `text`; `after` is the colon of a key."""
        written = {json.dumps(text) + after, json.dumps(text, ensure_ascii=False) + after}
        rest = range(max(self.line - 1, 0), len(self.lines))
        self.line = next((at + 1 for at in rest if any(form in self.lines[at] for form in written)), self.line)

    def collect(self, value: Any, path: tuple[str, ...]) -> None:
        """Gather the texts and the values allowed at each place."""
        for step, part in steps(value, path):
            self.collect(part, step)
        if isinstance(value, str):
            self.listed.setdefault(path, set()).add(value)
        elif isinstance(value, dict) and (rules := [texts_in(value[key]) for key in VALUE_KEYS & value.keys()]):
            self.allowed.setdefault(path, set()).update(set.intersection(*rules))

    def visit(self, value: Any, path: tuple[str, ...], rule: bool, told: frozenset[str]) -> None:
        """`rule` is false below a keyword of a schema that states none (`PLAIN_KEYS`); `told` are the fields whose
        declaration is a finding (`declared`), so a `required` that names them again is none."""
        if isinstance(value, str):
            self.reach(value)
            if rule and not (path[-2:] == ("required", "*") and value in told):
                self.judge(value, path)
        elif isinstance(value, dict):
            told |= self.declared(value)
            if rule and self.registry.some(self.registry.providers(value)):
                self.add(path, "provider", self.registry.shown(value))
        for step, part in steps(value, path):
            if isinstance(value, dict):
                self.reach(step[-1], ":")
                for shape, what in self.key_shapes(value, step[-1], path) if rule else ():
                    self.add(step, shape, what)
            stays = isinstance(value, list) or step[-1] in IN_PLACE or step[-1] == "required"
            states = step[-1] not in PLAIN_KEYS or path[-1:] == ("properties",)
            self.visit(part, step, rule and states, told if stays else frozenset())

    def key_shapes(self, fields: Mapping[str, Any], key: str, path: tuple[str, ...]) -> Iterator[tuple[str, str]]:
        """What the name `key` of one of the `fields` at `path` shows; the names together may name every kind."""
        patterns = path[-1:] == ("patternProperties",)
        for shape, what in texts_of(self.registry, PATTERN_SIGN.sub(" ", key) if patterns else key):
            names = (PATTERN_SIGN.sub(" ", name) if patterns else name for name in fields)
            if shape != "kind" or self.registry.some(kind for name in names for kind in self.registry.named(name)):
                yield shape, what

    def declared(self, schema: Mapping[str, Any]) -> frozenset[str]:
        """The fields that the `properties` of a schema, or of a schema it holds `IN_PLACE`, declare and whose
        declaration is a finding there."""
        fields = schema.get("properties")
        names: frozenset[str] = frozenset()
        if isinstance(fields, dict):
            apart = self.registry.marks.keys() if self.registry.some(self.registry.providers(fields)) else ()
            names = frozenset(name for name in fields if name in apart or any(self.key_shapes(fields, name, ())))
        parts = (schema[key] for key in IN_PLACE & schema.keys())
        inner = (part for held in parts for part in (held if isinstance(held, list) else [held]))
        return names.union(*(self.declared(part) for part in inner if isinstance(part, dict)))

    def together(self, path: tuple[str, ...]) -> tuple[frozenset[str], frozenset[str]]:
        """The kinds that the texts and the allowed values of a place name, and those whose providers they are. A
        `const` counts with what its alternatives allow, not with an `enum` beside it."""
        if path not in self.names:
            values = path[-1:] and path[-1] in VALUE_KEYS
            texts = self.allowed.get(path[:-1], set()) if values else set()
            texts = texts | (self.listed[path] if path[-1:] != ("const",) else set())
            kinds = frozenset(kind for text in texts for kind in self.registry.named(text))
            self.names[path] = kinds, self.registry.providers(texts)
        return self.names[path]

    def judge(self, text: str, path: tuple[str, ...]) -> None:
        """A text of its own, or one of the values its place allows."""
        last = path[-1] if path else ""
        names = {text} if last in {"enum", "const", "default"} or path[-2:] == ("required", "*") else set()
        if last == "pattern":
            text = PATTERN_SIGN.sub(" ", text)
            names = set(re.findall(r"[\w-]+", text))
        kinds, providers = (frozenset[str](), frozenset[str]()) if last in ALONE_KEYS else self.together(path)
        partial = self.registry.some(kinds | self.registry.named(text))
        for shape, what in texts_of(self.registry, text):
            if shape != "kind" or partial:
                self.add(path, shape, what)
        own = self.registry.providers(names)
        if own and self.registry.some(providers | own):
            self.add(path, "value", self.registry.shown(names))


def texts_in(values: Any) -> set[str]:
    """The texts among the values an `enum` or a `const` allows."""
    return {value for value in (values if isinstance(values, list) else [values]) if isinstance(value, str)}


def steps(value: Any, path: tuple[str, ...]) -> Iterator[tuple[tuple[str, ...], Any]]:
    """The parts of a contract's value, each with its place. The values of a list of `VALUE_KEYS` stand at one, and so
    do the texts of a list and the branches of `BRANCHES`; any other part of a list, a condition of `allOf` for
    example, is a place of its own."""
    if isinstance(value, dict):
        for key, part in value.items():
            yield (*path, key), part
    elif isinstance(value, list):
        for number, part in enumerate(value):
            apart = isinstance(part, dict | list) and path[-1:] not in BRANCHES
            yield path if path and path[-1] in VALUE_KEYS else (*path, str(number) if apart else "*"), part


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


def contract(source: str) -> bool:
    """Whether a file below `contracts/` is a schema or a list the scan reads: no history, no example and not the
    registry."""
    return (
        source.endswith(".json")
        and not source.endswith(".example.json")
        and source != REGISTRY
        and not source.startswith(NO_CONTRACT)
    )


def chosen(files: Mapping[str, bytes]) -> dict[str, str]:
    """The scanned files among `files` with their texts."""
    contracts = {data for name, data in files.items() if name.startswith(CONTRACTS) and name.endswith(".json")}
    texts = {
        name: data.decode("utf-8") for name, data in files.items() if not name.startswith(CONTRACTS) or contract(name)
    }
    return {
        name: text
        for name, text in texts.items()
        if name.startswith(CONTRACTS) or not excluded(name, text, name.endswith(".json") and files[name] in contracts)
    }


def sources(root: Path = ROOT) -> dict[str, str]:
    """The scanned files of the working tree with their texts, by their path from the root."""
    return chosen(read_tree(root))


def module_name(source: str) -> str:
    return source.removeprefix("src/").removesuffix(".py").removesuffix("/__init__").replace("/", ".")


def unread(texts: Mapping[str, str], pages: Mapping[str, Script]) -> list[str]:
    """The scripts among `texts` that `Reader` does not read to the end: what stands after that place would pass
    unseen. `pages` are those a scan has read."""
    found: list[str] = []
    for source, text in texts.items():
        if source.endswith((".ts", ".tsx")):
            page = pages.get(source)
            if problem := page.problem if page else Reader(text, source.endswith(".tsx")).problem:
                found.append(f"{source}: {problem}: this check cannot read the file to its end")
    return found


@dataclass(frozen=True)
class Read:
    """The sources a scan has parsed: what it makes of one depends on its name and its text alone."""

    texts: Mapping[str, str] = field(default_factory=dict)
    modules: dict[str, Module] = field(default_factory=dict)
    pages: dict[str, Script] = field(default_factory=dict)

    def again(self, texts: Mapping[str, str]) -> Read:
        """What stays of it for a scan of `texts`: the sources that are the same there."""
        ours, theirs = (
            {module_name(source): text for source, text in some.items() if source.endswith(".py")}
            for some in (self.texts, texts)
        )
        return Read(
            texts,
            {name: module for name, module in self.modules.items() if ours[name] == theirs.get(name)},
            {source: page for source, page in self.pages.items() if self.texts[source] == texts.get(source)},
        )


MANY = 50
"""From how many Python files on several processes judge them: fewer take one process about a second."""


def judged(registry: Registry, python: Python, files: Sequence[str], processes: int = 1) -> dict[str, list[Found]]:
    """The places of each of these Python files. What is found in one does not depend on the others being judged, so
    with several `processes` each judges its share, and the answer is the same. Every further process is a copy of this
    one (`fork`), which holds the parsed modules already; its answer holds plain values alone, since a module loaded
    from a file knows its classes by no name."""

    def judge(share: Sequence[str]) -> dict[str, list[Found]]:
        return {source: PythonScan(registry, python, module_name(source), source).run() for source in share}

    count = processes if len(files) >= MANY else 1
    context = multiprocessing.get_context("fork")
    others: list[tuple[BaseProcess, Connection]] = []
    for number in range(1, count):
        answer, sender = context.Pipe(duplex=False)
        # without the ends of the pipes it inherits, so each pipe ends when the process that writes to it is gone
        inherited = [*(pipe for _process, pipe in others), answer]

        def work(number: int = number, sender: Connection = sender, inherited: list[Connection] = inherited) -> None:
            with suppress(Exception):
                for pipe in inherited:
                    pipe.close()
                found = judge(files[number::count])
                sender.send({source: [astuple(place) for place in places] for source, places in found.items()})

        process = context.Process(target=work, daemon=True)
        process.start()
        sender.close()
        others.append((process, answer))
    found = judge(files[::count])
    for number, (other, answer) in enumerate(others, start=1):
        try:
            found |= {source: [Found(*place) for place in places] for source, places in answer.recv().items()}
        except (EOFError, OSError):
            # it broke, before its answer or within it: this process judges the files and meets the same error, or none
            found |= judge(files[number::count])
        other.join()
    return found


@uncollected()
def scan(
    registry: Registry,
    texts: Mapping[str, str],
    read: Read | None = None,
    wanted: Container[str] | None = None,
    processes: int = 1,
) -> list[Found]:
    """Every place of `texts` that names or singles out a kind. `read` gives the sources parsed before and takes the
    others. With `wanted` the places of other Python files are left out: judging them takes most of the time, so that
    many `processes` share it (`judged`). The constants are followed through all files either way, so what is found in
    a wanted one stays the same."""
    read = read or Read(texts)
    modules, pages = read.modules, read.pages
    python = Python(
        registry,
        relevant(
            registry,
            {module_name(source): text for source, text in texts.items() if source.endswith(".py")},
            lambda some: Python(registry, some, modules).holders(),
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
    files = [
        source
        for source in texts
        if source.endswith(".py") and module_name(source) in python.modules and (wanted is None or source in wanted)
    ]
    # the longest first, so that every process gets about the same
    places = judged(registry, python, sorted(files, key=lambda source: -len(texts[source])), processes)
    found: list[Found] = []
    for source, text in texts.items():
        if source.endswith(".py"):
            found += places.get(source, [])
        elif source.endswith((".ts", ".tsx")):
            if source in scripts.modules:
                found += scripts.scan(registry, source)
        elif source.startswith(CONTRACTS):
            # the schema of one kind is named after it and belongs to its provider, like the provider's module
            if PurePosixPath(source).stem not in registry.kinds:
                found += ContractScan(registry, source, text).run()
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
        if not isinstance(entry["why"], str) or not entry["why"].strip():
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


@dataclass(frozen=True)
class Base:
    """What the scan finds in the merge base, a renamed file under its new name alone, and the new name of each."""

    counts: Mapping[str, Counter[str]] = field(default_factory=dict)
    renamed: Mapping[str, str] = field(default_factory=dict)


def growth(
    base: Mapping[str, Mapping[str, Any]], head: Mapping[str, Mapping[str, Any]], held: Base | None = None
) -> list[str]:
    """What the list `head` allows beyond the list `base`: more in an entry, or more of a shape in all files together.
    A file `base` does not list takes what other entries give up, so a renamed or split file keeps its places. `held`
    are the places of the base that may be listed as well (`raised`): each counts once, so the entry of a renamed file
    counts under the new name too."""
    held = held or Base()
    before, after = listed(base), listed(head)
    before = {held.renamed.get(source, source): places for source, places in before.items()}
    for source, places in held.counts.items():
        if room := after.get(source, Counter()) & places:
            before[source] = before.get(source, Counter()) | room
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
            count = "1 attempt" if number == 1 else f"{number} attempts"
            last = "its only attempt" if number == 1 else f"the last of {count}"
            reason = f"failed after {count} ({said})" if said else f"took longer than {FETCH_SECONDS:g} s in {last}"
            early = ", no time left for a repeat" if number < attempts else ""
            raise NoBaseError(f"{what} {reason}{early}")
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
        source = ("origin", f"+refs/heads/develop:{BASE_REF}")

        def fetch() -> tuple[str, ...]:
            shallow = git(root, "rev-parse", "--is-shallow-repository") == b"true\n"
            return (*FETCH, "--filter=blob:none", *(["--unshallow"] if shallow else []), *source)

        def again() -> tuple[str, ...] | None:
            return None if git(root, "merge-base", BASE_REF, "HEAD") else fetch()

        limited(root, f"the fetch of {BASE_NAME}", *fetch(), attempts=FETCH_ATTEMPTS, again=again)
        found = git(root, "merge-base", BASE_REF, "HEAD")
    if not found:
        raise NoBaseError(f"no merge base with {BASE_NAME} found")
    return found.decode().strip()


def blobs(root: Path, commit: str, *areas: str) -> dict[str, str]:
    """The files below `areas` in `commit` that this script reads, each with the ID of its contents. A clone without
    trees fetches them here; NoBaseError when it cannot, so a listing that failed never passes for an empty one."""
    # repeated like the comparison of renamed files: only the fetch of trees can fail now and then, and a repeat reads
    # the same commit again and keeps the trees an attempt before brought
    ls_tree = ("ls-tree", "-r", "-z", commit, "--", *areas)
    listing = limited(root, "listing the files of the merge base", *ls_tree, attempts=FETCH_ATTEMPTS)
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


def raised(
    root: Path, base: str, entries: Mapping[str, Mapping[str, Any]], held: Callable[[], Base] | None = None
) -> list[str]:
    """What `entries` allow beyond the allow-list of the commit `base` (`growth`): nothing when `base` has no check yet,
    NoBaseError when its list cannot be read. A branch that changes this script may also list what `base` holds
    already: a scan that finds more finds places nobody has listed. `held` gives them when they are read already
    or needed again."""
    check = blobs(root, base, CHECK)
    if not check:
        return []
    files = read_commit(root, base, ALLOW_LIST)
    before = {name: json.loads(data) for name, data in files.items() if name.endswith(".json")}
    here = git(root, "hash-object", "--", CHECK)
    changed = here is not None and here.decode().strip() != check[CHECK]
    if not changed:
        return growth(before, entries)
    # what `entries` do not list counts for nothing in `growth`
    held = held or partial(read_base, root, load_registry(root), base, wanted=listed(entries).keys())
    return growth(before, entries, held())


def read_base(
    root: Path, registry: Registry, base: str, read: Read | None = None, wanted: Container[str] | None = None
) -> Base:
    """The places of `base`, the merge base, found by this scan with the registry of the base (`registry` before
    there was one), so a kind the branch registers makes the lists that leave it out its own findings. A renamed file
    counts under its new name and no longer under the old one. NoBaseError when the base cannot be read. `read` are the
    sources of the branch, parsed already, and `wanted` the files, by their new names, whose counts are asked for: a
    count of another Python file may be missing (`scan`)."""
    files = read_commit(root, base, *AREAS)
    # in a partial clone git fetches here what it compares and this script does not read, a moved picture for example;
    # that fetch meets the network like the others, and a repeat only reads again and keeps what came before
    diff = ("diff", "--name-status", "-z", "-M", "--diff-filter=R", base, "--", *AREAS)
    renamed = limited(root, "the comparison of renamed files", *diff, attempts=FETCH_ATTEMPTS)
    parts = renamed.decode().split("\0")  # R<likeness>, old name, new name, ...
    moved = dict(zip(parts[1::3], parts[2::3], strict=True))
    texts = chosen(files)
    if wanted is not None:
        wanted = {source for source in texts if moved.get(source, source) in wanted}
    before = registry_of(files[REGISTRY]) if REGISTRY in files else registry
    counts = counted(scan(before, texts, read.again(texts) if read else None, wanted))
    return Base({moved.get(source, source): places for source, places in counts.items()}, moved)


@uncollected()
def main(argv: Sequence[str], root: Path = ROOT, processes: int = 1) -> int:
    """`processes` judge the files; only the script itself asks for several, since a copy of a process with threads may
    hang."""
    if len(argv) > 1 or not set(argv) <= {"--all", "--shrink"}:
        print(__doc__)
        return 2
    registry, texts = load_registry(root), sources(root)
    read = Read(texts)
    places = scan(registry, texts, read, processes=processes)
    if problems := unread(texts, read.pages):
        print(*problems, sep="\n")
        return 1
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
        reading, asked = partial(read_base, root, registry, base, read), {source for source, *_ in above}
        held = cache(partial(reading, asked | listed(entries).keys()))
        grown = raised(root, base, entries, held)
        # `raised` reads the base only for a branch that changes this script; without that fewer files are asked for
        before = (held() if held.cache_info().currsize else reading(asked)).counts if above else None
    except NoBaseError as reason:
        print(f"{reason}: compared with the allow-list alone")
    for problem in grown:
        print(f"{ALLOW_LIST}: {problem}: {GROWN}")
    return 1 if added(above, before, places, entries) or grown else 0


def added(
    above: Iterable[tuple[str, str, int, int]],
    base: Mapping[str, Counter[str]] | None,
    places: Sequence[Found],
    entries: Mapping[str, Mapping[str, Any]],
) -> bool:
    """Report what stands above the allow-list, and whether this branch added any of it: only that fails. `base` holds
    the counts of the merge base, None when there is none; then the list alone decides. The last line counts what the
    branch inherits, by the part whose entry names the file, so nobody has to add up the hints."""
    failed = False
    parts = {entry["source"]: name.partition("/")[0] for name, entry in entries.items()}
    inherited: Counter[str] = Counter()
    files: set[str] = set()
    for source, shape, count, allowed in above:
        before = None if base is None else base.get(source, Counter())[shape]
        figures = f"{source}: {count} places of the shape {shape}, {allowed} allowed"
        if before is not None:
            figures += f", {before} at the merge base with {BASE_NAME}"
            if before > allowed:
                inherited[parts.get(source, NO_PART)] += min(count, before) - allowed
                files.add(source)
            if count <= before:
                print(f"hint: {figures}: not added by this branch, still to be repaired")
                continue
        failed = True
        print(f"{figures}:")
        for place in places:
            if (place.source, place.shape) == (source, shape):
                print(f"  {place}")
    if inherited:
        shares = ", ".join(f"{part} {number}" for part, number in sorted(inherited.items()))
        print(f"{INHERITED}: {inherited.total()} in {len(files)} files ({shares})")
    return failed


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], processes=os.cpu_count() or 1))
