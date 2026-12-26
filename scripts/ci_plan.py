"""The outputs of the job `plan` of `.github/workflows/platform-runner.yml`: what this run tests, as `name=value` lines
for `$GITHUB_OUTPUT`.

A pull request (`EVENT=pull_request`) tests what its change touches: `affected_tests.plan` of the files that differ
between the merge base with its target branch (`origin/$BASE_REF`) and the checked-out merge. Every other event (a
manual run, ADR-854) tests everything. `ci_plan.py platform` writes `targets` (space-separated pytest
targets), `shards` and `shard_list` (the matrix: the fewest shards that keep each within
`affected_tests.SHARD_SECONDS` of measured seconds, computed from the committed table on every run, for everything as
for a selection), `cover` (the changed platform modules whose coverage is gated, as `--include` patterns; empty: the
whole gate; `none`: nothing to gate), `guest_linux` (`true`/`false`), and the parts of the job `timing` - `timing_parts`
(the matrix: per part its number and the test files with a test marked `timing` it runs, dealt out by the measured
seconds of `tests/platform/timing_seconds/` within `affected_tests.TIMING_SECONDS`) and `timing_count`, and the
parts of the job `realhub` - `realhub_parts` (per part its number and its test files of `tests/platform/tool/realhub`,
dealt out by the measured seconds of `tests/platform/shard_seconds/` within `affected_tests.REALHUB_SECONDS` for
two workers; the shards leave those files out) and `realhub_count`. On
stderr, in the log of `plan`, it names every test file that runs in pieces of its tests in separate shards because it
alone holds more than `SHARD_SECONDS` (`PYTEST_SHARD_SPLIT`), and a run that needs more than
`affected_tests.MAX_SHARDS` (`affected_tests.budget_notes`). It fails, naming them, when a test file of the run has no
entry in `tests/platform/shard_seconds/` or a file with a test marked `timing` none in `tests/platform/timing_seconds/`
(`affected_tests.unmeasured`). The web client runs by the path filter of `platform-web.yml`.

`STORAGE_COMPARISON` (the input `storage_comparison` of a manual run) names test files, separated by spaces: then
`platform` plans only these, each in two parts, one per storage of the test database (`COMPARED`), and no shard or guest
test. A file with a test marked `timing` has two parts of the job `timing` of its own, which run only its tests with
that mark: its other tests run in no part. The files of `tests/platform/tool/realhub` without such a test together have
two parts of the job `realhub`, and so have all others together (that job runs the command of a shard with as many
workers). It fails for a name that is no test file, and for a value of blanks alone: the workflow takes that for a
comparison (its title, no commit status), so it must not run the whole suite.

`ci_plan.py measured` is the step of `combine` before the coverage report of a pull request: it reads the combined
coverage data (`.coverage`) and fails, naming them, when a changed module of `COVER` (the `cover` output) is not in it.
`coverage report --include` reports only the files its data names, so without this step a changed module the data
does not name would drop out of the gate instead of failing it (and with no such file at all the report would say
"No data to report"). The `source` of `.coveragerc-platform` records the modules no test loaded, at 0 %, only for the
packages the run imported: a package no test of the run imported is absent from the data (coverage warns
`module-not-imported`), as is a file outside a package or data that did not arrive, and this step fails for each of
them. A manual run and a change the selection cannot narrow gate the whole configuration, which this step does not need.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from types import ModuleType
from typing import cast


def _sibling(name: str) -> ModuleType:
    """A script next to this one (`scripts/` is no package and not on mypy's path)."""
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(f"{name}.py"))
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


affected_tests = _sibling("affected_tests")

REPO_ROOT = affected_tests.REPO_ROOT
COMPARED = {"disk": "/mnt/pgdata", "tmpfs": "/dev/shm/pgdata"}
"""The parts of a storage comparison: the directory of the runner that holds the test database's data and write-ahead
log, on the disk every run uses and on the runner's tmpfs."""


