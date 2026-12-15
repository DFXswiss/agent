"""E-88: hub work runs only on the hub (KONZEPT E-88, ADR-1316).

A runner device runs CI jobs, the sessions of tasks and Ubuntu VMs, plus only what these strictly need; everything
else is coordination and belongs on the hub. The inventory `docs/platform/runner-coordination-inventory.md` lists
what is still coordination on the device and the work packages P1 to P12 that move it. This suite keeps that picture
true for every later pull request: a scan of `src/agent_runner` and `src/agent_guest` finds four shapes, and every
entry it finds must be listed in `runner_coordination/allow.json` with its class:

- **tasks**: the name of every `TaskSpec` of a `tasks.py` (`TASKS`, run by the runner's supervisor);
- **requests**: every key of `HANDLERS` of a `requests.py` (the device request kinds the hub sends);
- **routes**: per module, every string that starts with `/v1/device/` (a route of the hub's device API; the fields of
  an f-string are written `{}`);
- **github**: every module that calls GitHub: a string outside a docstring that starts with a path of GitHub's API
  (`/repos/...`, `/graphql`, ...), a call of `graphql`, `graphql_read` or `graphql_try`, or a call of
  `identity_client`.

A class is `execution:CI`, `execution:session`, `execution:VM`, `execution:support`, `credential` (a credential
function of ADR-538 that moves to the central executor with ADR-538, not with ADR-1316), or the work package of a
coordination item (`P1` ... `P12`, `P11a`, `P11b`). A new entry that the list does not name fails (new coordination
on the device, or new execution that a reviewer must judge); a listed entry the scan no longer finds fails as well, so
the list shrinks with every move. The `ceiling` equals the number of coordination entries; that it only goes down
against the merge base is checked by `test_runner_coordination_ceiling.py`, which needs the history of
`origin/develop`. The scan is a net, not a proof: the review finds the rest (`REVIEW.md`, "Hub work runs only on the
hub").
"""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
PACKAGES = ("agent_runner", "agent_guest")
"""The code that runs on a device: the runner on its host and the guest agent in each of its VMs."""
ALLOW_LIST = Path(__file__).with_name("runner_coordination") / "allow.json"
INVENTORY = ROOT / "docs" / "platform" / "runner-coordination-inventory.md"
SECTIONS = ("tasks", "requests", "routes", "github")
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
MODULE_LEVEL = "<module>"


