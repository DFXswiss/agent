"""No test reads the shipped value of a feature switch (CONTRIBUTING.md, "Switching a feature on or off is a one-line
change"): switching a feature on or off in an environment is a change of exactly its line in
`src/agent_hub/features.json`, so no test, fixture or snapshot may depend on that line.

The guard knows these forms of reaching the shipped file from a test module:

- `PATH`, `load` or `switches` imported by name from `agent_hub.features` (a name bound before the test session puts
  the test file in place of the shipped one);
- `<features>.PATH` and `<features>.load()` without a path, where `<features>` is `agent_hub.features` under any name
  (`from agent_hub import features as x`, `import agent_hub.features as x`, or the dotted `agent_hub.features`);
- the file's name: a string with `agent_hub/features.json`, or `"features.json"` given to `with_name` or joined with `/`
  to a path that names `agent_hub`;
- a hub served by a process of its own (`"-m", "agent_hub"`, alone or with `serve`): such a process never gets the
  test file, so it is allowed only where it tests the entry point itself and asserts nothing that depends on a
  switch (`PROCESS_TESTS`); every other hub process starts through a launcher that switches every feature on
  (`scripts/hub_test_server.py`, `e2e/platform/orchestrator/services.py`).

It fails on every such place outside the ones that belong to the mechanism: the form test of the shipped file
(`FORM_TEST`, which checks its form, never a value), the helper that puts the test file in the shipped file's place
(`tests/platform/feature_switches.py`) and this guard. The test hubs of the test process never read the shipped file
(`tests/platform/conftest.py`, `test_feature_file`). It is a net, not a proof: a test that copied a value without
reading the file is the review's to find.

The approval gate's switch per environment (`environments` in `src/agent_runner/github/approval-policy.json`, ADR-871
section 6) is a feature switch as well. The rest of that file is the gate's rule, which tests read, so the guard looks
only at its switches; it knows these forms in a module that imports `agent_runner.github.approval_policy` or
`approval_gate` by name:

- `.enabled` or `.environments` of `<approval_policy>.load()` without a path, directly or through a name bound to it
  in the module or in the same function;
- a subscript `["environments"]`, whatever it reads;
- `<approval_gate>.run(...)` in a function that has not put a policy of its own in place of the shipped one on an
  earlier line (`<monkeypatch>.setattr(<approval_policy>, "load", ...)`, itself or through a top-level function of
  the module that does).

It allows them only in the form test of that file (`APPROVAL_FORM_TEST`) and in this guard."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SHIPPED = "features.json"
HELPER = "tests/platform/feature_switches.py"
FORM_TEST = ("tests/platform/hub/core/test_features.py", "test_the_shipped_file_is_in_form_with_one_line_per_switch")
GUARD = "tests/platform/test_feature_switch_pins.py"
PROCESS_TESTS = frozenset(
    {
        ("tests/platform/hub/core/test_cli.py", "test_python_m_agent_hub_starts_and_stops"),
        ("tests/platform/hub/stream/test_process.py", "_start"),
    }
)
"""The tests of the entry point `python -m agent_hub` itself: their hub process reads the shipped file, and they assert
nothing that depends on a switch (its health, its stream and its stop)."""
READERS = frozenset({"PATH", "load", "switches"})
APPROVAL_MODULE = "agent_runner.github.approval_policy"
GATE_MODULE = "agent_runner.github.approval_gate"
APPROVAL_SHIPPED = "src/agent_runner/github/approval-policy.json"
APPROVAL_READERS = frozenset({"enabled", "environments"})
APPROVAL_FORM_TEST = (
    "tests/platform/runner/github/test_approval_policy.py",
    "test_the_shipped_file_is_in_form_with_one_line_per_switch",
)


def _feature_names(tree: ast.Module) -> tuple[set[str], set[str]]:
    """The names under which a module holds `agent_hub.features`, and those under which it holds `agent_hub`."""
    names: set[str] = set()
    packages: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "agent_hub":
            names.update(alias.asname or alias.name for alias in node.names if alias.name == "features")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "agent_hub.features" and alias.asname:
                    names.add(alias.asname)
                elif alias.name in {"agent_hub", "agent_hub.features"}:
                    packages.add(alias.asname or "agent_hub")
    return names, packages


def _is_features(node: ast.expr, names: set[str], packages: set[str]) -> bool:
    """Whether `node` is `agent_hub.features` under one of its names."""
    if isinstance(node, ast.Name):
        return node.id in names
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "features"
        and isinstance(node.value, ast.Name)
        and node.value.id in packages
    )


def _names_package(node: ast.expr, packages: set[str]) -> bool:
    """Whether the expression `node` names `agent_hub` anywhere (`Path(agent_hub.__file__)` and the like)."""
    return any(isinstance(part, ast.Name) and part.id in packages for part in ast.walk(node))


def _shipped_name(node: ast.AST, packages: set[str]) -> bool:
    """`<path>.with_name("features.json")`, or `<path naming agent_hub> / "features.json"`."""
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "with_name"
        and any(isinstance(arg, ast.Constant) and arg.value == SHIPPED for arg in node.args)
    ):
        return True
    return (
        isinstance(node, ast.BinOp)
        and isinstance(node.op, ast.Div)
        and isinstance(node.right, ast.Constant)
        and node.right.value == SHIPPED
        and _names_package(node.left, packages)
    )


def _hub_process(node: ast.AST) -> bool:
    """A list or tuple with the items `"-m", "agent_hub"` that end it or are followed by `"serve"`: the hub served by a
    process of its own (another command of the hub's CLI, such as `audit verify`, serves no feature)."""
    if not isinstance(node, ast.List | ast.Tuple):
        return False
    items = [item.value if isinstance(item, ast.Constant) else None for item in node.elts]
    return any(
        items[index : index + 2] == ["-m", "agent_hub"] and items[index + 2 : index + 3] in ([], ["serve"])
        for index in range(len(items) - 1)
    )


def _functions(tree: ast.Module) -> dict[ast.AST, str]:
    """Every node of a top-level function with that function's name."""
    owner: dict[ast.AST, str] = {}
    for top in tree.body:
        if isinstance(top, ast.FunctionDef | ast.AsyncFunctionDef):
            for node in ast.walk(top):
                owner[node] = top.name
    return owner


def readings(path: Path, text: str) -> Iterator[tuple[int, str | None, str]]:
    """The places of a Python module that read the shipped feature file: (line, enclosing function, what)."""
    tree = ast.parse(text, filename=str(path))
    names, packages = _feature_names(tree)
    owner = _functions(tree)
    # a docstring or a lone string statement names the file in prose; it reads nothing
    prose = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)
    }
    for node in ast.walk(tree):
        if id(node) in prose:
            continue
        found: str | None = None
        if isinstance(node, ast.ImportFrom) and node.module == "agent_hub.features":
            if any(alias.name in READERS for alias in node.names):
                found = "imports PATH, load or switches of agent_hub.features"
        elif isinstance(node, ast.Attribute) and node.attr == "PATH" and _is_features(node.value, names, packages):
            found = "features.PATH"
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "load"
            and _is_features(node.func.value, names, packages)
            and not node.args
            and not node.keywords
        ):
            found = "features.load() of the shipped file"
        elif (
            isinstance(node, ast.Constant) and isinstance(node.value, str) and f"agent_hub/{SHIPPED}" in node.value
        ) or _shipped_name(node, packages):
            found = "the shipped file's name"
        elif _hub_process(node):
            found = "a hub process of its own (python -m agent_hub)"
        if found is not None:
            yield getattr(node, "lineno", 0), owner.get(node), found


