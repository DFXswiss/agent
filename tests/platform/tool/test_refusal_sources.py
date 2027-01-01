"""The guard over the sources of the agent tool (ADR-4749, 11-agent-access.md section 8.4): no code path hides that the
hub refused a part of a command's effect. `test_refusal_guard.py` proves the same by running every writing command.

Three patterns hid such refusals, and each fails here:

- **swallowed**: an `except` around a write of the hub that catches the tool's failure and goes on without a word. Every
  path through the handler raises, or accounts for the write with the shared helper (`agent_platform.refusals`:
  `refuse`, `not_done`, `settled`), itself or through a function that does, or says itself that it sends the write
  `again` (the ledger keeps it until that succeeds). `not_read` is no account of a write: the answer stays a success.
  What writes is found through the calls of the tool: a request with a method that is no read, and every function that
  reaches one. A method with the name of a container's (`add`, `update`, `remove`) counts when a class of the tool has
  a method of that name that certainly writes, unless the object is known to be a container.
- **own field**: a field that says something was refused, skipped or left (`FIELD`) in a function that does not name it
  with the shared helper: the caller of the command reads `ok`, not a field nobody told it about.
- **own success**: `ok: true` built outside of the helper. `cli.execute` closes every answer (`Ledger.close`), so a
  second place that says `ok` is a second truth.

`src/agent_cli`, the local tool, sends the hub no request, so only a `"ok": True` beside a refusal field can hide one
there. `ALLOWED` names every place that has the pattern and hides nothing, each with its reason and the number of times;
an entry that no longer fits fails as well.

A new command fails here until it stands in one of the tables of `refusal_cases.py`.
"""

from __future__ import annotations

import ast
import re
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

import pytest

from agent_platform import cli, lookup

from . import refusal_cases as cases

SOURCES = Path(__file__).resolve().parents[3] / "src"
TOOL, LOCAL = "agent_platform", "agent_cli"
HELPER = "refusals"
ACCOUNTS = {"refuse", "not_done", "settled"}
"""The names that account for a refused write."""
NAMES = ACCOUNTS | {"not_read"}
"""The names that tell the caller of a field in the answer."""
AGAIN = f"{HELPER}.again"
CAUGHT = {"PlatformError", "Exception", "BaseException"}
READS = {"GET", "HEAD"}
FIELD = re.compile(r"refus(ed|al|als)|skipped|left|failed|errors?|[a-z_]+_(error|failed)|not_read|unreadable")

