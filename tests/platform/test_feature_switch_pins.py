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
reading the file is the review's to find."""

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


def allowed(relative: str, function: str | None, what: str = "") -> bool:
    if what.startswith("a hub process"):
        return relative == GUARD or (relative, function) in PROCESS_TESTS
    return relative in {HELPER, GUARD} or (relative, function) == FORM_TEST


def python_findings(root: Path = REPO) -> list[str]:
    """Every place of a Python test module (`tests/`) that reads the shipped feature file and is not allowed."""
    findings: list[tuple[str, int, str]] = []
    for path in sorted((root / "tests").rglob("*.py")):
        relative = path.relative_to(root).as_posix()
        for line, function, what in readings(path, path.read_text(encoding="utf-8")):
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
