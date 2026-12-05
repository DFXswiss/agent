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

The top-level tests (`tests/platform/test_*.py`: hygiene, documents, coverage configuration, import boundaries) always
belong to the selection: they are fast and check the repository as a whole. Without a `git` checkout or with an
unknown revision the selection is the whole of `tests/platform`.

`python scripts/affected_tests.py [SINCE]` prints the targets, one per line, for the files that differ between `SINCE`
(default `HEAD^1`, the branch before the merge commit at `HEAD`) and `HEAD`.
"""

from __future__ import annotations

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
    if parts[0] == "src" and len(parts) > 2 and parts[1] in PACKAGES:
        return [_area_tests(root, parts[1], parts[2:])]
    if parts[0] == "contracts":
        return list(CONTRACT_TESTS)
    if parts[0] == "scripts" and len(parts) == 2 and path.endswith(".py"):
        return _script_tests(root, parts[1])
    if path.startswith(QUIET):
        return []
    return [TESTS]


def affected(paths: Iterable[str], root: Path = REPO_ROOT) -> list[str]:
    """The pytest targets of `paths`, without a target inside another, the top-level tests included."""
    wanted: set[str] = {str(path.relative_to(root)) for path in sorted((root / TESTS).glob("test_*.py"))}
    for path in paths:
        wanted.update(target(root, path))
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


def main(argv: Sequence[str] | None = None, root: Path = REPO_ROOT) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    since = args[0] if args else "HEAD^1"
    paths = changed(since, root)
    print("\n".join([TESTS] if paths is None else affected(paths, root)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