ALLOWED: dict[str, dict[str, tuple[int, str]]] = {
    "swallowed": {
        "alone._send_once_more": (1, "sent again at once with the same body; a second lost answer is raised"),
        "claude.watch": (1, "a round of the service, which prints its own failure and runs again (`refusals.apart`)"),
        "cli.run": (2, "the end of every command: it prints the failure as the answer"),
        "connector._staged_run": (1, "the failure itself is the answer of the call"),
        "displays.read": (1, "a reader of the local tool, which names the code in `unknown`"),
        "hostbridge._polled": (2, "a round of the service; the next one asks again"),
        "hostbridge.close_browser": (1, "the end of the service: closing its browser window has no effect at the hub"),
        "hostbridge.serve": (3, "a round of the service, which prints its outcome and answers the request as failed"),
        "hostchrome.Browser.close": (1, "closes the connection to the browser on this computer, not at the hub"),
        "identities.rewrap_own": (1, "raised once every other record was tried"),
        "kas_mailbox._check": (1, "a row with the result `failed`, which ends the command as `kas_incomplete`"),
        "kas_mailbox._take_over": (1, "a row with the result `failed`, which ends the command as `kas_incomplete`"),
        "kas_mailbox._work": (1, "rows with the result `failed`, which end the command as `kas_incomplete`"),
        "mailboxes.resign_replaced": (
            1,
            "raised once every other record was tried; a record that is gone needs nothing",
        ),
        "mergeafter.shown": (1, "only reads: it gives `of_pull` no setting to write"),
        "ownlogins.into_others": (1, "stored with an address still due, which is raised after the others"),
        "pairing.Pairing._claim": (1, "kept in `failure`, which the wait for the browser raises"),
        "ptyrelay.Relay._in": (1, "what a person types into a terminal passes on unchanged; no effect at the hub"),
        "subscriptions.resign_replaced": (
            1,
            "raised once every other record was tried; one that is gone needs nothing",
        ),
        "taskimport.Retrying.call": (1, "sent again after the wait the hub asked for, and raised when that is used up"),
        "telegramlogin.main": (1, "a program of its own: it prints the failure and ends with 1"),
        "vault.reseal_personal": (1, "raised once every other item was tried"),
        "wgsettings.publish_constraints": (
            1,
            "returned as the reason; the write itself stands in `refused` (the ledger)",
        ),
        "window._create": (1, "the answer was lost: the task is looked up, and sent again or `settled`"),
        "windowfiles.Filter.feed": (1, "the text of a paste passes on unchanged; no effect at the hub"),
    },
    "own field": {
        "claude._duplicate": (1, "the detail of a failure it builds, which is never printed"),
        "connector._Handler._refuse": (1, "an HTTP error status of the connector's own server"),
        "connector._parse": (1, "an error of the protocol the connector speaks"),
        "connector.answer": (2, "an error of the protocol the connector speaks"),
        "coordinatordefault.warned": (1, "beside the entry `with_coordinator` gave the helper"),
        "errors.PlatformError.to_json": (1, "the answer of a command that failed as a whole"),
        "hostchrome.Operation.failed": (1, "beside its own `ok: false`"),
        "hostchrome._finding": (2, "a note of the search for a browser on this computer, no answer"),
        "kas_mailbox._check": (1, "a row with the result `failed`, which ends the command as `kas_incomplete`"),
        "kas_mailbox._check_failure": (1, "a row with the result `failed`, which ends the command as `kas_incomplete`"),
        "kas_mailbox._still_candidate": (
            1,
            "a row with the result `failed`, which ends the command as `kas_incomplete`",
        ),
        "lookup.search": (2, "the error codes a search word names, from the tool's own table"),
        "orgsubs._failed_item": (1, "the body that tells the hub why an item failed; `transfer` names it (`move`)"),
        "orgsubs._unfinished": (1, "fields of the failure its caller raises"),
        "personacts._refused": (1, "why the hub offers no act: what a read shows"),
        "prwho.github_author": (5, "what a read of a pull request's author could not find out"),
        "pullstate._outside_repos": (1, "the hub's word why it could not read a repository"),
        "pullstate._repo": (1, "the hub's word why it could not read a repository"),
        "pullstate.answer": (1, "the hub's word why a pull request has no state"),
        "pullstate.ShownStates._shown": (1, "the hub's word why a pull request has no state"),
        "pullstate.ShownStates.unread": (1, "the hub's word why it could not read a repository"),
        "repos.watch_list": (1, "the hub's word why it could not read a repository"),
        "subsummary.overview": (1, "a count of the hub's summary"),
        "taskimport.report": (1, "a row of the plan; an import with such a row is refused as a whole (`rows_invalid`)"),
    },
    "own success": {
        "cli.execute": (3, "the help and the version, answered before a command runs"),
        "connector.tool_search": (1, "the search in the tool's own command list, which asks the hub nothing"),
        "hostchrome.Operation.page": (1, "the page after an action; a failed action answers its own `ok: false`"),
    },
}
"""Pattern -> `module.function` -> how often, and why it hides nothing."""

LEAVING = {"wgsettings.publish_constraints"}
"""An entry that may be without its place: the change of that function is under way beside this one."""


