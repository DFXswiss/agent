"""The fast consistency tests of the light check `platform-pr-check` (CONTRIBUTING.md "Heavy test suites").

    python3 -I scripts/light_consistency.py platform|web|ui|launcher
    python3 -I scripts/light_consistency.py platform guards|1/2|2/2

A consistency test checks files of the repository - closed lists, contracts, ADR anchors, documentation, hygiene, pins -
alone, together with the code they describe or through a double on the loopback interface, and needs no PostgreSQL,
browser, Docker or internet, so it runs in seconds. The heavy suites never run in the CI (ADR-4554), which only checks
their rows (ADR-2559); the parts of `platform-pr-check.yml`, whose job `check` is the required check of every pull
request, run every test of `tests/platform/light-consistency.json` with this script before a merge into develop, each
part on a runner of its own (ADR-1998, amendment on runners of their own).

- `platform`: the listed pytest paths or node IDs of `tests/platform`, with the configuration of the suite
  (`tests/platform/pytest.ini`) and four workers; run it in a checkout without `web/node_modules`, since the hygiene
  scan walks `web/` and skips `node_modules` only after reading its tree (no part that runs these tests runs
  `npm ci`; the part `web` runs it in its own checkout).
- `platform guards`, `platform 1/2` and `platform 2/2`: the same run in three pieces, each in a job of its own, so that
  no job comes near its time limit (ADR-1998, amendment of 2027-01-02). `guards` runs the guards below and the tests
  that read develop's history (`HISTORY_TESTS`), which the guard of the runner raises fetches; the other two share the
  rest of the list by file and by measured seconds (`dealt`). The three together run exactly what `platform` runs.
- `web`: the listed Vitest files of `web/tests` in the project `node` (no jsdom), after `npm ci` in `web/`.
- `ui`: both selected jsdom tests; a dispatch on a feature branch runs them only when the branch changed `web/`
  against develop or the comparison fails, every other run runs both (`ui_tests`). The part `web` runs `web` and
  `ui` in the merge queue and on a dispatch whose branch changes what the web checks read (ADR-2546); a push runs
  neither (ADR-1998). The heavy run `web/unit test coverage` runs every Vitest file, and the release into main
  needs its fresh row (ADR-2559).
- `launcher`: the one guard of `tests/platform/launcher` that reads the launcher's build (`LAUNCHER_GUARD`), alone.
  The heavy run `web/static checks of the end-to-end tests` runs it right after `make launcher-check`
  wrote that build; no light job builds the launcher (ADR-1998, amendment on runners of their own), so the parts that
  run `platform` skip that guard in their tests (`LAUNCHER_CHECK=skipped`) and wait for no build.

Every listed file must exist (a renamed test would otherwise drop out of the run unnoticed); the exit code is the one of
the test run, 2 for a missing file, a wrong argument or an unfit environment. `tests/platform/test_light_consistency.py`
keeps the list, this script and the workflow in step.

The job runs `platform` in a git checkout, after `pip install -e ".[platform,platform-test]"` of that checkout into the
Python whose `bin` is first in `PATH` (actions/setup-python). A run elsewhere - an agent's test VM, a laptop - needs the
same, or some tests fail for the setup alone (`unfit`): `test_hygiene` and `release/test_components` read
`git ls-files`, `release/test_components` resolves the platform modules inside this checkout's `src`, and
`test_skeleton` runs the console scripts through `PATH`. So `platform` first checks these three and, when one differs,
names it with its remedy and ends with 2 before any test runs; it changes no test and skips none.

Before its tests `platform`, and in the jobs its piece `guards`, runs the guard of the runner raises,
`scripts/runner_raises.py` (`raise_guard`, ADR-1299 amendment of 2026-12-22): only in GitHub Actions (`GITHUB_ACTIONS`
"true") with `--fetch`, which fetches develop's history without file contents into the job's shallow checkout, so every
pull request and release head is checked; elsewhere it checks the clone as it is and fetches nothing. Its findings fail
the run.

After that guard `platform` runs `scripts/response_times_touched.py` and `scripts/due_tests.py check` (`touched_guard`)
against the same history: an endpoint the change touches and did not measure again fails the run. A heavy test run it
touches that is not renewed or did not pass fails it on develop, staging and main alone; on a pull request the check
`heavy test rows` judges it, which is no light check (ADR-3478). Neither starts a test or a hub.
`scripts/inventory_additions.py` runs with them: an existing entry of the hub call inventory the change makes longer
fails the run (ADR-3427). So does `scripts/page_times.py --touched`: a change of the held pages or of the list of the
page times fails the run while a row of that list is due or over its bound and not ignored (ADR-3753).
`scripts/ci_workflow_table.py check` fails the run for an error of the CI workflow table and a limit of it the change
itself brings; what develop already has is an open defect it names (ADR-3816).
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import sysconfig
import tomllib
from functools import cache
from importlib.util import find_spec
from pathlib import Path
from types import ModuleType
from typing import cast

ROOT = Path(__file__).resolve().parents[1]
LIST = ROOT / "tests" / "platform" / "light-consistency.json"
SCHEMA = "light-consistency/v1"
SUITES = ("platform", "web")
WEB = ROOT / "web"
PYTEST_WORKERS = "4"
GUARDS = "guards"
"""The piece of `platform` that runs the guards and `HISTORY_TESTS`: a step of the job `platform` of platform-pr-check,
whose two lists read the history these guards fetch."""
PIECES = ("1/2", "2/2")
"""The pieces of `platform` that share the other listed tests (`dealt`), each a job of platform-pr-check."""
HISTORY_TESTS = ("tests/platform/test_runner_raises_guard.py",)
"""The listed tests that read develop's history of this checkout. The jobs of `PIECES` check out one commit and fetch
nothing, so these run with the guards, which fetch it; in GitHub Actions the test fails where the history is missing."""
UI_TESTS = ("tests/ui/open-pulls.test.tsx", "tests/ui/release-keys.test.tsx")
"""A fixed pair. Both tests import the shared router and harness, so any web change can affect either one."""
RAISE_GUARD = ("scripts/runner_raises.py",)
"""The guard of the runner raises that `platform` runs before its tests (`raise_guard`); in GitHub Actions with
`--fetch`, never on a laptop or in a work VM, whose clone it would turn into a partial one."""
TOUCHED_GUARDS = {
    "endpoints": ("scripts/response_times_touched.py",),
    "heavy test runs": ("scripts/due_tests.py", "check"),
    "inventory entries": ("scripts/inventory_additions.py",),
    "page times": ("scripts/page_times.py", "--touched"),
    "CI workflow table": ("scripts/ci_workflow_table.py", "check", "--base", "origin/develop"),
}
"""The checks of what the change touches that `platform` runs after it (`touched_guard`)."""
PUSHED = frozenset({"refs/heads/develop", "refs/heads/staging", "refs/heads/main"})
"""The branches whose light checks also run the guard of the heavy test runs."""
LAUNCHER_GUARD = (
    "tests/platform/launcher/test_no_directory_lookup.py::test_the_built_binary_imports_no_directory_function"
)
"""The one guard that reads the launcher's build. `launcher` runs it alone, right after `make launcher-check` wrote
the build (the heavy run
`web/static checks of the end-to-end tests`); the light jobs skip it in their tests (`LAUNCHER_CHECK`)."""
LAUNCHER_SKIP = "LAUNCHER_CHECK"
"""The variable by which the job tells its platform tests to skip that guard; `launcher` runs the guard without it."""
INSTALL = 'python3 -m pip install -e ".[platform,platform-test,login]"'
"""The install step of the parts of platform-pr-check (`tests/platform/test_light_consistency.py` keeps both equal);
`login`, since the part `platform` also runs the static checks, whose mypy checks the tests of the login automation
(ADR-2775)."""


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


def scripts_dir() -> Path:
    """Where `pip install` of this interpreter puts the console scripts (`bin` of its virtual environment)."""
    return Path(sysconfig.get_path("scripts"))


def unfit(root: Path) -> list[str]:
    """How the environment of a `platform` run differs from the job's where tests fail for that alone, each with its
    remedy; empty when it does not (module docstring). A platform package that is not importable at all is left to the
    tests, whose ImportError names it."""
    problems: list[str] = []
    try:
        (root / ".git").stat()
    except FileNotFoundError:
        problems.append(
            f"{root} is no git checkout (the tests read `git ls-files`): run in a git clone of the head; in a test"
            " VM of `test.run` a `git clone` of the `github.bundle`, not the workspace's checkout without `.git`"
        )
    src = (root / "src").resolve()
    for package in sorted(path.parent.name for path in (root / "src").glob("*/__init__.py")):
        spec = find_spec(package)
        if spec is None or spec.origin is None:
            continue
        origin = Path(spec.origin).resolve()
        if not origin.is_relative_to(src):
            problems.append(f"{package} imports from {origin}, not from {src}: {INSTALL} in this checkout")
    scripts = scripts_dir()
    names = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["scripts"]
    for name in sorted(names):
        script = scripts / name
        try:
            script.stat()
        except FileNotFoundError:
            continue
        found = shutil.which(name)
        if found is None or Path(found).resolve() != script.resolve():
            problems.append(
                f"PATH finds {found or 'no'} {name}, not {script} of this interpreter: put {scripts} first in PATH"
                " (activate its virtual environment)"
            )
    return problems


def _shards() -> ModuleType:
    """`scripts/pytest_shard.py` as a module (`scripts/` is no package and not on mypy's path)."""
    spec = importlib.util.spec_from_file_location(
        "light_consistency_pytest_shard", Path(__file__).with_name("pytest_shard.py")
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@cache
def _shard_seconds(table: Path) -> dict[str, float]:
    """The measured seconds per test file of the shard table `table`, a folder of many files that one run reads once."""
    return cast(dict[str, float], _shards().load_seconds(table))


def dealt(tests: list[str], piece: str) -> list[str]:
    """The tests of `tests` that `piece` of `platform` runs, in their order: `HISTORY_TESTS` for `GUARDS`, and for each
    of `PIECES` its share of the rest. A file goes whole to one piece, the longest first and each to the piece with the
    fewest measured seconds so far, as the shards of a suite are dealt out (`assign` of scripts/pytest_shard.py); it
    reads nothing but the list and the committed table, so every job computes the same pieces."""
    if piece == GUARDS:
        return [test for test in tests if file_of(test) in HISTORY_TESTS]
    rest = [test for test in tests if file_of(test) not in HISTORY_TESTS]
    seconds = {f"tests/platform/{name}": took for name, took in _shard_seconds(LIST.parent / "shard_seconds").items()}
    shards = _shards().assign([file_of(test) for test in rest], len(PIECES), seconds)
    return [test for test in rest if shards[file_of(test)] == PIECES.index(piece) + 1]


def command(suite: str, tests: list[str]) -> list[str]:
    """The command that runs exactly `tests` of `suite`."""
    if suite == "platform":
        # Start the longest files on separate workers. The default node-count batches left the slow
        # repository scans near the end of the run (49.7 s for the last progress line of 50542480146).
        # Use the existing shard measurements only for ordering. Keep every path and node ID intact.
        seconds = _shard_seconds(LIST.parent / "shard_seconds")
        ordered = sorted(tests, key=lambda test: -seconds[file_of(test).removeprefix("tests/platform/")])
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
            # No listed test times a statement of a hub, for which tests/platform/heap.py collects the whole heap before
            # every test: 48 s of worker time over the 24,377 tests of the list. Without it tests/platform/conftest.py
            # freezes the heap once, after the collection of the tests
            "-p",
            "no:heap",
            "-n",
            PYTEST_WORKERS,
            "--dist=loadfile",
            "--no-loadscope-reorder",
            "-q",
            "--durations=10",
            *ordered,
        ]
    return ["npx", "--no-install", "vitest", "run", "--project", "node", *tests]


def ui_tests() -> list[str]:
    """A dispatch on a feature branch compares snapshots, so a change on an earlier commit is included too.

    A push, a combined release, or any uncertainty runs both files. The check never waits on a newer base.
    """
    ref = os.environ.get("GITHUB_REF", "")
    if (
        os.environ.get("GITHUB_EVENT_NAME") != "workflow_dispatch"
        or not ref.startswith("refs/heads/")
        or ref in {"refs/heads/develop", "refs/heads/staging", "refs/heads/main"}
    ):
        return list(UI_TESTS)
    try:
        subprocess.run(
            ["git", "fetch", "--quiet", "--no-tags", "--depth=1", "origin", "refs/heads/develop"],
            cwd=ROOT,
            check=True,
            timeout=15,
        )
        diff = subprocess.check_output(
            ["git", "diff", "--no-renames", "--name-only", "-z", "FETCH_HEAD", "HEAD", "--", "web/"],
            cwd=ROOT,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return list(UI_TESTS)
    return list(UI_TESTS) if diff else []


def run_ui() -> int:
    tests = ui_tests()
    if not tests:
        print("No change to the selected UI screens.")
        return 0
    for test in tests:
        if not (WEB / test).is_file():
            print(f"Missing UI check: {test}", file=sys.stderr)
            return 2
    run = ["npx", "--no-install", "vitest", "run", "--project", "ui", *tests]
    return subprocess.run(run, cwd=WEB, check=False).returncode


def run_launcher() -> int:
    """Runs the guard of the launcher's build (`LAUNCHER_GUARD`) in this checkout, in one process and without the
    variable that skips it; a guard that does not exist any more fails the run (pytest finds no such test)."""
    run = [
        sys.executable,
        "-m",
        "pytest",
        "-c",
        "tests/platform/pytest.ini",
        "--confcutdir=tests/platform",
        "--import-mode=importlib",
        "-p",
        "no:cacheprovider",
        "-q",
        LAUNCHER_GUARD,
    ]
    env = {name: value for name, value in os.environ.items() if name != LAUNCHER_SKIP}
    print("+ " + " ".join(run), flush=True)
    return subprocess.run(run, cwd=ROOT, env=env, check=False).returncode


def main(argv: list[str]) -> int:
    if argv == ["ui"]:
        return run_ui()
    if argv == ["launcher"]:
        return run_launcher()
    piece = argv[1] if len(argv) == 2 and argv[0] == "platform" else ""
    if argv[:1] not in [[suite] for suite in SUITES] or (argv[1:] and piece not in (GUARDS, *PIECES)):
        print(f"usage: light_consistency.py {'|'.join(SUITES)}|ui|launcher", file=sys.stderr)
        print(f"       light_consistency.py platform {'|'.join((GUARDS, *PIECES))}", file=sys.stderr)
        return 2
    suite = argv[0]
    tests = listed()[suite]
    absent = missing(suite, tests)
    if absent:
        for test in absent:
            print(f"{LIST.relative_to(ROOT)}: {suite}: {test} does not exist", file=sys.stderr)
        return 2
    problems = unfit(ROOT) if suite == "platform" else []
    if problems:
        print("the environment differs from the job `check` of platform-pr-check.yml:", file=sys.stderr)
        for problem in problems:
            print(f"- {problem}", file=sys.stderr)
        return 2
    guards = suite == "platform" and piece not in PIECES
    guarded = (raise_guard(), *map(touched_guard, TOUCHED_GUARDS)) if guards else ()
    run = command(suite, dealt(tests, piece) if piece else tests)
    print("+ " + " ".join(run), flush=True)
    return subprocess.run(run, cwd=base(suite), check=False).returncode or next((code for code in guarded if code), 0)


def raise_guard() -> int:
    """The runner raises against the base and develop's history (`scripts/runner_raises.py`, ADR-1299 amendment of
    2026-12-22). In GitHub Actions it fetches develop's history first (`--fetch`): the checkout of the job is shallow;
    elsewhere it checks the clone as it is and fetches nothing. Its findings and a malformed raise (exit 1) fail the run
    everywhere; a run outside GitHub Actions without git history (exit 2) says so and goes on with the tests, while in
    the job that is a failure too."""
    actions = os.environ.get("GITHUB_ACTIONS") == "true"
    done = subprocess.run(
        [sys.executable, "-I", *RAISE_GUARD, *(["--fetch"] if actions else [])], cwd=ROOT, check=False
    )
    if done.returncode == 2 and not actions:
        print("runner raises not checked: no git history of origin/develop here", file=sys.stderr)
        return 0
    return done.returncode


def touched_guard(what: str) -> int:
    """What this change touches, each measured or run again (`TOUCHED_GUARDS`). It reads the history `raise_guard`
    fetched. Without that history (exit 2) a run outside GitHub Actions goes on, as there. A merge queue tests one
    squashed commit, which no longer shows the rows the branch entered nor where the branch began, so the inventory
    entries are judged on the head of the pull request only. The rows of the heavy test runs are judged here on develop,
    staging and main alone (`PUSHED`): a heavy run starts only after fully green light checks, so no light check of a
    pull request asks for its row; the check `heavy test rows` does (`scripts/list_checks.py --rows`, ADR-3478)."""
    if what == "heavy test runs" and os.environ.get("GITHUB_REF") not in PUSHED:
        print(f"touched {what}: no light check; the check `heavy test rows` of the pull request judges their rows")
        return 0
    if what == "inventory entries" and os.environ.get("GITHUB_EVENT_NAME") == "merge_group":
        print(f"touched {what}: judged on the head of the pull request")
        return 0
    done = subprocess.run([sys.executable, *TOUCHED_GUARDS[what]], cwd=ROOT, check=False)
    if done.returncode == 2 and os.environ.get("GITHUB_ACTIONS") != "true":
        print(f"touched {what} not checked: no git history of origin/develop here", file=sys.stderr)
        return 0
    return done.returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
