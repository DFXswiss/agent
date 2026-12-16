"""E-88: hub work runs only on the hub (KONZEPT E-88, ADR-1316).

A runner device runs CI jobs, the sessions of tasks and Ubuntu VMs, plus only what these strictly need; everything
else is coordination and belongs on the hub. The inventory `docs/platform/runner-coordination-inventory.md` lists
what is still coordination on the device and the work packages P1 to P12 that move it. This suite keeps that picture
true for every later pull request. It reads what the device holds:

- from the runner's own registries (`agent_runner.registry`, the extension points of ADR-027 section 4), so every
  name is the one the runner runs, however a module builds it:
  - **tasks**: the daemon tasks (`<area>/tasks.py:TASKS`);
  - **requests**: the device request kinds (`<area>/requests.py:HANDLERS`);
  - **steps**: the reconcile steps (`<area>/reconcile.py:STEPS`);
  - **hints**: the WebSocket hint kinds (`<area>/hints.py:HANDLERS`);
- from a scan of the source of `src/agent_runner`, `src/agent_guest` and the legacy modules the runner imports (the
  same list as `test_runner_decisions.py`, ADR-820 section 1):
  - **routes**: per module, every string that starts with `/v1/device/` (a route of the hub's device API; the fields
    of an f-string are written `{}`);
  - **github**: every module that calls GitHub: a string outside a docstring that starts with a path of GitHub's API
    (`/repos/...`, `/graphql`, ...), a call of `graphql`, `graphql_read` or `graphql_try`, or a call of
    `identity_client`.

Every entry must be listed in one file of `runner_coordination/`: `execution.json` with its class (`execution:CI`,
`execution:session`, `execution:VM`, `execution:support`, or `credential` for a credential function of ADR-538 that
moves with ADR-538), or the file of the work package that moves it to the hub (`P1.json` ... `P12.json`, `P11a.json`,
`P11b.json`; only packages with entries have a file), whose `ceiling` equals its entries. A new entry the files do not
name fails (new coordination on the device, or new execution that a reviewer must judge); a listed entry that is no
longer found fails as well, so the lists shrink with every move. That a package's entries and `ceiling` only go down
against the merge base is checked by `test_runner_coordination_ceiling.py`, which needs the history of
`origin/develop`. The scan is a net, not a proof: the review finds the rest (`REVIEW.md`, "Hub work runs only on the
hub").
"""

from __future__ import annotations

import ast
import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from agent_runner import registry
from tests.platform.test_runner_decisions import LEGACY_MODULES

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
PACKAGES = ("agent_runner", "agent_guest")
"""The code that runs on a device: the runner on its host and the guest agent in each of its VMs."""
ALLOW_LISTS = Path(__file__).with_name("runner_coordination")
EXECUTION_FILE = "execution"
INVENTORY = ROOT / "docs" / "platform" / "runner-coordination-inventory.md"
REGISTERED = ("tasks", "requests", "steps", "hints")
SCANNED = ("routes", "github")
SECTIONS = REGISTERED + SCANNED
EXECUTION = frozenset({"execution:CI", "execution:session", "execution:VM", "execution:support", "credential"})
PACKAGE = re.compile(r"^P(?:[1-9]|1[0-2])[ab]?$")
"""A work package of ADR-1316 section 8: P1 ... P12, with a letter where a package is split (P11a, P11b)."""
INVENTORY_PACKAGE = re.compile(r"^- \*\*(P\d+[ab]?)\*\*", re.MULTILINE)
DEVICE_ROUTE = "/v1/device/"
GITHUB_PATHS = (
    "/app",
    "/apps",
    "/enterprises",
    "/gists",
    "/graphql",
    "/installation",
    "/meta",
    "/notifications",
    "/orgs",
    "/rate_limit",
    "/repos",
    "/repositories",
    "/search",
    "/user",
    "/users",
)
"""The first segment of a path of GitHub's REST and GraphQL API."""
GITHUB_CALLS = frozenset({"graphql", "graphql_read", "graphql_try", "identity_client"})
"""Calls that reach GitHub: the GraphQL client and the client of a GitHub identity."""


def _text(node: ast.expr) -> str | None:
    """The text of a string, or of an f-string with every field written `{}`; None for anything else."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(
            value.value if isinstance(value, ast.Constant) and isinstance(value.value, str) else "{}"
            for value in node.values
        )
    return None


def github_path(text: str) -> bool:
    """Whether `text` starts with a path of GitHub's API (a whole first segment, so `/approval` is none)."""
    return any(text == path or text.startswith((path + "/", path + "?")) for path in GITHUB_PATHS)


def _docstrings(tree: ast.Module) -> set[int]:
    """The `id` of every docstring node of the module, its classes and functions: text, not a call."""
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                found.add(id(first.value))
    return found