def changed_paths(env: Mapping[str, str], root: Path = REPO_ROOT) -> list[str] | None:
    """The files of a pull request's change; None (everything) for any other event or when git cannot tell."""
    if env.get("EVENT") != "pull_request" or not env.get("BASE_REF"):
        return None
    base = f"origin/{env['BASE_REF']}"
    done = subprocess.run(["git", "merge-base", base, "HEAD"], cwd=root, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        return None
    return cast(list[str] | None, affected_tests.changed(done.stdout.strip(), root))


def outputs(plan: Mapping[str, object], full: bool, root: Path = REPO_ROOT) -> dict[str, str]:
    """The outputs of the platform suite (module docstring)."""
    shards = cast(int, plan["shards"])
    existing = [path for path in cast(list[str], plan["cover"]) if (root / path).is_file()]
    cover = "" if full else ",".join(f"*/{path}" for path in existing) or "none"
    timing = affected_tests.timing_parts(root, cast(list[str], plan["targets"]))
    realhub = affected_tests.realhub_parts(root, cast(list[str], plan["targets"]))
    return {
        "targets": " ".join(cast(list[str], plan["targets"])),
        "shards": str(shards),
        "shard_list": json.dumps(list(range(1, shards + 1))),
        "cover": cover,
        "guest_linux": "true" if plan["guest_linux"] else "false",
        "timing_count": str(len(timing)),
        "timing_parts": json.dumps(
            [{"part": index, "targets": " ".join(files)} for index, files in enumerate(timing, 1)],
            separators=(",", ":"),
        ),
        "realhub_count": str(len(realhub)),
        "realhub_parts": json.dumps(
            [{"part": index, "targets": " ".join(files)} for index, files in enumerate(realhub, 1)],
            separators=(",", ":"),
        ),
    }


def comparison(files: Sequence[str], root: Path = REPO_ROOT) -> dict[str, str]:
    """The outputs of a storage comparison of the test files `files` (module docstring)."""
    tests = affected_tests.TESTS
    marked = {f"{tests}/{name}" for name in affected_tests.timing_files(root, list(files))}
    timing = [name for name in files if name in marked]
    others = [name for name in files if name not in timing]
    realhub = [name for name in others if name.startswith(f"{tests}/{affected_tests.SHARD_PLUGIN.REALHUB}")]
    shard = [name for name in others if name not in realhub]

    def parts(groups: Mapping[str, Sequence[str]]) -> list[dict[str, str]]:
        return [
            {"part": f"{group}-{storage}", "targets": " ".join(names), "pgdata": pgdata}
            for group, names in groups.items()
            if names
            for storage, pgdata in COMPARED.items()
        ]

    timing_parts = parts({str(index): [name] for index, name in enumerate(timing, 1)})
    realhub_parts = parts({"realhub": realhub, "shard": shard})
    return {
        "targets": " ".join(files),
        "shards": "0",
        "shard_list": "[]",
        "cover": "",
        "guest_linux": "false",
        "timing_count": str(len(timing_parts)),
        "timing_parts": json.dumps(timing_parts, separators=(",", ":")),
        "realhub_count": str(len(realhub_parts)),
        "realhub_parts": json.dumps(realhub_parts, separators=(",", ":")),
    }


def plan_comparison(given: str, root: Path = REPO_ROOT) -> int:
    """Print the outputs of the storage comparison `given` names; 1 for blanks alone or a name that is no test file."""
    files = list(dict.fromkeys(given.split()))
    if not files:
        sys.stderr.write("the storage comparison names no test file, only blanks; leave it empty for the whole suite\n")
        return 1
    tests = affected_tests.TESTS
    known = {f"{tests}/{name}" for name in affected_tests._test_files(root, [tests])}
    unknown = [name for name in files if name not in known]
    for name in unknown:
        sys.stderr.write(f"{name!r}: no test file of {tests}\n")
    if unknown:
        return 1
    for name, value in comparison(files, root).items():
        print(f"{name}={value}")
    return 0


def unmeasured(cover: str, measured: Iterable[str]) -> list[str]:
    """The changed modules of `cover` (the `--include` patterns `outputs` writes, `*/<path>`) that no file of the
    coverage data `measured` is (module docstring); none for the whole gate (`""`) or nothing to gate (`none`)."""
    if cover in ("", "none"):
        return []
    names = [name.replace("\\", "/") for name in measured]
    wanted = [pattern.removeprefix("*/") for pattern in cover.split(",") if pattern]
    return [path for path in wanted if not any(name == path or name.endswith(f"/{path}") for name in names)]


def measured_files(data_file: Path) -> list[str]:
    """The files the coverage data at `data_file` names; none when there is no such file."""
    from coverage import CoverageData  # noqa: PLC0415 - the jobs `plan` run this script without coverage installed

    data = CoverageData(basename=str(data_file))
    data.read()
    return sorted(data.measured_files())


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None, root: Path = REPO_ROOT) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    env = os.environ if env is None else env
    if args == ["measured"]:
        missing = unmeasured(env.get("COVER", ""), measured_files(root / ".coverage"))
        for path in missing:
            sys.stderr.write(f"changed module without coverage data in this run: {path}\n")
        return 1 if missing else 0
    if args != ["platform"]:
        sys.stderr.write("usage: ci_plan.py platform|measured\n")
        return 2
    if env.get("STORAGE_COMPARISON"):
        return plan_comparison(env["STORAGE_COMPARISON"], root)
    paths = changed_paths(env, root)
    plan = affected_tests.plan(paths, root)
    # no file is dealt out on a guessed figure: a file without measured seconds fails the plan, naming its table
    missing = affected_tests.unmeasured(root, cast(list[str], plan["targets"]))
    for name in missing:
        sys.stderr.write(f"{name}: no measured seconds; add its entry before the plan deals it out\n")
    if missing:
        return 1
    # the whole coverage gate whenever the whole suite runs (a push, or a change the selection cannot narrow)
    full = paths is None or plan["targets"] == [affected_tests.TESTS]
    for name, value in outputs(plan, full, root).items():
        print(f"{name}={value}")
    for note in affected_tests.budget_notes(cast(list[str], plan["targets"]), root):
        sys.stderr.write(f"{note}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
