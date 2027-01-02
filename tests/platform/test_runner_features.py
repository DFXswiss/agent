"""E-78: every runner device announces the same features (KONZEPT E-78, "no device has a role, task or right another
one does not have").

A runner announces what it can do in the header `Agent-Features` (`agent_runner.sync.ws`), and the hub gives work by it.
A feature that depends on what lies on the device - its configuration, a program, a secret, a file - makes one device
different from another and binds work to it. This suite reads the code that builds the announcement and keeps
`runner_features/device_local.json` equal to it:

- a feature the code announces only under a condition is device-local and must be listed; an unlisted one fails;
- a listed feature that is no longer device-local fails as well, so the list shrinks with every work package;
- `runner_device` holds the open deviations of the runner devices: what each reads on the device, where it goes and the
  work package that moves it. Its `ceiling` equals its entries, and it only shrinks against `origin/develop`
  (`test_runner_features_ceiling.py`). It is empty when no runner device can differ from another by its installation;
- `central_executor` holds what the central executor's installation decides (ADR-538): it is no runner device.

The scan fails closed: a shape of the announcing code it does not know fails instead of passing unread. What the
devices of a running platform announce is compared by the hub (`agent_hub.device.parity`, `feature_difference` of
`GET /v1/platform/fleet`).
"""

from __future__ import annotations

import ast
import importlib
import json
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.device import features, parity
from agent_runner.sync import ws

ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / "src" / "agent_runner"
ANNOUNCER = RUNNER / "sync" / "ws.py"
ALLOW_LIST = Path(__file__).with_name("runner_features") / "device_local.json"
RELEASE_LISTS = ("FEATURES", "CENTRAL_FEATURES")
"""The two lists of the code itself: announced without a condition, the same on every device of a release."""
ANNOUNCERS = ("features", "attested_runtimes", "connection_features")
"""The functions that build the announcement: `features` begins with `RELEASE_LISTS`; what the other two add comes from
the golden image's receipt on the device and is device-local as a whole."""
RESULT = "found"
"""The name under which each announcer collects its features."""
CENTRAL_PREFIX = "central."
CENTRAL_HOST = "host.central_executor"
KEYS = {"reads", "goes_to", "package"}


class UnknownShape(AssertionError):
    """The announcing code has a shape this scan does not read."""


Resolve = Callable[[ast.expr], object]


def _tokens(value: object, node: ast.AST) -> set[str]:
    """The features a resolved name stands for: a token, a list of tokens or a table whose values are tokens."""
    items = [value] if isinstance(value, str) else list(value.values()) if isinstance(value, dict) else value
    if not isinstance(items, list | tuple) or not all(isinstance(item, str) for item in items):
        raise UnknownShape(f"line {getattr(node, 'lineno', 0)}: {ast.unparse(node)} names no features")
    return set(items)


def _parts(node: ast.expr) -> list[ast.expr]:
    """The parts of a composed expression that can name features; a shape not listed here fails."""
    match node:
        case ast.Subscript(value=inner) | ast.Starred(value=inner):
            parts = [inner]
        case ast.List(elts=items) | ast.Tuple(elts=items):
            parts = items
        case ast.BinOp(left=left, op=ast.Add(), right=right):
            parts = [left, right]
        case ast.Compare(left=left, comparators=others):
            parts = [left, *others]
        case ast.Call(func=ast.Name(id="list" | "tuple"), args=[argument], keywords=[]):
            parts = [argument]
        case ast.Call(func=ast.Name(id=name)) if name in ANNOUNCERS:
            parts = []  # read as an announcer of its own
        case ast.Await(value=ast.Call(func=func, args=[ast.Name(id=name), *_])) if (
            ast.unparse(func) == "asyncio.to_thread" and name in ANNOUNCERS
        ):
            parts = []
        case _:
            raise UnknownShape(f"line {node.lineno}: {ast.unparse(node)}")
    return parts


