"""The platform tests a change touches (HOT-43; `make platform-test-affected`, docs/platform/spec/07-testing.md
section 3).

After the base was merged into a pull request's branch, the merge lane runs these tests first and the full suite
(`make platform-ci`) only before the merge into the base: on 2026-12-01 every develop merge into #320 was followed by
the full suite (about 20 minutes), and the base moved again meanwhile.

`affected(paths)` maps changed paths to pytest targets:

- a test file or a file of a test directory (kit, `conftest.py`) -> that directory; a file at the top of
  `tests/platform` -> that file (a deleted one -> nothing);
- `src/<package>/<area>/...` -> the tests of that area (`tests/platform/<part>/<area>`) when they exist, else the tests
  of the package (`PACKAGES`); a module at the top of a package -> the tests of the package;
- `contracts/` -> the contract tests (`CONTRACT_TESTS`); `scripts/<name>.py` -> the tests that name the script;
- documentation, ADRs, the web client and the E2E suite need no platform test of their own here (the top-level
  tests below cover the documents; `make platform-web` covers the web client, and `make platform-test-affected` runs
  the release checks of its build, `make platform-web-check`, whenever `web/` changed);
- anything else (build files, configuration, an unknown package) -> the whole of `tests/platform`.

Beyond its own area, a changed Python module selects every test that uses it, directly or through other modules
(`dependents`, read from the `import` statements of `src/` and `tests/`): a change to `agent_guest.attach` also selects
the runner and hub tests that import it. A changed `conftest.py` or helper module selects the tests below it.

The top-level tests (`tests/platform/test_*.py`: hygiene, documents, coverage configuration, import boundaries) always
belong to the selection: they are fast and check the repository as a whole. Without a `git` checkout or with an
unknown revision the selection is the whole of `tests/platform`.

`python scripts/affected_tests.py [SINCE]` prints the targets, one per line, for the files that differ between `SINCE`
(default `HEAD^1`, the branch before the merge commit at `HEAD`) and `HEAD`.

`python scripts/affected_tests.py --ci BASE` prints, as one JSON object, what a pull request's CI runs (`plan`): the
platform targets and how many shards they need, the changed platform modules whose coverage is gated, whether the
Linux guest tests run, the legacy suite (`all`, its affected test files, or nothing) and whether the web client is
tested. A push to `develop` does not use it: there every suite runs in full.
"""

from __future__ import annotations

import ast
import functools
import json
import math
import subprocess
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
TESTS = "tests/platform"
PACKAGES = {
    "agent_hub": "tests/platform/hub",
    "agent_runner": "tests/platform/runner",
    "agent_guest": "tests/platform/guest",
    "agent_doubles": "tests/platform/doubles",
    "agent_platform": "tests/platform/tool",
}
CONTRACT_TESTS = (
    "tests/platform/contracts",
    "tests/platform/guest/test_contract_version.py",
)
QUIET = ("docs/", "web/", "e2e/", "README.md", "KONZEPT.md", "CHANGELOG.md")
"""Prefixes whose changes need no target of their own (module docstring)."""
SHARDS = 12
"""The shards of the whole platform suite (`.github/workflows/platform-runner.yml`)."""
FILES_PER_SHARD = math.ceil(1100 / SHARDS)
"""About as many test files as one shard of the whole suite has (about 1,100 files in 12 shards)."""
LEGACY_PACKAGES = ("agent_cli", "agent_core")
"""Packages of the legacy suite (`test.yml`): a platform test runs for them only when it uses them (`dependents`)."""
PLATFORM_SOURCES = (
    "src/agent_hub/",
    "src/agent_runner/",
    "src/agent_guest/",
    "src/agent_doubles/",
    "src/agent_platform/",
)
"""The sources of `.coveragerc-platform` that a pull request can change; their coverage is gated per changed file."""
PLATFORM_ONLY = (*PLATFORM_SOURCES, "tests/platform/", "contracts/", "images/", "docs/", "web/", "e2e/", "deploy/")
"""Prefixes outside the legacy suite (`test.yml`): a change only below them runs the legacy tests that use it."""
LEGACY_TESTS = "tests/"
WEB = ("web/", "contracts/", "tests/vectors/", "src/agent_platform/guide.md", ".github/workflows/platform-web.yml")
"""What the web client's tests read (`web/tests`): the client, the contracts, the test vectors and the guide."""
GUEST_LINUX = (
    "src/agent_guest/",
    "images/",
    "tests/platform/guest_linux/",
    ".github/workflows/platform-guest-linux.yml",
)
"""What the Linux guest tests (`platform-guest-linux.yml`) exercise."""


