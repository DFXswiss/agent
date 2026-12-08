"""E-68: a runner device decides nothing the hub can decide (KONZEPT E-68, ADR-820).

The inventory `docs/platform/runner-logic-inventory.md` lists every place where the code that runs on a device decides
something instead of carrying out an instruction of the hub, with a verdict (stays, moves, removed). This suite keeps
that picture true for every later pull request:

- every module of the device packages (`PACKAGES`) has a line in the inventory's module table;
- a scan of the source finds the shapes a decision takes (a function named after a choice, a ranking, an estimate, a
  fallback, a retry, an admission, a schedule, an election or a policy; a numeric module or class constant named after
  a timeout, an interval, a retry, a hold, a window, a share or another threshold; a `min`/`max` with `key=`; a call of
  `random`) and every name it finds must be listed in `runner_decisions.json` - either with the inventory item that
  judges it or with the reason why it decides nothing;
- every listed name must still be found (a stale entry fails, so the list shrinks when a decision moves to the hub);
- every runner setting (`agent_runner.config.NAMES`) is listed as well;
- the number of listed names whose item has the verdict "moves" or "removed" never grows (`OPEN_DECISIONS_CEILING`).

A new decision on the device therefore fails here until it is either built in the hub instead or recorded as an item
with the verdict "stays" and the physical necessity that keeps it on the device - which the review checks
(`REVIEW.md`, "A runner device decides nothing").
"""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from agent_runner import config as runner_config

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
INVENTORY = ROOT / "docs" / "platform" / "runner-logic-inventory.md"
ALLOW_LIST = Path(__file__).with_name("runner_decisions.json")
PACKAGES = ("agent_runner", "agent_guest")
"""The code that runs on a device: the runner on its host and the guest agent in each of its VMs."""

NOT_A_DECISION = {
    "transport": "a mechanic of reaching the hub, a VM or a process (request timeout, reconnect, poll of an I/O)",
    "bound": "a bound that only protects memory, disk or a buffer of the device itself",
    "physics": "a property of the hardware, the hypervisor or an external program the device drives",
    "format": "a name of a protocol, a format or a parser that decides nothing",
    "crypto": "a step of a cryptographic construction (key schedule, verification that protects the device)",
    "test": "a test vector or a test double that never runs in production",
}
"""Reasons why a name the scan flags decides nothing. Every other value of the allow-list is an inventory item."""

OPEN_DECISIONS_CEILING = 332
"""The number of listed names whose item has the verdict "moves" or "removed" at the inventory (filled with the
allow-list). It may only go down: a pull request that moves a decision to the hub lowers it in the same change. Only a
decision that exists on the base branch already and that the inventory missed may raise it (ADR-820 section 6)."""

FUNCTION_WORDS = re.compile(
    r"(^|_)(choose|chooses|choice|pick|picks|select|selects|selection|rank|ranks|ranking|score|scores|prefer|preferred|"
    r"best|elect|elected|election|estimate|estimates|predict|fallback|retry|retries|backoff|admit|admits|admission|"
    r"schedule|scheduled|priority|throttle|evict|eligible|candidate|candidates|budget|quota|policy|decide|decides|"
    r"decision)($|_)"
)
"""A function or method whose name says that it decides."""

CONSTANT_WORDS = re.compile(
    r"(^|_)(TIMEOUT|INTERVAL|PERIOD|THRESHOLD|RETRY|RETRIES|ATTEMPTS|BACKOFF|DELAY|TTL|BUDGET|WINDOW|RATIO|SHARE|"
    r"PERCENT|FACTOR|MARGIN|HEADROOM|GRACE|STALE|QUOTA|PRIORITY|WEIGHT|SCORE|RESERVE|KEEP|HOLD|POLL|TICK|EVERY|LEEWAY|"
    r"SLACK|S|MS|SECONDS|MINUTES|HOURS|DAYS)($|_)"
)
"""A numeric constant whose name says that it is a time, a count of tries or a threshold."""