@dataclass
class Function:
    module: str
    name: str
    node: ast.AST
    calls: set[str] = field(default_factory=set)
    """The functions of the tool it calls, as `module.function` or `*.method` for a method of an unknown object."""
    writes: bool = False
    accounts: bool = False
    names: bool = False

    def __post_init__(self) -> None:
        self.nodes = list(own_nodes(self.node))
        self.own = {
            f"{self.key.rsplit('.', 1)[0]}.{node.func.attr}"
            for node in self.nodes
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "self"
        }
        """The methods it calls on its own object, as `module.Class.method`."""

    @property
    def key(self) -> str:
        return f"{self.module}.{self.name}"


def own_nodes(node: ast.AST) -> Iterator[ast.AST]:
    """The nodes of a function or a statement without those of a function defined in it."""
    todo = list(ast.iter_child_nodes(node))
    while todo:
        found = todo.pop()
        yield found
        if not isinstance(found, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            todo += ast.iter_child_nodes(found)


def functions(node: ast.AST, module: str, prefix: str = "") -> Iterator[Function]:
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
            yield Function(module, prefix + child.name, child)
            yield from functions(child, module, f"{prefix}{child.name}.")
        elif isinstance(child, ast.ClassDef):
            yield from functions(child, module, f"{prefix}{child.name}.")
        else:
            yield from functions(child, module, prefix)


def imported(tree: ast.Module) -> dict[str, str]:
    """The names a module knows from the tool: an alias of a module (`refusals`), or a function (`hub.segment`)."""
    found: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == TOOL:
            found |= {item.asname or item.name: item.name for item in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.module.startswith(f"{TOOL}."):
            module = node.module.removeprefix(f"{TOOL}.")
            found |= {item.asname or item.name: f"{module}.{item.name}" for item in node.names}
    return found


REQUESTS = {"call": 0, "anon_request": 1}
"""The functions that send one request to the hub, and the position of its method."""


CONTAINERS = {kind.__name__: kind for kind in (dict, list, set, frozenset, str, bytes, tuple)}
CONTAINER_METHODS = {name for kind in CONTAINERS.values() for name in dir(kind)}
"""A method with such a name may be a container's: it never accounts for a write, and of a known container it sends
nothing (`contained`)."""
COMPREHENSIONS = (ast.DictComp, ast.ListComp, ast.SetComp)
LITERALS = (ast.Dict, ast.List, ast.Set, ast.Tuple, ast.Constant, ast.JoinedStr, *COMPREHENSIONS)


def is_container(value: ast.AST | None) -> bool:
    """A literal, a call of a container's class (`dict(…)`) or an annotation that names one (`dict[str, int]`)."""
    if isinstance(value, ast.Call):
        value = value.func
    elif isinstance(value, ast.Subscript):
        value = value.value
    elif isinstance(value, LITERALS):
        return True
    return isinstance(value, ast.Name) and value.id in CONTAINERS


def contained(function: ast.AST, nodes: Iterable[ast.AST]) -> set[int]:
    """The calls (`id`) of a function whose object is a container: a literal, or a local name that is only ever one."""
    nodes = list(nodes)
    values: dict[str, list[bool]] = {}
    spec = getattr(function, "args", None)
    for item in [*spec.posonlyargs, *spec.args, *spec.kwonlyargs] if isinstance(spec, ast.arguments) else []:
        values.setdefault(item.arg, []).append(is_container(item.annotation))
    for node in nodes:
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            values.setdefault(node.target.id, []).append(is_container(node.annotation))
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            values.setdefault(node.targets[0].id, []).append(is_container(node.value))
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            values.setdefault(node.id, [])
    bound = Counter(node.id for node in nodes if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store))
    given = {item.arg for item in ast.walk(spec) if isinstance(item, ast.arg)} if spec is not None else set()
    known = {
        name for name, found in values.items() if found and all(found) and len(found) == bound[name] + (name in given)
    }
    return {
        id(node)
        for node in nodes
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and (
            isinstance(node.func.value, LITERALS)
            or (isinstance(node.func.value, ast.Name) and node.func.value.id in known)
        )
    }


def request_position(call: ast.Call) -> int | None:
    name = call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", None)
    return REQUESTS.get(str(name))


def is_write(call: ast.Call) -> bool:
    """A request to the hub with a method that is no read: `client.call(method, …)`, `anon_request(origin, method, …)`,
    or `call(account, method, …)`, a module's own function around it. A method that is no literal may be a write."""
    position = request_position(call)
    if position is None or len(call.args) <= position:
        return False
    first = call.args[position]
    own = isinstance(call.func, ast.Name) and not isinstance(first, ast.Constant) and len(call.args) > position + 1
    method = call.args[position + 1] if own else first
    return not (isinstance(method, ast.Constant) and method.value in READS)


def called(call: ast.Call, module: str, known: dict[str, str]) -> str | None:
    if request_position(call) is not None:
        return None  # judged by its method (`is_write`), not by what the request function does with others
    if isinstance(call.func, ast.Name):
        return known.get(call.func.id, f"{module}.{call.func.id}")
    if isinstance(call.func, ast.Attribute):
        if isinstance(call.func.value, ast.Name) and call.func.value.id in known:
            return f"{known[call.func.value.id]}.{call.func.attr}"
        return f"*.{call.func.attr}"
    return None


@dataclass
class Program:
    """The tool as its functions with their calls; `writes`, `accounts` and `names` hold for a function and all that
    call it."""

    trees: dict[str, ast.Module]

    def __post_init__(self) -> None:
        self.known = {module: imported(tree) for module, tree in self.trees.items()}
        self.functions = [found for module, tree in self.trees.items() for found in functions(tree, module)]
        self.contained = {call for found in self.functions for call in contained(found.node, found.nodes)}
        for found in self.functions:
            for node in found.nodes:
                if isinstance(node, ast.Call):
                    found.writes |= is_write(node)
                    target = self.target(node, found.module)
                    if target is not None:
                        found.accounts |= target in {f"{HELPER}.{name}" for name in ACCOUNTS}
                        found.names |= target in {f"{HELPER}.{name}" for name in NAMES}
                        found.calls.add(target)
        self.writing = self._reaching("writes")
        self.accounting = self._reaching("accounts") | {f"{HELPER}.{name}" for name in ACCOUNTS}
        self.naming = self._reaching("names") | {f"{HELPER}.{name}" for name in NAMES}

    def target(self, call: ast.Call, module: str) -> str | None:
        return None if id(call) in self.contained else called(call, module, self.known[module])

    def _reaching(self, what: str) -> set[str]:
        # the request functions pass on a method they were given: whoever gives it is the one that writes
        found = {
            item.key for item in self.functions if getattr(item, what) and item.name.split(".")[-1] not in REQUESTS
        }
        # `found.get(…)` is mostly a container's: it is suspected of a write when a method of that name certainly
        # writes, and never counts as naming one
        unsure = {f"*.{name}" for name in CONTAINER_METHODS}
        certain = {key for key in self._certain(found) if key.count(".") > 1} if what == "writes" else set()
        likely = {f"*.{key.rsplit('.', 1)[1]}" for key in certain}
        while True:
            methods = {f"*.{key.rsplit('.', 1)[1]}" for key in found if key.count(".") > 1} - unsure | likely
            more = {item.key for item in self.functions if item.calls & (found | methods)}
            if more <= found:
                return found | methods
            found |= more

    def _certain(self, found: set[str]) -> set[str]:
        """`found` and the functions that reach it by calls whose function is known: one of a module, or `self.name`."""
        found = set(found)
        while more := {item.key for item in self.functions if (item.calls | item.own) & found} - found:
            found |= more
        return found

    def calls_one_of(self, node: ast.AST, module: str, wanted: set[str]) -> bool:
        nodes = [node, *own_nodes(node)]
        return any(isinstance(item, ast.Call) and self.target(item, module) in wanted for item in nodes)

    def writes_in(self, body: list[ast.stmt], module: str) -> bool:
        return any(
            self.calls_one_of(item, module, self.writing)
            or any(isinstance(node, ast.Call) and is_write(node) for node in [item, *own_nodes(item)])
            for item in body
        )

    def accounts(self, body: list[ast.stmt], module: str) -> bool:
        """Every path through `body` raises or accounts for the refused write."""
        for item in body:
            if self.accounted(item, module):
                return True
            if isinstance(item, ast.Return | ast.Continue | ast.Break):
                return False
        return False

    def accounted(self, item: ast.stmt, module: str) -> bool:
        """Every path through the statement `item` raises or accounts for the refused write."""
        if isinstance(item, ast.If):
            both = self.accounts(item.body, module) and self.accounts(item.orelse, module)
            return both or self.calls_one_of(item.test, module, self.accounting)
        if isinstance(item, ast.With):
            return self.accounts(item.body, module)
        if isinstance(item, ast.Try):
            return self.accounts(item.body, module) and all(self.accounts(h.body, module) for h in item.handlers)
        if isinstance(item, ast.For | ast.While):
            return False  # it may run not once
        return isinstance(item, ast.Raise) or self.calls_one_of(item, module, self.accounting | {AGAIN})

    # --- the patterns ---

    def swallowed(self) -> Counter[str]:
        found: Counter[str] = Counter()
        for function in self.functions:
            for node in function.nodes:
                if isinstance(node, ast.With) and self.writes_in(node.body, function.module):
                    managers = [item.context_expr for item in node.items]
                    found[function.key] += sum(self.suppresses(manager, function.module) for manager in managers)
                if not isinstance(node, ast.Try) or not self.writes_in(node.body, function.module):
                    continue
                for handler in node.handlers:
                    caught = handler.type is None or self.catches(handler.type, function.module)
                    if caught and not self.accounts(handler.body, function.module):
                        found[function.key] += 1
        return +found

    def catches(self, kind: ast.expr, module: str) -> bool:
        """Whether the class or tuple of classes includes the tool's failure, also through a constant of the module."""
        names = {item.attr if isinstance(item, ast.Attribute) else getattr(item, "id", None) for item in ast.walk(kind)}
        if names & CAUGHT:
            return True
        return any(
            isinstance(item, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id in names for target in item.targets)
            and isinstance(item.value, ast.Tuple)
            and self.catches(item.value, module)
            for item in self.trees[module].body
        )

    def suppresses(self, manager: ast.expr, module: str) -> bool:
        """`contextlib.suppress(PlatformError)`: an `except` that says nothing."""
        if not isinstance(manager, ast.Call):
            return False
        name = manager.func.attr if isinstance(manager.func, ast.Attribute) else getattr(manager.func, "id", None)
        return name == "suppress" and any(self.catches(item, module) for item in manager.args)

    def own_fields(self) -> Counter[str]:
        found: Counter[str] = Counter()
        for function in self.functions:
            if function.module == HELPER or function.key in self.naming:
                continue
            count = sum(1 for key in keys_set(function.nodes) if FIELD.fullmatch(key))
            if count:
                found[function.key] = count
        return found

    def own_successes(self) -> Counter[str]:
        found: Counter[str] = Counter()
        for function in self.functions:
            if function.module != HELPER:
                count = sum(1 for node in function.nodes if isinstance(node, ast.Dict) and says_ok(node))
                if count:
                    found[function.key] = count
        return found


def text_keys(node: ast.Dict) -> set[str]:
    return {key.value for key in node.keys if isinstance(key, ast.Constant) and isinstance(key.value, str)}


def says_ok(node: ast.Dict) -> bool:
    return any(
        isinstance(key, ast.Constant) and key.value == "ok" and isinstance(value, ast.Constant) and value.value is True
        for key, value in zip(node.keys, node.values, strict=True)
    )


def keys_set(nodes: Iterable[ast.AST]) -> Iterator[str]:
    """The keys a function writes: of a dict it builds, and `result["key"] = …`."""
    for node in nodes:
        if isinstance(node, ast.Dict):
            yield from text_keys(node)
        elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store):
            key = node.slice.value if isinstance(node.slice, ast.Constant) else None
            if isinstance(key, str):
                yield key


