"""The outputs of a CI workflow's `plan` job (`.github/workflows/platform-runner.yml`, `platform-web.yml`):
what this run tests, as `name=value` lines for `$GITHUB_OUTPUT`.

A pull request (`EVENT=pull_request`) tests what its change touches: `affected_tests.plan` of the files that differ
between the merge base with its target branch (`origin/$BASE_REF`) and the checked-out merge. Every other event (a
push to develop, a manual run) tests everything. One suite per call:

- `platform`: `targets` (space-separated pytest targets), `shards` and `shard_list` (the matrix), `cover` (the changed
  platform modules whose coverage is gated, as `--include` patterns; empty: the whole gate; `none`: nothing to gate)
  and `guest_linux` (`true`/`false`);
- `web`: `run` (`true`/`false`).

`ci_plan.py measured` is the step of `combine` before the coverage report of a pull request: it reads the combined
coverage data (`.coverage`) and fails, naming them, when a changed module of `COVER` (the `cover` output) is not in it.
`coverage report --include` reports only the files its data names, so without this step a changed module the data
does not name would drop out of the gate instead of failing it (and with no such file at all the report would say
"No data to report"). The `source` of `.coveragerc-platform` records the modules no test loaded, at 0 %, only for the
packages the run imported: a package no test of the run imported is absent from the data (coverage warns
`module-not-imported`), as is a file outside a package or data that did not arrive, and this step fails for each of
them. A push and a change the selection cannot narrow gate the whole configuration, which this step does not need.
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


def changed_paths(env: Mapping[str, str], root: Path = REPO_ROOT) -> list[str] | None:
    """The files of a pull request's change; None (everything) for any other event or when git cannot tell."""
    if env.get("EVENT") != "pull_request" or not env.get("BASE_REF"):
        return None
    base = f"origin/{env['BASE_REF']}"
    done = subprocess.run(["git", "merge-base", base, "HEAD"], cwd=root, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        return None
    return cast(list[str] | None, affected_tests.changed(done.stdout.strip(), root))


def outputs(suite: str, plan: Mapping[str, object], full: bool, root: Path = REPO_ROOT) -> dict[str, str]:
    """The outputs of one suite (module docstring)."""
    if suite == "platform":
        shards = cast(int, plan["shards"])
        existing = [path for path in cast(list[str], plan["cover"]) if (root / path).is_file()]
        cover = "" if full else ",".join(f"*/{path}" for path in existing) or "none"
        return {
            "targets": " ".join(cast(list[str], plan["targets"])),
            "shards": str(shards),
            "shard_list": json.dumps(list(range(1, shards + 1))),
            "cover": cover,
            "guest_linux": "true" if plan["guest_linux"] else "false",
        }
    if suite == "web":
        return {"run": "true" if plan["web"] else "false"}
    raise ValueError(f"unknown suite {suite!r}")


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
    if len(args) != 1 or args[0] not in ("platform", "web"):
        sys.stderr.write("usage: ci_plan.py platform|web|measured\n")
        return 2
    paths = changed_paths(env, root)
    plan = affected_tests.plan(paths, root)
    # the whole coverage gate whenever the whole suite runs (a push, or a change the selection cannot narrow)
    full = paths is None or plan["targets"] == [affected_tests.TESTS]
    for name, value in outputs(args[0], plan, full, root).items():
        print(f"{name}={value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