def _area_tests(root: Path, package: str, rest: list[str]) -> str:
    base = PACKAGES[package]
    if len(rest) > 1 and (root / base / rest[0]).is_dir():
        return f"{base}/{rest[0]}"
    return base


def _script_tests(root: Path, name: str) -> list[str]:
    found = sorted(
        str(path.relative_to(root)) for path in (root / TESTS).rglob("test_*.py") if name in path.read_text("utf-8")
    )
    return found or [TESTS]


def _test_targets(root: Path, path: str) -> list[str]:
    directory = path.rpartition("/")[0]
    if directory == TESTS:  # a top-level test: itself, never the whole suite
        return [path] if (root / path).is_file() else []
    return [directory if (root / directory).is_dir() else TESTS]


def target(root: Path, path: str) -> list[str]:
    """The targets of one changed path (module docstring); `[]` for a path that needs none."""
    parts = path.split("/")
    if path.startswith(TESTS + "/"):
        return _test_targets(root, path)
    if parts[0] == "src" and len(parts) > 2 and parts[1] in (*PACKAGES, *LEGACY_PACKAGES):
        # a legacy module: only the platform tests that use it (`dependents`)
        return [_area_tests(root, parts[1], parts[2:])] if parts[1] in PACKAGES else []
    if parts[0] == "contracts":
        return list(CONTRACT_TESTS)
    if parts[0] == "scripts" and len(parts) == 2 and path.endswith(".py"):
        return _script_tests(root, parts[1])
    if path.startswith(QUIET):
        return []
    return [TESTS]


def module_of(path: str) -> str | None:
    """The dotted module of a Python file below `src/` or `tests/`; None for anything else."""
    if not path.endswith(".py"):
        return None
    parts = path[:-3].split("/")
    if parts[0] == "src":
        parts = parts[1:]
    elif parts[0] != "tests":
        return None
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts) or None


def _with_parents(name: str) -> set[str]:
    parts = name.split(".")
    return {".".join(parts[: index + 1]) for index in range(len(parts))}