def _module_names(tree: ast.Module, module: str) -> set[str]:
    """The names under which a module holds `module` (`from <package> import <leaf> [as x]`, `import <module> as x`)."""
    package, _, leaf = module.rpartition(".")
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == package:
            names.update(alias.asname or alias.name for alias in node.names if alias.name == leaf)
        elif isinstance(node, ast.Import):
            names.update(alias.asname for alias in node.names if alias.name == module and alias.asname)
    return names


def _shipped_policy(node: ast.AST, policies: set[str]) -> bool:
    """`<approval_policy>.load()` without a path: the shipped approval policy."""
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "load"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id in policies
        and not node.args
        and not node.keywords
    )


def _bound_to_shipped(scope: ast.AST, policies: set[str], *, nested: bool) -> set[str]:
    """The names a scope binds to the shipped approval policy (`x = <approval_policy>.load()`); the module's own
    statements only when `nested` is false."""
    nodes = ast.walk(scope) if nested else iter(getattr(scope, "body", []))
    return {
        target.id
        for node in nodes
        if isinstance(node, ast.Assign) and _shipped_policy(node.value, policies)
        for target in node.targets
        if isinstance(target, ast.Name)
    }


def _own_policy(node: ast.AST, policies: set[str]) -> bool:
    """`<monkeypatch>.setattr(<approval_policy>, "load", ...)`: a test's own policy in place of the shipped one."""
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "setattr"
        and len(node.args) >= 2
        and isinstance(node.args[0], ast.Name)
        and node.args[0].id in policies
        and isinstance(node.args[1], ast.Constant)
        and node.args[1].value == "load"
    )