def _named(node: ast.expr, resolve: Resolve, bound: frozenset[str] = frozenset({RESULT})) -> set[str]:
    """Every feature an expression names, whatever it does with it."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {node.value}
    if isinstance(node, ast.Name | ast.Attribute):
        return set() if isinstance(node, ast.Name) and node.id in bound else _tokens(resolve(node), node)
    match node:
        case ast.ListComp(elt=element, generators=[ast.comprehension(target=ast.Name(id=name)) as loop]):
            parts, bound = [element, loop.iter, *loop.ifs], bound | {name}
        case _:
            parts = _parts(node)
    return {token for part in parts for token in _named(part, resolve, bound)}


def _written(statement: ast.stmt) -> ast.expr | None:
    """The expression a statement adds to the announcement, or None for a statement that does not touch it."""
    match statement:
        case (
            ast.Assign(targets=[ast.Name(id=name)], value=value)
            | ast.AnnAssign(target=ast.Name(id=name), value=ast.expr() as value)
        ) if name == RESULT:
            return value
        case ast.Expr(
            value=ast.Call(
                func=ast.Attribute(value=ast.Name(id=name), attr="append" | "extend"), args=[value], keywords=[]
            )
        ) if name == RESULT:
            return value
        case ast.Return(value=ast.expr() as value):
            return value
        case _:
            return None


def _blocks(statement: ast.stmt) -> Iterator[list[ast.stmt]]:
    for field in ("body", "orelse", "finalbody"):
        yield getattr(statement, field, [])
    for handler in getattr(statement, "handlers", []):
        yield handler.body


def announced(function: ast.FunctionDef | ast.AsyncFunctionDef, resolve: Resolve) -> tuple[set[str], set[str]]:
    """The features the function adds on every device, and those it names under a condition."""
    always: set[str] = set()
    local: set[str] = set()
    read: set[int] = set()

    def walk(body: list[ast.stmt], conditional: bool) -> None:
        for statement in body:
            value = _written(statement)
            if value is not None:
                (local if conditional else always).update(_named(value, resolve))
                read.update(id(node) for node in ast.walk(statement))
                if isinstance(statement, ast.Return) and conditional and function.name == ANNOUNCERS[0]:
                    raise UnknownShape(f"line {statement.lineno}: an early return leaves out what follows it")
            elif isinstance(statement, ast.If | ast.For | ast.Try):
                for block in _blocks(statement):
                    walk(block, True)
            elif not isinstance(statement, ast.Assign | ast.AnnAssign | ast.Expr | ast.ImportFrom | ast.Pass):
                raise UnknownShape(f"line {statement.lineno}: {type(statement).__name__}")

    walk(function.body, function.name != ANNOUNCERS[0])
    for node in ast.walk(function):
        if isinstance(node, ast.Name) and node.id == RESULT and id(node) not in read:
            raise UnknownShape(f"line {node.lineno}: `{RESULT}` is used outside an addition")
    return always - local, local


def scan(source: str, resolver: Callable[[ast.AST], Resolve]) -> tuple[set[str], set[str]]:
    """The features the source announces on every device, and the device-local ones."""
    tree = ast.parse(source)
    functions = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)]
    always: set[str] = set()
    local: set[str] = set()
    for name in ANNOUNCERS:
        found = [node for node in functions if node.name == name]
        if len(found) != 1:
            raise UnknownShape(f"{len(found)} functions `{name}`")
        common, own = announced(found[0], resolver(found[0]))
        always |= common
        local |= own
    return always - local, local


def runner_names(function: ast.AST) -> Resolve:
    """What a name of the announcing code stands for: a name of the module, or one the function itself imports."""
    imported: dict[str, object] = {}
    for node in ast.walk(function):
        if isinstance(node, ast.ImportFrom):
            module = importlib.import_module(str(node.module))
            for alias in node.names:
                found = getattr(module, alias.name, None)
                imported[alias.asname or alias.name] = (
                    importlib.import_module(f"{node.module}.{alias.name}") if found is None else found
                )

    def resolve(node: ast.expr) -> object:
        if isinstance(node, ast.Attribute):
            return getattr(resolve(node.value), node.attr, None)
        assert isinstance(node, ast.Name)
        return imported.get(node.id, getattr(ws, node.id, None))

    return resolve


def differences(local: set[str], document: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    """The device-local features without an entry, and the entries of features that are not device-local."""
    listed = {*document["runner_device"], *document["central_executor"]}
    return sorted(local - listed), sorted(listed - local)


def load() -> dict[str, Any]:
    document: dict[str, Any] = json.loads(ALLOW_LIST.read_text(encoding="utf-8"))
    return document


def test_no_unlisted_feature_depends_on_the_device() -> None:
    _, local = scan(ANNOUNCER.read_text(encoding="utf-8"), runner_names)
    unlisted, stale = differences(local, load())
    assert unlisted == [], (
        "a runner announces these features only on some devices (KONZEPT E-78): announce them on every device and let "
        "the hub decide, or give the work to the hub or the central executor"
    )
    assert stale == [], f"no longer device-local: take them out of {ALLOW_LIST.name} and lower its ceiling"


def test_every_other_feature_is_a_literal_of_the_release() -> None:
    """The unconditional lists hold written tokens only: no expression in them can read the device."""
    source = ANNOUNCER.read_text(encoding="utf-8")
    always, local = scan(source, runner_names)
    written: list[str] = []
    for name in RELEASE_LISTS:
        values = [
            node.value
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Assign) and name in {ast.unparse(target) for target in node.targets}
        ]
        assert len(values) == 1, name
        written += ast.literal_eval(values[0])
    assert always == set(written) - local
    assert len(written) == len(set(written))


def test_only_one_place_announces_features() -> None:
    users = {
        path.relative_to(RUNNER).as_posix(): text.count("FEATURES_HEADER")
        for path in RUNNER.rglob("*.py")
        if "FEATURES_HEADER" in (text := path.read_text(encoding="utf-8"))
    }
    assert users == {"sync/ws.py": 2}  # the constant and the one upgrade request


def test_the_allow_list_keeps_its_rules() -> None:
    document = load()
    pool, central = document["runner_device"], document["central_executor"]
    assert set(document) == {"ceiling", "runner_device", "central_executor"}
    assert document["ceiling"] == len(pool)
    assert list(pool) == sorted(pool)
    assert list(central) == sorted(central)
    assert not set(pool) & set(central)
    for feature, entry in pool.items():
        assert set(entry) == KEYS, feature
        assert all(isinstance(text, str) and text.strip() for text in entry.values()), feature
        assert not feature.startswith(CENTRAL_PREFIX), feature
    for feature, reads in central.items():
        assert feature.startswith(CENTRAL_PREFIX) or feature in {CENTRAL_HOST, *ws.DEVICE_WORK}, feature
        assert isinstance(reads, str), feature
        assert reads.strip(), feature


def test_runner_devices_announce_one_list_whatever_their_home_holds(tmp_path: Path) -> None:
    """Two runner devices, one with the CI area of the device that carries the CI controller: the hub finds no
    difference between their real announcements, and both take the CI VMs the hub places."""
    plain, controller = tmp_path / "plain", tmp_path / "controller"
    plain.mkdir()
    (controller / "ci").mkdir(parents=True)
    area = {"socket": str(controller / "ci.sock"), "gid": 601, "spool": str(controller / "spool")}
    (controller / "ci" / "area.json").write_text(json.dumps(area), encoding="utf-8")
    found = {
        home.name: ws.features(SimpleNamespace(config=SimpleNamespace(home=home, login_argv=None)))
        for home in (plain, controller)
    }
    assert parity.differences(found) == {}
    assert set(ws.DEVICE_WORK) <= set(found["plain"])


def test_only_the_central_executor_leaves_out_the_work_of_a_device() -> None:
    central = SimpleNamespace(config=SimpleNamespace(login_argv=None, container_host=True))
    runner = SimpleNamespace(config=SimpleNamespace(login_argv=None))
    assert set(ws.features(runner)) - set(ws.features(central)) == set(ws.DEVICE_WORK)


def test_every_listed_feature_makes_a_device_differ_at_the_hub() -> None:
    """The two halves of the check meet: the hub names a device for each feature the list still allows."""
    always, _ = scan(ANNOUNCER.read_text(encoding="utf-8"), runner_names)
    for feature in load()["runner_device"]:
        found = parity.differences({"a": always, "b": always, "c": {*always, feature}})
        assert found == {"c": {"extra": [feature], "missing": []}}


SAMPLE = """
def features(context):
    config = context.config
    found = list(FEATURES)
    if not ready(context):
        found = [name for name in found if name not in LOGIN] + [MISSING]
    if config.token:
        found.append(TOKEN)
    found.extend(CENTRAL)
    return tuple(found)