def imports_of(source: str, module: str, package: bool) -> set[str]:
    """The modules a file imports (with their parent packages, which an import runs too); relative imports resolved
    against `module`; a file that does not parse imports nothing."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()
    anchor = module if package else module.rpartition(".")[0]
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found |= _with_parents(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = anchor.split(".")[: len(anchor.split(".")) - (node.level - 1)] if anchor else []
                name = ".".join([*base, *([node.module] if node.module else [])])
            else:
                name = node.module or ""
            if not name:
                continue
            found |= _with_parents(name)
            found |= {f"{name}.{alias.name}" for alias in node.names if alias.name != "*"}
    return found


@functools.cache
def importers(root: Path) -> dict[str, set[str]]:
    """`module -> the files that import it` over every Python file below `src/` and `tests/`."""
    found: dict[str, set[str]] = {}
    for top in ("src", "tests"):
        for file in sorted((root / top).rglob("*.py")):
            if "node_modules" in file.parts:
                continue
            path = str(file.relative_to(root))
            module = module_of(path)
            if module is None:
                continue
            for name in imports_of(file.read_text("utf-8", "replace"), module, file.name == "__init__.py"):
                found.setdefault(name, set()).add(path)
    return found


def dependents(paths: Iterable[str], root: Path = REPO_ROOT) -> set[str]:
    """Every file below `src/` and `tests/` that imports one of the changed modules of `paths`, directly or through
    other modules (module docstring)."""
    graph = importers(root)
    queue = [module for module in (module_of(path) for path in paths) if module is not None]
    seen = set(queue)
    found: set[str] = set()
    while queue:
        for path in graph.get(queue.pop(), set()):
            if path in found:
                continue
            found.add(path)
            module = module_of(path)
            if module is not None and module not in seen:
                seen.add(module)
                queue.append(module)
    return found


def _dependent_targets(root: Path, path: str) -> list[str]:
    if path.startswith(TESTS + "/"):
        return _test_targets(root, path)
    parts = path.split("/")
    if parts[0] == "src" and len(parts) > 2 and parts[1] in PACKAGES:
        return [_area_tests(root, parts[1], parts[2:])]
    return []


def affected(paths: Iterable[str], root: Path = REPO_ROOT) -> list[str]:
    """The pytest targets of `paths`, without a target inside another, the top-level tests included."""
    paths = list(paths)
    wanted: set[str] = {str(path.relative_to(root)) for path in sorted((root / TESTS).glob("test_*.py"))}
    for path in paths:
        wanted.update(target(root, path))
    for path in dependents(paths, root):
        wanted.update(_dependent_targets(root, path))
    if TESTS in wanted:
        return [TESTS]
    kept = sorted(wanted)
    return [item for item in kept if not any(item != other and item.startswith(other + "/") for other in kept)]


def changed(since: str, root: Path = REPO_ROOT) -> list[str] | None:
    """The paths that differ between `since` and `HEAD`; None without `git` or with an unknown revision."""
    try:
        done = subprocess.run(
            ["git", "diff", "--name-only", since, "HEAD"], cwd=root, capture_output=True, text=True, check=False
        )
    except OSError:
        return None
    if done.returncode != 0:
        return None
    return [line for line in done.stdout.splitlines() if line]


def _count(root: Path, targets: list[str]) -> int:
    files = 0
    for item in targets:
        found = root / item
        files += 1 if found.is_file() else sum(1 for _ in found.rglob("test_*.py"))
    return files


def _legacy_test(path: str) -> bool:
    name = path.rpartition("/")[2]
    return path.startswith(LEGACY_TESTS) and not path.startswith(TESTS + "/") and name.startswith("test_")


def plan(paths: list[str] | None, root: Path = REPO_ROOT) -> dict[str, object]:
    """What a pull request's CI runs (module docstring); everything when the changed paths are unknown."""
    if paths is None:
        return {"targets": [TESTS], "shards": SHARDS, "cover": [], "guest_linux": True, "legacy": "all", "web": True}
    targets = affected(paths, root)
    shards = SHARDS if targets == [TESTS] else min(SHARDS, max(1, math.ceil(_count(root, targets) / FILES_PER_SHARD)))
    cover = sorted(path for path in paths if path.startswith(PLATFORM_SOURCES) and path.endswith(".py"))
    used = dependents(paths, root)
    if any(not path.startswith(PLATFORM_ONLY) for path in paths):
        legacy: object = "all"
    else:
        legacy = sorted(path for path in used if _legacy_test(path))
    guest_linux = targets == [TESTS] or any(path.startswith(GUEST_LINUX) for path in [*paths, *used])
    web = any(path.startswith(WEB) for path in paths)
    return {
        "targets": targets,
        "shards": shards,
        "cover": cover,
        "guest_linux": guest_linux,
        "legacy": legacy,
        "web": web,
    }


def main(argv: Sequence[str] | None = None, root: Path = REPO_ROOT) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["--ci"] and len(args) == 2:
        print(json.dumps(plan(changed(args[1], root), root), separators=(",", ":")))
        return 0
    since = args[0] if args else "HEAD^1"
    paths = changed(since, root)
    print("\n".join([TESTS] if paths is None else affected(paths, root)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