def _sets_own_policy(scope: ast.AST, policies: set[str]) -> bool:
    """Whether a function puts a policy of its own in place of the shipped one (`_own_policy`)."""
    return any(_own_policy(node, policies) for node in ast.walk(scope))


def approval_readings(path: Path, text: str) -> Iterator[tuple[int, str | None, str]]:
    """The places of a Python module that read the shipped environment switches of the approval policy
    (`APPROVAL_SHIPPED`): (line, enclosing function, what). The rest of the shipped policy (its rule, its App, its
    repositories) is no switch and stays readable."""
    tree = ast.parse(text, filename=str(path))
    policies = _module_names(tree, APPROVAL_MODULE)
    gates = _module_names(tree, GATE_MODULE)
    if not policies and not gates:
        return
    module_bound = _bound_to_shipped(tree, policies, nested=False)
    tops = [top for top in tree.body if isinstance(top, ast.FunctionDef | ast.AsyncFunctionDef)]
    switchers = {top.name for top in tops if _sets_own_policy(top, policies)}
    scopes: list[tuple[str | None, list[ast.AST]]] = [(None, [node for node in tree.body if node not in tops])]
    scopes += [(top.name, [top]) for top in tops]
    for function, roots in scopes:
        bound = module_bound | {name for root in roots for name in _bound_to_shipped(root, policies, nested=True)}
        # the first line where the scope puts a policy of its own in place, itself or through a switcher; a run of the
        # gate before it runs on the shipped switches
        own = min(
            (
                node.lineno
                for root in roots
                for node in ast.walk(root)
                if isinstance(node, ast.Call)
                and (_own_policy(node, policies) or (isinstance(node.func, ast.Name) and node.func.id in switchers))
            ),
            default=None,
        )
        for root in roots:
            for node in ast.walk(root):
                found: str | None = None
                if (
                    isinstance(node, ast.Attribute)
                    and node.attr in APPROVAL_READERS
                    and (
                        _shipped_policy(node.value, policies)
                        or (isinstance(node.value, ast.Name) and node.value.id in bound)
                    )
                ):
                    found = f"the shipped approval policy's {node.attr}"
                elif (
                    policies
                    and isinstance(node, ast.Subscript)
                    and isinstance(node.slice, ast.Constant)
                    and node.slice.value == "environments"
                ):
                    found = "the shipped approval policy's environments"
                elif (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "run"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id in gates
                    and (own is None or node.lineno < own)
                ):
                    found = "the shipped approval policy's switches (approval_gate.run without a policy of its own)"
                if found is not None:
                    yield getattr(node, "lineno", 0), function, found


def allowed(relative: str, function: str | None, what: str = "") -> bool:
    if what.startswith("a hub process"):
        return relative == GUARD or (relative, function) in PROCESS_TESTS
    if what.startswith("the shipped approval policy"):
        return relative == GUARD or (relative, function) == APPROVAL_FORM_TEST
    return relative in {HELPER, GUARD} or (relative, function) == FORM_TEST