def read(package: str, wanted: str = "") -> dict[str, ast.Module]:
    """The modules of a package whose text has a match of the expression `wanted`."""
    root = SOURCES / package
    texts = {path: path.read_text(encoding="utf-8") for path in sorted(root.rglob("*.py"))}
    return {
        ".".join(path.relative_to(root).with_suffix("").parts): ast.parse(text)
        for path, text in texts.items()
        if re.search(wanted, text)
    }


@cache
def tool() -> Program:
    return Program(read(TOOL))


@pytest.mark.parametrize("pattern", list(ALLOWED))
def test_no_code_path_of_the_tool_hides_a_refusal(pattern: str) -> None:
    found = {"swallowed": tool().swallowed, "own field": tool().own_fields, "own success": tool().own_successes}
    allowed = {key: count for key, (count, _reason) in ALLOWED[pattern].items()}
    places = dict(found[pattern]())
    more = {key: count for key, count in places.items() if count > allowed.get(key, 0)}
    assert more == {}, "name it with agent_platform.refusals: a write by refuse, not_done, settled; a read by not_read"
    unused = {key: count for key, count in allowed.items() if places.get(key, 0) < count and key not in LEAVING}
    assert unused == {}, "remove it from ALLOWED"
    assert all(len(reason) > 20 for _count, reason in ALLOWED[pattern].values())


