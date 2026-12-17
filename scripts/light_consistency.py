"""The fast consistency tests of the light check `platform-pr-check` (CONTRIBUTING.md "Heavy test suites").

    python3 -I scripts/light_consistency.py platform|web

A consistency test checks files of the repository - closed lists, contracts, ADR anchors, documentation, hygiene, pins -
alone, together with the code they describe or through a double on the loopback interface, and needs no PostgreSQL,
browser, Docker or internet, so it runs in seconds. The heavy suites
(`platform-runner`, `platform-web`) start by hand only (on the newest staging head the release gate starts them,
ADR-1065 section 8); the job `check` of `platform-pr-check.yml`, the required check
of every pull request, runs every test of `tests/platform/light-consistency.json` with this script before a merge into
develop.

- `platform`: the listed pytest paths or node IDs of `tests/platform`, with the configuration of the suite
  (`tests/platform/pytest.ini`) and four workers; run it before `npm ci` of the web client, since the hygiene scan walks
  `web/` and skips `node_modules` only after reading its tree.
- `web`: the listed Vitest files of `web/tests` in the project `node` (no jsdom), after `npm ci` in `web/`.

Every listed file must exist (a renamed test would otherwise drop out of the run unnoticed); the exit code is the one of
the test run, 2 for a missing file or a wrong argument. `tests/platform/test_light_consistency.py` keeps the list, this
script and the workflow in step.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIST = ROOT / "tests" / "platform" / "light-consistency.json"
SCHEMA = "light-consistency/v1"
SUITES = ("platform", "web")
WEB = ROOT / "web"
PYTEST_WORKERS = "4"


def listed() -> dict[str, list[str]]:
    """The tests of each suite as `tests/platform/light-consistency.json` lists them."""
    data = json.loads(LIST.read_text(encoding="utf-8"))
    if data.get("schema") != SCHEMA:
        raise ValueError(f"{LIST.relative_to(ROOT)}: schema {data.get('schema')!r} is not {SCHEMA!r}")
    found: dict[str, list[str]] = {}
    for suite in SUITES:
        tests = data.get(suite)
        if not isinstance(tests, list) or not tests or not all(isinstance(test, str) and test for test in tests):
            raise ValueError(f"{LIST.relative_to(ROOT)}: {suite} is no non-empty list of test names")
        found[suite] = tests
    return found


def base(suite: str) -> Path:
    """The directory the paths of `suite` are relative to, and the working directory of its run."""
    return ROOT if suite == "platform" else WEB


def file_of(test: str) -> str:
    """The file of a listed test: a path, or the path part of a pytest node ID (`file::test`)."""
    return test.split("::", 1)[0]


def missing(suite: str, tests: list[str]) -> list[str]:
    """The listed tests of `suite` whose file does not exist."""
    return [test for test in tests if not (base(suite) / file_of(test)).is_file()]


def command(suite: str, tests: list[str]) -> list[str]:
    """The command that runs exactly `tests` of `suite`."""
    if suite == "platform":
        return [
            sys.executable,
            "-m",
            "pytest",
            "-c",
            "tests/platform/pytest.ini",
            "--confcutdir=tests/platform",
            "--import-mode=importlib",
            "-p",
            "no:cacheprovider",
            "-n",
            PYTEST_WORKERS,
            "-q",
            "--durations=10",
            *tests,
        ]
    return ["npx", "--no-install", "vitest", "run", "--project", "node", *tests]


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] not in SUITES:
        print(f"usage: light_consistency.py {'|'.join(SUITES)}", file=sys.stderr)
        return 2
    suite = argv[0]
    tests = listed()[suite]
    absent = missing(suite, tests)
    if absent:
        for test in absent:
            print(f"{LIST.relative_to(ROOT)}: {suite}: {test} does not exist", file=sys.stderr)
        return 2
    run = command(suite, tests)
    print("+ " + " ".join(run), flush=True)
    return subprocess.run(run, cwd=base(suite), check=False).returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