def python_findings(root: Path = REPO) -> list[str]:
    """Every place of a Python test module (`tests/`) that reads the shipped feature file or the shipped switches of the
    approval policy and is not allowed."""
    findings: list[tuple[str, int, str]] = []
    for path in sorted((root / "tests").rglob("*.py")):
        relative = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8")
        for line, function, what in [*readings(path, text), *approval_readings(path, text)]:
            if not allowed(relative, function, what):
                findings.append((relative, line, what))
    return [f"{relative}:{line}: {what}" for relative, line, what in sorted(findings)]


def web_findings(root: Path = REPO) -> list[str]:
    """A test of the web client that names the shipped file outside a comment."""
    findings: list[str] = []
    for directory in (root / "web" / "tests", root / "web" / "e2e"):
        for path in sorted(directory.rglob("*.ts")) if directory.is_dir() else []:
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
                code = line.strip()
                if f"agent_hub/{SHIPPED}" in code and not code.startswith(("//", "*", "/*")):
                    findings.append(f"{path.relative_to(root).as_posix()}:{number}: the shipped file's name")
    return findings


def test_no_test_reads_the_shipped_value_of_a_switch() -> None:
    assert python_findings() == []
    assert web_findings() == []


def test_the_guard_finds_each_form(tmp_path: Path) -> None:
    """Every form the guard knows, in a module of a test tree of its own, and the two places it allows."""
    tests = tmp_path / "tests" / "platform"
    tests.mkdir(parents=True)
    (tests / "test_pinned.py").write_text(
        "from agent_hub import features\n"
        "import agent_hub.features as feature_file\n"
        "from agent_hub.features import PATH\n"
        "from agent_hub.features import switches\n"
        "import agent_hub\n"
        "import agent_hub.features\n"
        "from pathlib import Path\n"
        "import subprocess, sys\n"
        "def test_pin(tmp):\n"
        "    assert features.load().of('stg').on == frozenset()\n"
        "    assert feature_file.PATH.exists()\n"
        "    assert 'src/agent_hub/features.json'\n"
        "    assert features.load(PATH) and features.parse({})\n"
        "    assert agent_hub.features.load(agent_hub.features.PATH)\n"
        "    assert agent_hub.features.load()\n"
        "    assert Path(agent_hub.__file__).with_name('features.json')\n"
        "    assert Path(agent_hub.__file__).parent / 'features.json'\n"
        "    assert tmp / 'features.json' and features.load(tmp / 'features.json')\n"
        "    subprocess.Popen([sys.executable, '-m', 'agent_hub'])\n"
        "    subprocess.run([sys.executable, '-m', 'agent_hub', 'serve'])\n"
        "    subprocess.run([sys.executable, '-m', 'agent_hub', 'audit', 'verify'])\n",
        encoding="utf-8",
    )
    stream = tests / "hub" / "stream"
    stream.mkdir(parents=True)
    (stream / "test_process.py").write_text(
        "def _start():\n    return ['python', '-m', 'agent_hub']\n"
        "def test_other():\n    return ['python', '-m', 'agent_hub']\n",
        encoding="utf-8",
    )
    (tests / "feature_switches.py").write_text(
        "from agent_hub import features\ndef f(path=features.PATH):\n    return path\n", encoding="utf-8"
    )
    core = tests / "hub" / "core"
    core.mkdir(parents=True)
    (core / "test_features.py").write_text(
        "from agent_hub import features\n"
        "def test_the_shipped_file_is_in_form_with_one_line_per_switch():\n"
        "    features.load(); features.PATH\n"
        "def test_other():\n"
        "    features.load()\n",
        encoding="utf-8",
    )
    imported = "imports PATH, load or switches of agent_hub.features"
    process = "a hub process of its own (python -m agent_hub)"
    assert python_findings(tmp_path) == [
        "tests/platform/hub/core/test_features.py:5: features.load() of the shipped file",
        f"tests/platform/hub/stream/test_process.py:4: {process}",
        f"tests/platform/test_pinned.py:3: {imported}",
        f"tests/platform/test_pinned.py:4: {imported}",
        "tests/platform/test_pinned.py:10: features.load() of the shipped file",
        "tests/platform/test_pinned.py:11: features.PATH",
        "tests/platform/test_pinned.py:12: the shipped file's name",
        "tests/platform/test_pinned.py:14: features.PATH",
        "tests/platform/test_pinned.py:15: features.load() of the shipped file",
        "tests/platform/test_pinned.py:16: the shipped file's name",
        "tests/platform/test_pinned.py:17: the shipped file's name",
        f"tests/platform/test_pinned.py:19: {process}",
        f"tests/platform/test_pinned.py:20: {process}",
    ]
    web = tmp_path / "web" / "e2e"
    web.mkdir(parents=True)
    (web / "a.spec.ts").write_text(
        "// the hub's switches (src/agent_hub/features.json)\nconst f = 'src/agent_hub/features.json';\n",
        encoding="utf-8",
    )
    assert web_findings(tmp_path) == ["web/e2e/a.spec.ts:2: the shipped file's name"]