def attested_runtimes(document):
    found: list[str] = []
    for runtime in RUNTIMES:
        found.append(TABLE[runtime])
    return tuple(found)

async def connection_features(context):
    found = await asyncio.to_thread(features, context)
    try:
        return (*found, *attested_runtimes(context))
    except Exception:
        return found
"""
NAMES = {
    "FEATURES": ("a", "login"),
    "LOGIN": ("login",),
    "MISSING": "login.missing",
    "TOKEN": "token",
    "CENTRAL": ("c",),
    "TABLE": {"k": "runtime"},
    "module": SimpleNamespace(FEATURE="module.feature"),
}


def _sample(_function: ast.AST) -> Resolve:
    def resolve(node: ast.expr) -> object:
        if isinstance(node, ast.Attribute):
            return getattr(resolve(node.value), node.attr, None)
        assert isinstance(node, ast.Name)
        return NAMES.get(node.id)

    return resolve


def test_the_scan_tells_common_and_device_local_features_apart() -> None:
    assert scan(SAMPLE, _sample) == ({"a", "c"}, {"login", "login.missing", "token", "runtime"})


@pytest.mark.parametrize(
    ("addition", "feature"),
    [
        ('    if config.path:\n        found.append("seeded")\n', "seeded"),
        ("    if config.path:\n        found.append(module.FEATURE)\n", "module.feature"),
        ('    if config.a:\n        if config.b:\n            found.extend(("seeded",))\n', "seeded"),
        ('    if config.a:\n        pass\n    else:\n        found.append("seeded")\n', "seeded"),
        ('    try:\n        check()\n    except OSError:\n        found.append("seeded")\n', "seeded"),
        ('    for item in config.items:\n        found.append("seeded")\n', "seeded"),
    ],
)
def test_the_scan_finds_a_seeded_difference(addition: str, feature: str) -> None:
    seeded = SAMPLE.replace("    found.extend(CENTRAL)\n", addition + "    found.extend(CENTRAL)\n")
    _, local = scan(seeded, _sample)
    assert differences(local, {"runner_device": {}, "central_executor": {}})[0] == sorted(
        {"login", "login.missing", "token", "runtime", feature}
    )


@pytest.mark.parametrize(
    "addition",
    [
        "    found.extend(read(config))\n",  # a list from elsewhere
        "    found += [TOKEN]\n",
        "    found.insert(0, TOKEN)\n",
        "    other = found\n",
        "    found.append(UNKNOWN)\n",
        '    found.append("a" if config.x else "b")\n',
        "    if config.x:\n        return tuple(found)\n",
        "    with config.x:\n        found.append(TOKEN)\n",
        "    while config.x:\n        found.append(TOKEN)\n",
        "    def inner():\n        found.append(TOKEN)\n",
        "    [found.append(name) for name in config.x]\n",
        "    add(found)\n",
    ],
)
def test_the_scan_fails_closed_on_a_shape_it_does_not_read(addition: str) -> None:
    with pytest.raises(UnknownShape):
        scan(SAMPLE.replace("    found.extend(CENTRAL)\n", addition + "    found.extend(CENTRAL)\n"), _sample)


def test_the_scan_needs_every_announcer_once() -> None:
    with pytest.raises(UnknownShape):
        scan(SAMPLE.replace("def attested_runtimes", "def renamed"), _sample)
    with pytest.raises(UnknownShape):
        scan(SAMPLE + "\ndef features(context):\n    return ()\n", _sample)


def test_the_contract_takes_every_difference_of_two_full_announcements() -> None:
    """A device announces at most `features.MAX_FEATURES` tokens, so `extra` holds at most as many. A common feature is
    announced by more than half of the devices, so there are fewer than twice as many: the bound of `missing`."""
    contracts = ROOT / "contracts"
    bounds = json.loads((contracts / "common.json").read_text())["$defs"]["device_feature_difference"]["properties"]
    most = features.MAX_FEATURES
    assert (bounds["extra"]["maxItems"], bounds["missing"]["maxItems"]) == (most, 2 * most)
    listed = json.loads((contracts / "api" / "me-devices.response.json").read_text())
    device = listed["properties"]["devices"]["items"]["properties"]
    assert device["features"]["maxItems"] == most
    full = {name: [f"{name}{index:02d}" for index in range(most)] for name in ("a", "b")}
    found = parity.differences(full)
    assert max(len(item["extra"]) for item in found.values()) == most


def test_the_hub_keeps_every_token_the_runner_can_announce() -> None:
    """The hub cuts an announcement after `features.MAX_FEATURES` sorted tokens without a notice
    (`features.parse_features`), and a cut token reads as a missing feature. So every token the announcing code of
    `agent_runner.sync.ws` names, on every device or under a condition, counted from that code itself, stays below the
    bound: the next feature token fails here instead of being cut. The count holds the tokens that stand for one
    another as well (`login.cli_missing`, `host.central_executor`), so no announcement is larger than it."""
    always, local = scan(ANNOUNCER.read_text(encoding="utf-8"), runner_names)
    named = always | local
    assert {*ws.FEATURES, *ws.CENTRAL_FEATURES, *ws.RELAY_FEATURES, *ws.RUNTIME_FEATURES.values()} <= named
    assert len(named) < features.MAX_FEATURES, (
        f"the runner can announce {len(named)} feature tokens and the hub keeps {features.MAX_FEATURES}: raise "
        "MAX_FEATURES with its contracts (contracts/changes/AGENT-FEATURES-BOUND.md) before the hub cuts a token"
    )
    assert features.parse_features(",".join(sorted(named))) == tuple(sorted(named))


def test_a_stale_entry_is_named() -> None:
    document = {"runner_device": {"token": {}, "gone": {}}, "central_executor": {"central.gone": ""}}
    assert differences({"token"}, document) == ([], ["central.gone", "gone"])
