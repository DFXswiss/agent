"""No test reads the shipped value of a feature switch (CONTRIBUTING.md, "Switching a feature on or off is a one-line
change"): switching a feature on or off in an environment is a change of exactly its line in
`src/agent_hub/features.json`, so no test, fixture or snapshot may depend on that line.

A test reaches the shipped values only through the file: `agent_hub.features.PATH`, `agent_hub.features.load()` without
a path, or the file's name in a string. This guard fails on every such place outside the two that belong to the
mechanism: the form test of the shipped file (`FORM_TEST`, which checks its form, never a value) and the helper that
puts the test file in the shipped file's place (`tests/platform/feature_switches.py`). The test hubs themselves never
read the shipped file (`tests/platform/conftest.py`, `test_feature_file`). It is a net, not a proof: a test that
copied a value without reading the file is the review's to find."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SHIPPED = "features.json"
HELPER = "tests/platform/feature_switches.py"
FORM_TEST = ("tests/platform/hub/core/test_features.py", "test_the_shipped_file_is_in_form_with_one_line_per_switch")
GUARD = "tests/platform/test_feature_switch_pins.py"


def _feature_names(tree: ast.Module) -> set[str]:
    """The names under which a module holds `agent_hub.features`."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "agent_hub":
            names.update(alias.asname or alias.name for alias in node.names if alias.name == "features")
        elif isinstance(node, ast.Import):
            names.update(alias.asname for alias in node.names if alias.name == "agent_hub.features" and alias.asname)
    return names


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
    names = _feature_names(tree)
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
            if any(alias.name in {"PATH", "load"} for alias in node.names):
                found = "imports PATH or load of agent_hub.features"
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in names:
            if node.attr == "PATH":
                found = "features.PATH"
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id in names
            and node.func.attr == "load"
            and not node.args
            and not node.keywords
        ):
            found = "features.load() of the shipped file"
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and f"agent_hub/{SHIPPED}" in node.value:
            found = "the shipped file's name"
        if found is not None:
            yield getattr(node, "lineno", 0), owner.get(node), found


def allowed(relative: str, function: str | None) -> bool:
    return relative in {HELPER, GUARD} or (relative, function) == FORM_TEST


def python_findings(root: Path = REPO) -> list[str]:
    """Every place of a Python test module (`tests/`) that reads the shipped feature file and is not allowed."""
    findings: list[tuple[str, int, str]] = []
    for path in sorted((root / "tests").rglob("*.py")):
        relative = path.relative_to(root).as_posix()
        for line, function, what in readings(path, path.read_text(encoding="utf-8")):
            if not allowed(relative, function):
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
        "def test_pin():\n"
        "    assert features.load().of('stg').on == frozenset()\n"
        "    assert feature_file.PATH.exists()\n"
        "    assert 'src/agent_hub/features.json'\n"
        "    assert features.load(PATH) and features.parse({})\n",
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
    assert python_findings(tmp_path) == [
        "tests/platform/hub/core/test_features.py:5: features.load() of the shipped file",
        "tests/platform/test_pinned.py:3: imports PATH or load of agent_hub.features",
        "tests/platform/test_pinned.py:5: features.load() of the shipped file",
        "tests/platform/test_pinned.py:6: features.PATH",
        "tests/platform/test_pinned.py:7: the shipped file's name",
    ]
    web = tmp_path / "web" / "e2e"
    web.mkdir(parents=True)
    (web / "a.spec.ts").write_text(
        "// the hub's switches (src/agent_hub/features.json)\nconst f = 'src/agent_hub/features.json';\n",
        encoding="utf-8",
    )
    assert web_findings(tmp_path) == ["web/e2e/a.spec.ts:2: the shipped file's name"]