def test_the_local_tool_says_no_success_beside_a_refusal() -> None:
    found = [
        f"{module}:{node.lineno}"
        for module, tree in read(LOCAL, r"ok.\s*:\s*True").items()
        for node in ast.walk(tree)
        if isinstance(node, ast.Dict) and says_ok(node) and any(FIELD.fullmatch(key) for key in text_keys(node))
    ]
    assert found == []


def test_the_local_tool_sends_the_hub_no_request() -> None:
    """Else its failures need the rules of `swallowed` as well. `displays` only reads, and its caller treats what it
    could not read as not known (`git_act.known_displays`)."""
    imports = {
        name
        for tree in read(LOCAL, f"{TOOL}|agent_runner").values()
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        for name in ([node.module or ""] if isinstance(node, ast.ImportFrom) else [item.name for item in node.names])
    }
    assert {name for name in imports if name == TOOL or name.startswith((f"{TOOL}.", "agent_runner.sync"))} == {
        f"{TOOL}.displays"
    }


def test_every_command_of_the_tool_is_in_one_of_the_tables() -> None:
    """The tables of `test_refusal_guard.py`, which runs the commands outside of the light checks."""
    commands = {entry.command for entry in lookup.entries(cli.build_parser())}
    tables = [set(cases.WRITES), set(cases.READS), set(cases.ELSEWHERE)]
    known = set().union(*tables)
    assert commands - known == set(), "a new command: add it to WRITES, READS or ELSEWHERE of refusal_cases.py"
    assert known - commands == set(), "no command of the tool any more"
    assert sum(map(len, tables)) == len(known), "a command in two tables"
    assert all(len(reason) > 20 for reason in cases.ELSEWHERE.values())