def _leading_text(node: ast.expr) -> str | None:
    """The text of a string, or of an f-string with every field written `{}`; None for anything else."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts = []
        for value in node.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                parts.append(value.value)
            else:
                parts.append("{}")
        return "".join(parts)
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


def scan_source(source: str) -> tuple[set[str], set[str]]:
    """(the device routes, the functions that call GitHub: `Class.method`, `outer.inner`, `<module>`) of one
    module."""
    tree = ast.parse(source)
    skip = _docstrings(tree)
    routes: set[str] = set()
    github: set[str] = set()

    def visit(node: ast.AST, scope: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                visit(child, f"{scope}.{child.name}" if scope else child.name)
                continue
            if isinstance(child, ast.JoinedStr | ast.Constant) and id(child) not in skip:
                text = _leading_text(child)
                if text is not None:
                    if text.startswith(DEVICE_ROUTE):
                        routes.add(text)
                    elif github_path(text):
                        github.add(scope or MODULE_LEVEL)
                if isinstance(child, ast.JoinedStr):
                    continue  # its fields are no further strings of their own
            if isinstance(child, ast.Call):
                callee = child.func.attr if isinstance(child.func, ast.Attribute) else getattr(child.func, "id", "")
                if callee in GITHUB_CALLS:
                    github.add(scope or MODULE_LEVEL)
            visit(child, scope)

    visit(tree, "")
    return routes, github


def task_names(source: str) -> list[str]:
    """The names of the `TaskSpec(...)` calls of a `tasks.py`."""
    names: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == "TaskSpec":
            first = node.args[0] if node.args else None
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                names.append(first.value)
    return names


def request_kinds(source: str, module: str = "") -> list[str]:
    """The keys of the module-level dict `HANDLERS` of a `requests.py`: a string, a name of a module-level string of
    the same module, or - for a name imported from elsewhere - `<module>.<name>`."""
    kinds: list[str] = []
    strings: dict[str, str] = {}
    handlers: list[ast.Dict] = []
    targets: list[ast.expr]
    value: ast.expr | None
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        else:
            continue
        names = [target.id for target in targets if isinstance(target, ast.Name)]
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            strings.update(dict.fromkeys(names, value.value))
        if "HANDLERS" in names and isinstance(value, ast.Dict):
            handlers.append(value)
    for handler in handlers:
        for key in handler.keys:
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                kinds.append(key.value)
            elif isinstance(key, ast.Name):
                kinds.append(strings.get(key.id, f"{module}.{key.id}"))
    return kinds


def modules(src: Path, packages: tuple[str, ...] = PACKAGES) -> Iterator[tuple[str, Path]]:
    for package in packages:
        for path in sorted((src / package).rglob("*.py")):
            yield ".".join(path.relative_to(src).with_suffix("").parts), path


def scan(src: Path, packages: tuple[str, ...] = PACKAGES) -> dict[str, object]:
    """What the device holds: `tasks`, `requests` and the `github` modules as sets, `routes` as module -> set."""
    tasks: set[str] = set()
    requests: set[str] = set()
    routes: dict[str, set[str]] = {}
    github: set[str] = set()
    for module, path in modules(src, packages):
        source = path.read_text(encoding="utf-8")
        if path.name == "tasks.py":
            tasks.update(task_names(source))
        if path.name == "requests.py":
            requests.update(request_kinds(source, module))
        found_routes, found_github = scan_source(source)
        if found_routes:
            routes[module] = found_routes
        if found_github:
            github.add(module)
    return {"tasks": tasks, "requests": requests, "routes": routes, "github": github}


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


def found_entries(found: dict[str, object]) -> set[str]:
    keys: set[str] = set()
    for section in ("tasks", "requests", "github"):
        names = found[section]
        assert isinstance(names, set)
        keys |= {f"{section}:{name}" for name in names}
    per_module = found["routes"]
    assert isinstance(per_module, dict)
    keys |= {f"routes:{module}:{route}" for module, routes in per_module.items() for route in routes}
    return keys


def coordination(document: dict[str, object]) -> dict[str, str]:
    """The entries whose class is a work package."""
    return {key: cls for key, cls in entries(document).items() if PACKAGE.match(cls)}


def problems(document: dict[str, object], found: dict[str, object], inventory: str) -> list[str]:
    """Everything that breaks the rules of the allow-list (module docstring)."""
    listed = entries(document)
    seen = found_entries(found)
    result = [f"new, not listed: {key}" for key in sorted(seen - set(listed))]
    result += [f"stale, no longer found: {key}" for key in sorted(set(listed) - seen)]
    result += [
        f"no class: {key} = {cls}"
        for key, cls in sorted(listed.items())
        if not (cls in EXECUTION or PACKAGE.match(cls))
    ]
    packages = set(INVENTORY_PACKAGE.findall(inventory))
    result += [
        f"{key}: {cls} is no package of the inventory"
        for key, cls in sorted(coordination(document).items())
        if cls not in packages
    ]
    count = len(coordination(document))
    if document.get("ceiling") != count:
        result.append(f"ceiling {document.get('ceiling')}, {count} coordination entries")
    return result


def load() -> dict[str, object]:
    document = json.loads(ALLOW_LIST.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def test_the_device_holds_only_listed_coordination() -> None:
    found = problems(load(), scan(SRC), INVENTORY.read_text(encoding="utf-8"))
    assert found == [], (
        "hub work runs only on the hub (KONZEPT E-88, ADR-1316): build new coordination in the hub; list a new entry "
        "of execution in tests/platform/runner_coordination/allow.json with its class, and remove an entry that is gone"
    )


def test_the_inventory_names_every_task_of_the_allow_list() -> None:
    text = INVENTORY.read_text(encoding="utf-8")
    tasks = load().get("tasks", {})
    assert isinstance(tasks, dict)
    assert sorted(name for name in tasks if f"`{name}`" not in text) == []


SEEDED = '''
"""A module that names `/repos/x` and "/v1/device/pr-watch" in its docstring only."""

TARGET = "/v1/device/pr-watch"
RULE = "/approval/x"


def read(client, repo):
    """Reads "/repos/{repo}" (docstring)."""
    return client.request("GET", f"/repos/{repo}/pulls")


class Watch:
    async def round(self, env):
        async with ops.identity_client(env) as client:
            return await client.graphql("query", {})

    def route(self, task):
        return f"/v1/device/tasks/{task}/modes/{self.mode}/driver"


def outer():
    def inner(client):
        return client.get("/graphql")

    return inner


def plain():
    return "/repositories"
'''


def test_the_scan_finds_a_seeded_shape() -> None:
    routes, github = scan_source(SEEDED)
    assert routes == {"/v1/device/pr-watch", "/v1/device/tasks/{}/modes/{}/driver"}
    assert github == {"read", "Watch.round", "outer.inner", "plain"}
    assert task_names('TASKS = [TaskSpec("a", run), registry.TaskSpec("b", run), TaskSpec(name)]') == ["a", "b"]
    source = 'KIND = "mac.restore"\nHANDLERS: dict = {"github.pull_status": f, KIND: g, OTHER: h}\nX = {"x": f}\n'
    assert request_kinds(source, "m") == ["github.pull_status", "mac.restore", "m.OTHER"]
    assert request_kinds('HANDLERS = {"a": f, **more}\n') == ["a"]
    assert github_path("/repos")
    assert github_path("/user?per_page=1")
    assert not github_path("/approval")
    assert not github_path("/v1/device/state")
    assert not github_path("repos/x")


def test_the_rules_find_every_break(tmp_path: Path) -> None:
    package = tmp_path / "agent_runner" / "github"
    package.mkdir(parents=True)
    (package / "tasks.py").write_text('TASKS = [TaskSpec("watch", run)]\n', encoding="utf-8")
    (package / "requests.py").write_text('HANDLERS = {"github.pull_status": run}\n', encoding="utf-8")
    (package / "watch.py").write_text(SEEDED, encoding="utf-8")
    (package / "merge.py").write_text('def merge(client):\n    return client.request("PUT", "/repos/x")\n', "utf-8")
    (package / "plain.py").write_text('"""Calls `/repos/x` in its docstring only."""\nX = "/approval"\n', "utf-8")
    found = scan(tmp_path, ("agent_runner",))
    assert found["github"] == {"agent_runner.github.watch", "agent_runner.github.merge"}
    inventory = "- **P3** watch\n- **P12** rest\n"
    document: dict[str, object] = {
        "ceiling": 3,
        "tasks": {"watch": "P3", "gone": "execution:support"},
        "requests": {"github.pull_status": "P2"},
        "routes": {"agent_runner.github.watch": {"/v1/device/pr-watch": "P3"}},
        "github": {"agent_runner.github.watch": "P3", "agent_runner.github.plain": "other"},
    }
    assert problems(document, found, inventory) == [
        "new, not listed: github:agent_runner.github.merge",
        "new, not listed: routes:agent_runner.github.watch:/v1/device/tasks/{}/modes/{}/driver",
        "stale, no longer found: github:agent_runner.github.plain",
        "stale, no longer found: tasks:gone",
        "no class: github:agent_runner.github.plain = other",
        "requests:github.pull_status: P2 is no package of the inventory",
        "ceiling 3, 4 coordination entries",
    ]
    assert coordination(document) == {
        "tasks:watch": "P3",
        "requests:github.pull_status": "P2",
        "routes:agent_runner.github.watch:/v1/device/pr-watch": "P3",
        "github:agent_runner.github.watch": "P3",
    }