def test_the_guard_finds_each_form_of_the_approval_switches(tmp_path: Path) -> None:
    """Every form of the approval policy's switches the guard knows, the readings of its rule it leaves alone, and the
    form test it allows."""
    github = tmp_path / "tests" / "platform" / "runner" / "github"
    github.mkdir(parents=True)
    (github / "test_pinned_gate.py").write_text(
        "import json\n"
        "from agent_runner.github import approval_gate, approval_policy as ap\n"
        "SHIPPED = ap.load()\n"
        "RULE = ap.load().rule\n"
        "def own(monkeypatch):\n"
        "    monkeypatch.setattr(ap, 'load', lambda: SHIPPED)\n"
        "def test_pin():\n"
        "    assert ap.load().enabled('dev')\n"
        "    assert SHIPPED.environments\n"
        "    found = ap.load()\n"
        "    assert found.enabled('stg') is False\n"
        "    assert json.loads(ap.PATH.read_text())['environments']\n"
        "    approval_gate.run(None)\n"
        "def test_own_policy(monkeypatch):\n"
        "    own(monkeypatch)\n"
        "    approval_gate.run(None)\n"
        "    found = ap.parse({})\n"
        "    assert found.enabled('dev') and ap.load(ap.PATH).rule and SHIPPED.rule\n"
        "def test_patched(monkeypatch):\n"
        "    monkeypatch.setattr(ap, 'load', lambda: None)\n"
        "    approval_gate.run(None)\n"
        "def test_patched_too_late(monkeypatch):\n"
        "    approval_gate.run(None)\n"
        "    own(monkeypatch)\n"
        "    approval_gate.run(None)\n",
        encoding="utf-8",
    )
    (github / "test_approval_policy.py").write_text(
        "from agent_runner.github import approval_policy\n"
        "def test_the_shipped_file_is_in_form_with_one_line_per_switch():\n"
        "    approval_policy.load().enabled('dev')\n"
        "def test_other():\n"
        "    approval_policy.load().environments\n",
        encoding="utf-8",
    )
    reads = "the shipped approval policy's"
    run = f"{reads} switches (approval_gate.run without a policy of its own)"
    assert python_findings(tmp_path) == [
        f"tests/platform/runner/github/test_approval_policy.py:5: {reads} environments",
        f"tests/platform/runner/github/test_pinned_gate.py:8: {reads} enabled",
        f"tests/platform/runner/github/test_pinned_gate.py:9: {reads} environments",
        f"tests/platform/runner/github/test_pinned_gate.py:11: {reads} enabled",
        f"tests/platform/runner/github/test_pinned_gate.py:12: {reads} environments",
        f"tests/platform/runner/github/test_pinned_gate.py:13: {run}",
        f"tests/platform/runner/github/test_pinned_gate.py:23: {run}",
    ]