def test_a_command_the_guard_does_not_run_names_the_suites_that_do() -> None:
    """A suite counts when it is one of the tool's and writes every word of the command as one of its own texts."""
    suites = {path.stem: path for path in Path(__file__).parent.rglob("test_*.py")}
    wrong = []
    for command, reason in cases.ELSEWHERE.items():
        named = re.findall(r"\btest_\w+", reason)
        missing = [name for name in named if name not in suites]
        texts = [suites[name].read_text(encoding="utf-8") for name in named if name in suites]
        words = [re.compile(rf"[\"' ]{re.escape(word)}[\"' ]") for word in command.split()]
        if missing or not any(all(word.search(text) for word in words) for text in texts):
            wrong.append((command, named, missing))
    assert wrong == []


def test_a_command_that_sends_several_writes_is_run_by_the_guard() -> None:
    assert set(cases.SEVERAL) - set(cases.WRITES) == set()
    assert min(cases.SEVERAL.values()) > 1


# --- the patterns are found ---


def program(**modules: str) -> Program:
    return Program({name: ast.parse(text) for name, text in modules.items()})


SWALLOWED = """
from agent_platform import refusals
from agent_platform.store import save
def outer(account):
    try:
        {write}
    except {caught}:
        {then}
"""
STORE = """
def save(account):
    account.call('PUT', '/v1/x', {})
def load(account):
    account.call('GET', '/v1/x')
"""