SIZE_WORDS = re.compile(r"(^|_)(BYTES|CHARS|LEN|LENGTH|SIZE|KIB|MIB|GIB|LINES|ITEMS|DEPTH)($|_)")
"""A constant named after a size: a memory or buffer bound, not a decision (it is not flagged)."""

ITEM_ID = re.compile(r"^[A-Z]{2}-\d{2,3}$")
SUMMARY_ROW = re.compile(r"^\| ([A-Z]{2}-\d{2,3}) \| (high|medium|low) \| (stays|moves|removed) \|")
MODULE_ROW = re.compile(r"^\| `(src/[^`]+\.py)` \| (.+) \|$")


@dataclass(frozen=True)
class Hit:
    module: str
    name: str
    shape: str


def _numeric(node: ast.expr) -> bool:
    if isinstance(node, ast.Constant):
        return isinstance(node.value, int | float) and not isinstance(node.value, bool)
    if isinstance(node, ast.BinOp):
        return _numeric(node.left) and _numeric(node.right)
    if isinstance(node, ast.UnaryOp):
        return _numeric(node.operand)
    if isinstance(node, ast.Call):
        callee = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
        return callee in {"timedelta", "float", "int"} and all(
            _numeric(arg) for arg in [*node.args, *(keyword.value for keyword in node.keywords)]
        )
    return False


def _policy_constant(name: str) -> bool:
    bare = name.strip("_")
    return name.isupper() and bool(CONSTANT_WORDS.search(bare)) and not SIZE_WORDS.search(bare)


def _calls(function: ast.AST) -> Iterator[str]:
    """The decision shapes of the calls directly inside `function` (not inside a nested function)."""
    stack = list(ast.iter_child_nodes(function))
    while stack:
        node = stack.pop()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Lambda):
            continue
        stack.extend(ast.iter_child_nodes(node))
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name) and node.func.id in {"min", "max"}:
            if any(keyword.arg == "key" for keyword in node.keywords):
                yield "min-max-key"
        elif (
            isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "random"
        ):
            yield "random"


def scan_source(module: str, source: str) -> set[Hit]:
    """Every name of one module that has the shape of a decision."""
    hits: set[Hit] = set()

    def visit(node: ast.AST, scope: str, in_function: bool) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                name = f"{scope}.{child.name}" if scope else child.name
                if FUNCTION_WORDS.search(child.name.lower().strip("_")):
                    hits.add(Hit(module, name, "function"))
                hits.update(Hit(module, name, shape) for shape in _calls(child))
                visit(child, name, True)
            elif isinstance(child, ast.ClassDef):
                visit(child, f"{scope}.{child.name}" if scope else child.name, in_function)
            elif isinstance(child, ast.Assign | ast.AnnAssign) and not in_function and child.value is not None:
                targets = child.targets if isinstance(child, ast.Assign) else [child.target]
                for target in targets:
                    if isinstance(target, ast.Name) and _policy_constant(target.id) and _numeric(child.value):
                        hits.add(Hit(module, f"{scope}.{target.id}" if scope else target.id, "constant"))
            else:
                visit(child, scope, in_function)

    visit(ast.parse(source), "", False)
    return hits


def modules(src: Path, packages: Iterable[str]) -> dict[str, Path]:
    """Module name -> file of every module of `packages` below `src`."""
    found: dict[str, Path] = {}
    for package in packages:
        for path in sorted((src / package).rglob("*.py")):
            found[".".join(path.relative_to(src).with_suffix("").parts)] = path
    return found


def scan(src: Path, packages: Iterable[str]) -> dict[str, set[str]]:
    """Module -> the names of the module that have the shape of a decision."""
    found: dict[str, set[str]] = {}
    for module, path in modules(src, packages).items():
        names = {hit.name for hit in scan_source(module, path.read_text(encoding="utf-8"))}
        if names:
            found[module] = names
    return found


def unlisted(found: dict[str, set[str]], listed: dict[str, dict[str, str]]) -> dict[str, list[str]]:
    """Names the scan found that the allow-list does not name: new decisions."""
    missing = {module: sorted(names - set(listed.get(module, {}))) for module, names in found.items()}
    return {module: names for module, names in missing.items() if names}