def scan_source(source: str) -> tuple[set[str], bool]:
    """(the device routes, whether the module calls GitHub) of one module."""
    tree = ast.parse(source)
    skip = _docstrings(tree)
    routes: set[str] = set()
    github = False
    stack: list[ast.AST] = [tree]
    while stack:
        node = stack.pop()
        if isinstance(node, ast.JoinedStr | ast.Constant):
            text = None if id(node) in skip else _text(node)
            if text is not None and text.startswith(DEVICE_ROUTE):
                routes.add(text)
            elif text is not None and github_path(text):
                github = True
            if isinstance(node, ast.JoinedStr):
                stack.extend(value.value for value in node.values if isinstance(value, ast.FormattedValue))
            continue
        if isinstance(node, ast.Call):
            callee = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            github = github or callee in GITHUB_CALLS
        stack.extend(ast.iter_child_nodes(node))
    return routes, github


def modules(
    src: Path, packages: tuple[str, ...] = PACKAGES, legacy: tuple[str, ...] = ()
) -> Iterator[tuple[str, Path]]:
    for package in packages:
        for path in sorted((src / package).rglob("*.py")):
            yield ".".join(path.relative_to(src).with_suffix("").parts), path
    for name in legacy:
        yield name, src.joinpath(*name.split(".")).with_suffix(".py")


def registered(package: str = registry.ROOT_PACKAGE) -> dict[str, set[str]]:
    """The names the runner's registries hold (the runner's own discovery, so no name is missed or guessed)."""
    return {
        "tasks": {task.name for task in registry.tasks(package)},
        "requests": set(registry.request_handlers(package)),
        "steps": {step.name for step in registry.reconcile_steps(package)},
        "hints": set(registry.hint_handlers(package)),
    }


def scan(src: Path, packages: tuple[str, ...] = PACKAGES, legacy: tuple[str, ...] = ()) -> dict[str, object]:
    """`routes` as module -> set and the `github` modules as a set."""
    routes: dict[str, set[str]] = {}
    github: set[str] = set()
    for module, path in modules(src, packages, legacy):
        found_routes, calls = scan_source(path.read_text(encoding="utf-8"))
        if found_routes:
            routes[module] = found_routes
        if calls:
            github.add(module)
    return {"routes": routes, "github": github}


def found_entries(names: dict[str, set[str]], scanned: dict[str, object]) -> set[str]:
    keys = {f"{section}:{name}" for section in REGISTERED for name in names[section]}
    github = scanned["github"]
    assert isinstance(github, set)
    keys |= {f"github:{module}" for module in github}
    per_module = scanned["routes"]
    assert isinstance(per_module, dict)
    keys |= {f"routes:{module}:{route}" for module, routes in per_module.items() for route in routes}
    return keys


def entries(document: dict[str, object]) -> dict[str, str]:
    """`section:key` (`routes:module:route` for routes) -> class, of one allow-list document."""
    flat: dict[str, str] = {}
    for section in SECTIONS:
        listed = document.get(section, {})
        assert isinstance(listed, dict), section
        for key, value in listed.items():
            if isinstance(value, dict):
                flat.update({f"{section}:{key}:{inner}": str(cls) for inner, cls in value.items()})
            else:
                flat[f"{section}:{key}"] = str(value)
    return flat


def load_allow_lists(directory: Path = ALLOW_LISTS) -> dict[str, dict[str, object]]:
    """File stem -> allow-list document."""
    documents: dict[str, dict[str, object]] = {}
    for path in sorted(directory.glob("*.json")):
        document = json.loads(path.read_text(encoding="utf-8"))
        assert isinstance(document, dict), path.name
        documents[path.stem] = document
    return documents


def coordination(documents: dict[str, dict[str, object]]) -> dict[str, str]:
    """`section:key` -> work package, of every package file."""
    return {
        key: cls
        for stem, document in documents.items()
        if stem != EXECUTION_FILE
        for key, cls in entries(document).items()
    }


def problems(documents: dict[str, dict[str, object]], found: set[str], inventory: str) -> list[str]:
    """Everything that breaks the rules of the allow-list files (module docstring)."""
    result: list[str] = []
    listed: dict[str, str] = {}
    packages = set(INVENTORY_PACKAGE.findall(inventory))
    for stem, document in documents.items():
        flat = entries(document)
        result += [f"{key} in {listed[key]} and {stem}" for key in sorted(flat) if key in listed]
        listed.update(dict.fromkeys(flat, stem))
        if stem == EXECUTION_FILE:
            result += [
                f"{stem}: {key} = {cls} is no class" for key, cls in sorted(flat.items()) if cls not in EXECUTION
            ]
            continue
        if not PACKAGE.match(stem) or stem not in packages:
            result.append(f"{stem}.json: no work package of the inventory")
        result += [f"{stem}: {key} = {cls} is not {stem}" for key, cls in sorted(flat.items()) if cls != stem]
        if document.get("ceiling") != len(flat) or not flat:
            result.append(f"{stem}: {len(flat)} entries, ceiling {document.get('ceiling')}")
    result += [f"new, not listed: {key}" for key in sorted(found - set(listed))]
    result += [f"stale, no longer found: {key}" for key in sorted(set(listed) - found)]
    return result