@pytest.mark.parametrize(
    ("write", "caught", "then", "hidden"),
    [
        ("account.call('PUT', '/v1/x', {})", "PlatformError", "pass", True),
        ("account.call(method, '/v1/x', {})", "PlatformError", "return None", True),
        ("save(account)", "PlatformError as error", "return {'reason': error.code}", True),
        ("save(account)", "(KeyError, PlatformError)", "pass", True),
        ("save(account)", "Exception", "pass", True),
        ("save(account)", "PlatformError as error", "if error.code == 'x':\n            raise", True),
        ("save(account)", "PlatformError as error", "refusals.refuse('x', error)", False),
        ("save(account)", "PlatformError as error", "refusals.settled(error)  # the same effect", False),
        ("save(account)", "PlatformError as error", "refusals.again(error)", False),
        ("save(account)", "PlatformError as error", "refusals.not_read('x', error)", True),
        ("save(account)", "PlatformError", "raise", False),
        ("save(account)", "KeyError", "pass", False),
        ("account.call('GET', '/v1/x')", "PlatformError", "pass", False),
        ("call(account, 'GET', '/v1/x')", "PlatformError", "pass", False),
        ("call(account, 'POST', '/v1/x', {})", "PlatformError", "pass", True),
        ("call(method, '/v1/x')", "PlatformError", "pass", True),
        ("anon_request(origin, 'GET', '/v1/x')", "PlatformError", "pass", False),
        ("anon_request(origin, method, '/v1/x')", "PlatformError", "pass", True),
    ],
)
def test_a_swallowed_write_is_found(write: str, caught: str, then: str, hidden: bool) -> None:
    made = program(a=SWALLOWED.format(write=write, caught=caught, then=then), store=STORE, refusals="")
    assert dict(made.swallowed()) == ({"a.outer": 1} if hidden else {})


@pytest.mark.parametrize(("caught", "hidden"), [("PlatformError", True), ("Exception", True), ("KeyError", False)])
def test_a_suppressed_write_is_found(caught: str, hidden: bool) -> None:
    text = f"def outer(account):\n    with contextlib.suppress({caught}):\n        account.call('PUT', '/v1/x', {{}})\n"
    assert dict(program(a=text, refusals="").swallowed()) == ({"a.outer": 1} if hidden else {})


def test_a_constant_of_the_module_hides_no_caught_failure() -> None:
    text = (
        "CAUGHT = (KeyError, PlatformError)\n"
        "def outer(account):\n    try:\n        account.call('PUT', '/v1/x', {})\n    except CAUGHT:\n        pass\n"
    )
    assert dict(program(a=text, refusals="").swallowed()) == {"a.outer": 1}


@pytest.mark.parametrize(
    ("name", "hidden"), [("refuse('x', error)", False), ("not_read('x', error)", True), ("again(error)", True)]
)
def test_a_handler_may_name_the_failure_through_a_function_that_accounts_for_it(name: str, hidden: bool) -> None:
    """`again` counts only in the handler itself: a function that sends its own writes again accounts for no other."""
    note = f"from agent_platform import refusals\ndef note(error):\n    refusals.{name}\n"
    text = (
        "from agent_platform.notes import note\ndef outer(account):\n    try:\n        account.call('PUT', '/v1/x')\n"
        "    except PlatformError as error:\n        note(error)\n"
    )
    made = program(a=text, notes=note, refusals="")
    assert dict(made.swallowed()) == ({"a.outer": 1} if hidden else {})