def stale(found: dict[str, set[str]], listed: dict[str, dict[str, str]]) -> dict[str, list[str]]:
    """Names the allow-list names that the scan no longer finds: entries to remove."""
    gone = {module: sorted(set(names) - found.get(module, set())) for module, names in listed.items()}
    return {module: names for module, names in gone.items() if names}


def _allow_list() -> dict[str, object]:
    document = json.loads(ALLOW_LIST.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def _listed_names() -> dict[str, dict[str, str]]:
    names = _allow_list()["names"]
    assert isinstance(names, dict)
    return names


def _listed_settings() -> dict[str, str]:
    settings = _allow_list()["settings"]
    assert isinstance(settings, dict)
    return settings


def inventory_items(text: str) -> dict[str, str]:
    """Item ID -> verdict, from the summary table of the inventory."""
    items: dict[str, str] = {}
    for line in text.splitlines():
        match = SUMMARY_ROW.match(line)
        if match:
            assert match.group(1) not in items, f"item {match.group(1)} twice in the summary table"
            items[match.group(1)] = match.group(3)
    return items


def inventory_modules(text: str) -> dict[str, str]:
    """Module path -> its cell (item IDs or `none - <reason>`), from the module table of the inventory."""
    rows: dict[str, str] = {}
    for line in text.splitlines():
        match = MODULE_ROW.match(line)
        if match:
            rows[match.group(1)] = match.group(2).strip()
    return rows


def _judged(value: str, items: dict[str, str]) -> bool:
    return value in NOT_A_DECISION or value in items


def test_every_module_of_the_device_is_in_the_inventory() -> None:
    prefixes = tuple(f"src/{package}/" for package in PACKAGES)
    rows = inventory_modules(INVENTORY.read_text(encoding="utf-8"))
    rows = {path: cell for path, cell in rows.items() if path.startswith(prefixes)}
    paths = {path.relative_to(ROOT).as_posix() for path in modules(SRC, PACKAGES).values()}
    assert sorted(paths - set(rows)) == [], "a module of the device without a line in runner-logic-inventory.md"
    assert sorted(set(rows) - paths) == [], "a line of runner-logic-inventory.md for a module that no longer exists"
    items = inventory_items(INVENTORY.read_text(encoding="utf-8"))
    for path, cell in rows.items():
        if cell.startswith("none"):
            assert re.match(r"^none - \S", cell), f"{path}: `none - <reason>`"
            continue
        named = [part.strip() for part in cell.split(",")]
        assert all(ITEM_ID.match(part) and part in items for part in named), f"{path}: {cell}"


def test_every_decision_shaped_name_is_listed() -> None:
    new = unlisted(scan(SRC, PACKAGES), _listed_names())
    assert new == {}, (
        "new decision on the device (KONZEPT E-68, ADR-820): build it in the hub and send the result, or record it in "
        "docs/platform/runner-logic-inventory.md with the verdict `stays` and list it in tests/platform/"
        "runner_decisions.json"
    )


def test_no_listed_name_is_stale() -> None:
    assert stale(scan(SRC, PACKAGES), _listed_names()) == {}, "remove the entry: the allow-list only shrinks"


def test_every_listed_name_is_judged() -> None:
    items = inventory_items(INVENTORY.read_text(encoding="utf-8"))
    values = {
        f"{module}:{name}": value
        for module, names in _listed_names().items()
        for name, value in names.items()
        if not _judged(value, items)
    }
    values.update({f"setting:{name}": value for name, value in _listed_settings().items() if not _judged(value, items)})
    assert values == {}


def test_every_runner_setting_is_listed() -> None:
    assert sorted(set(runner_config.NAMES) ^ set(_listed_settings())) == []


def test_open_decisions_never_grow() -> None:
    items = inventory_items(INVENTORY.read_text(encoding="utf-8"))
    values = [value for names in _listed_names().values() for value in names.values()]
    values += list(_listed_settings().values())
    open_count = sum(1 for value in values if items.get(value) in {"moves", "removed"})
    assert open_count <= OPEN_DECISIONS_CEILING, "a new decision of the verdict moves or removed (E-68)"
    assert open_count == OPEN_DECISIONS_CEILING, "lower OPEN_DECISIONS_CEILING to the new count: it only shrinks"


SEEDED = """
import random

RETRY_DELAY_S = 30
HOLD_MINUTES = 5 * 60
BUFFER_BYTES = 65536
NAME = "x"


class Placement:
    FREE_SHARE = 0.2

    def pick_device(self, devices):
        return max(devices, key=lambda device: device.free)


def admit(job):
    return random.random() < 0.5


def run(job):
    return min(job.slots, key=len)
"""


def test_the_scan_finds_a_seeded_decision(tmp_path: Path) -> None:
    hits = {(hit.name, hit.shape) for hit in scan_source("seeded", SEEDED)}
    assert hits == {
        ("RETRY_DELAY_S", "constant"),
        ("HOLD_MINUTES", "constant"),
        ("Placement.FREE_SHARE", "constant"),
        ("Placement.pick_device", "function"),
        ("Placement.pick_device", "min-max-key"),
        ("admit", "function"),
        ("admit", "random"),
        ("run", "min-max-key"),
    }
    package = tmp_path / "agent_runner" / "vm"
    package.mkdir(parents=True)
    (package / "seeded.py").write_text(SEEDED, encoding="utf-8")
    found = scan(tmp_path, ["agent_runner"])
    listed = {"agent_runner.vm.seeded": {"RETRY_DELAY_S": "VM-01", "Gone.name": "VM-02"}}
    assert unlisted(found, listed) == {
        "agent_runner.vm.seeded": [
            "HOLD_MINUTES",
            "Placement.FREE_SHARE",
            "Placement.pick_device",
            "admit",
            "run",
        ]
    }
    assert stale(found, listed) == {"agent_runner.vm.seeded": ["Gone.name"]}


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("X_TIMEOUT = 'a'", set()),
        ("X_TIMEOUT = True", set()),
        ("lower_timeout = 5", set()),
        ("MAX_BYTES_S = 5", set()),
        ("X_TIMEOUT = -5", {"X_TIMEOUT"}),
        ("X_TIMEOUT = timedelta(seconds=5)", {"X_TIMEOUT"}),
        ("X_TIMEOUT = dt.timedelta(minutes=5)", {"X_TIMEOUT"}),
        ("X_TIMEOUT = timedelta(seconds=other)", set()),
        ("X_TIMEOUT: float = 5.0", {"X_TIMEOUT"}),
        ("X_TIMEOUT: float", set()),
        ("def f():\n    X_TIMEOUT = 5\n", set()),
        ("def f():\n    def choose():\n        pass\n", {"f.choose"}),
        ("def f():\n    g = lambda xs: max(xs, key=len)\n", set()),
        ("def f(xs):\n    return max(xs)\n", set()),
        ("def f(xs):\n    return obj.random()\n", set()),
        ("if True:\n    POLL_S = 3\n", {"POLL_S"}),
    ],
)
def test_the_scan_shapes(source: str, expected: set[str]) -> None:
    assert {hit.name for hit in scan_source("m", source)} == expected


def test_the_inventory_tables_parse() -> None:
    text = (
        "| WV-01 | high | moves | x |\n| WV-02 | low | stays | y |\n"
        "| `src/agent_runner/a.py` | WV-01, WV-02 |\n| `src/agent_runner/b.py` | none - parsing only |\n"
    )
    assert inventory_items(text) == {"WV-01": "moves", "WV-02": "stays"}
    assert inventory_modules(text) == {
        "src/agent_runner/a.py": "WV-01, WV-02",
        "src/agent_runner/b.py": "none - parsing only",
    }
    with pytest.raises(AssertionError, match="twice"):
        inventory_items("| WV-01 | high | moves | x |\n| WV-01 | low | stays | y |\n")
    assert _judged("transport", {})
    assert _judged("WV-01", {"WV-01": "moves"})
    assert not _judged("WV-09", {})