def test_the_device_holds_only_listed_coordination() -> None:
    found = found_entries(registered(), scan(SRC, PACKAGES, LEGACY_MODULES))
    assert problems(load_allow_lists(), found, INVENTORY.read_text(encoding="utf-8")) == [], (
        "hub work runs only on the hub (KONZEPT E-88, ADR-1316): build new coordination in the hub; list a new entry "
        "of execution in tests/platform/runner_coordination/execution.json with its class, and remove one that is gone"
    )


def test_the_inventory_names_every_registered_name() -> None:
    text = INVENTORY.read_text(encoding="utf-8")
    names = registered()
    assert (
        sorted(f"{section}:{name}" for section in REGISTERED for name in names[section] if f"`{name}`" not in text)
        == []
    )


SEEDED = '''
"""A module that names `/repos/x` and "/v1/device/pr-watch" in its docstring only."""

TARGET = "/v1/device/pr-watch"
RULE = "/approval/x"


def read(client, repo):
    """Reads "/repos/{repo}" (docstring)."""
    return client.request("GET", f"/repos/{repo}/pulls")


class Watch:
    def route(self, task):
        return f"/v1/device/tasks/{task}/modes/{self.mode}/driver"
'''


def test_the_scan_finds_a_seeded_shape() -> None:
    assert scan_source(SEEDED) == ({"/v1/device/pr-watch", "/v1/device/tasks/{}/modes/{}/driver"}, True)
    assert scan_source('"""/repos/x"""\nX = "/approval"\n') == (set(), False)
    assert scan_source("async def f(c):\n    return await c.graphql_try('q', {})\n") == (set(), True)
    assert scan_source("def f(e):\n    return ops.identity_client(e)\n") == (set(), True)
    assert scan_source("X = f'{BASE}/repos/x'\nY = f'/v1/{f\"/repos/{z}\"}'\n") == (set(), True)
    assert github_path("/repos")
    assert github_path("/user?per_page=1")
    assert not github_path("/approval")
    assert not github_path("/v1/device/state")
    assert not github_path("repos/x")


AREA = {
    "tasks.py": 'from agent_runner.registry import TaskSpec\nNAME = "named"\n\nasync def run(context):\n    pass\n\n'
    'TASKS = [TaskSpec(name="keyword", run=run), TaskSpec(NAME, run), *[TaskSpec(f"made-{n}", run) for n in "a"]]\n',
    "requests.py": "from fakerunner.area.kinds import KIND\n\nasync def run(flow):\n    pass\n\n"
    "HANDLERS = dict([(KIND, run)])\n",
    "kinds.py": 'KIND = "imported.kind"\n',
    "reconcile.py": "from agent_runner.registry import ReconcileStep\n\nasync def run(context):\n    pass\n\n"
    'STEPS = (ReconcileStep(order=1, name="step", run=run),)\n',
    "hints.py": 'async def run(context, hint):\n    pass\n\nHANDLERS = {"hint" + ".kind": run}\n',
}


def test_the_registries_resolve_every_way_of_naming(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    area = tmp_path / "fakerunner" / "area"
    area.mkdir(parents=True)
    (tmp_path / "fakerunner" / "__init__.py").write_text("", encoding="utf-8")
    (area / "__init__.py").write_text("", encoding="utf-8")
    for name, source in AREA.items():
        (area / name).write_text(source, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        assert registered("fakerunner") == {
            "tasks": {"keyword", "named", "made-a"},
            "requests": {"imported.kind"},
            "steps": {"step"},
            "hints": {"hint.kind"},
        }
    finally:
        for module in [name for name in sys.modules if name.startswith("fakerunner")]:
            del sys.modules[module]


def test_the_rules_find_every_break() -> None:
    inventory = "- **P3** watch\n- **P12** rest\n"
    documents: dict[str, dict[str, object]] = {
        "execution": {
            "tasks": {"gone": "execution:support", "odd": "other"},
            "github": {"m.merge": "execution:session"},
        },
        "P3": {"ceiling": 3, "tasks": {"watch": "P3"}, "routes": {"m.watch": {"/v1/device/pr-watch": "P3"}}},
        "P12": {"ceiling": 1, "github": {"m.merge": "P12"}, "requests": {"k": "P2"}},
        "P2": {"ceiling": 0},
    }
    found = {
        "tasks:watch",
        "tasks:odd",
        "routes:m.watch:/v1/device/pr-watch",
        "github:m.merge",
        "hints:new",
        "requests:k",
    }
    assert problems(documents, found, inventory) == [
        "execution: tasks:odd = other is no class",
        "P3: 2 entries, ceiling 3",
        "github:m.merge in execution and P12",
        "P12: requests:k = P2 is not P12",
        "P12: 2 entries, ceiling 1",
        "P2.json: no work package of the inventory",
        "P2: 0 entries, ceiling 0",
        "new, not listed: hints:new",
        "stale, no longer found: tasks:gone",
    ]
    assert coordination(documents) == {
        "tasks:watch": "P3",
        "routes:m.watch:/v1/device/pr-watch": "P3",
        "github:m.merge": "P12",
        "requests:k": "P2",
    }