CLASS = """
class Watches:
    def add(self, repo):
        self.account.call('POST', '/v1/watches', {{'repo': repo}})
    def find(self, repo):
        self.account.call('GET', '/v1/watches')
def outer({given}):
    {made}
    try:
        {call}
    except PlatformError:
        pass
"""


@pytest.mark.parametrize(
    ("given", "made", "call", "hidden"),
    [
        ("watches", "pass", "watches.add('x')", True),
        ("self", "pass", "self.watches.add('x')", True),
        ("watches: set[str]", "pass", "watches.add('x')", False),
        ("watches: Watches", "pass", "watches.add('x')", True),
        ("rows", "watches = set()", "watches.add('x')", False),
        ("rows", "watches = {'x'}", "watches.add('x')", False),
        ("rows", "watches: set[str] = made(rows)", "watches.add('x')", False),
        ("rows", "watches = made(rows)", "watches.add('x')", True),
        ("watches", "watches = watches or set()", "watches.add('x')", True),
        ("rows", "watches = set()\n    for watches in rows: pass", "watches.add('x')", True),
        ("rows", "pass", "{'x'}.add('x')", False),
        ("watches", "pass", "watches.update('x')", False),  # no class of the tool has a writing `update`
        ("watches", "pass", "watches.find('x')", False),
    ],
)
def test_a_writing_method_with_the_name_of_a_containers_is_found(
    given: str, made: str, call: str, hidden: bool
) -> None:
    found = program(a=CLASS.format(given=given, made=made, call=call), refusals="")
    assert dict(found.swallowed()) == ({"a.outer": 1} if hidden else {})


@pytest.mark.parametrize(
    ("body", "hidden"),
    [
        ("return self._send(key)", True),
        ("return save(self.account)", True),
        ("return self.found.send(key)", False),
        ("return self.found[key]", False),
    ],
)
def test_a_containers_name_is_a_write_only_where_a_method_of_it_certainly_writes(body: str, hidden: bool) -> None:
    """Else `found.get(…)` of a plain dict would reach a write over a chain of equal names of other classes."""
    text = (
        "from agent_platform.store import save\n"
        f"class Names:\n    def get(self, key):\n        {body}\n"
        "    def _send(self, key):\n        self.account.call('PUT', '/v1/x')\n"
        "class Other:\n    def send(self, key):\n        self.account.call('PUT', '/v1/x')\n"
        "def outer(found):\n    try:\n        found.get('x')\n    except PlatformError:\n        pass\n"
    )
    assert dict(program(a=text, store=STORE, refusals="").swallowed()) == ({"a.outer": 1} if hidden else {})


def test_a_method_with_the_name_of_a_containers_accounts_for_nothing() -> None:
    text = (
        "from agent_platform import refusals\n"
        "class Notes:\n    def add(self, error):\n        refusals.refuse('x', error)\n"
        "def outer(account, notes):\n    try:\n        account.call('PUT', '/v1/x')\n"
        "    except PlatformError as error:\n        notes.add(error)\n"
    )
    assert dict(program(a=text, refusals="").swallowed()) == {"a.outer": 1}


def test_an_own_field_and_an_own_success_are_found() -> None:
    text = (
        "def one():\n    return {'saved': True, 'name_error': 'x'}\n"
        "def two(result):\n    result['skipped'] = 1\n    return result\n"
        "def three():\n    return {'ok': True, 'saved': True}\n"
    )
    made = program(a=text, refusals="")
    assert dict(made.own_fields()) == {"a.one": 1, "a.two": 1}
    assert dict(made.own_successes()) == {"a.three": 1}
