"""The outputs of a CI workflow's `plan` job (`.github/workflows/platform-runner.yml`, `platform-web.yml`):
what this run tests, as `name=value` lines for `$GITHUB_OUTPUT`.

A pull request (`EVENT=pull_request`) tests what its change touches: `affected_tests.plan` of the files that differ
between the merge base with its target branch (`origin/$BASE_REF`) and the checked-out merge. Every other event (a
push to develop, a manual run) tests everything. One suite per call:

- `platform`: `targets` (space-separated pytest targets), `shards` and `shard_list` (the matrix), `cover` (the changed
  platform modules whose coverage is gated, as `--include` patterns; empty: the whole gate; `none`: nothing to gate)
  and `guest_linux` (`true`/`false`);
- `web`: `run` (`true`/`false`).
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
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


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None, root: Path = REPO_ROOT) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1 or args[0] not in ("platform", "web"):
        sys.stderr.write("usage: ci_plan.py platform|web\n")
        return 2
    paths = changed_paths(os.environ if env is None else env, root)
    plan = affected_tests.plan(paths, root)
    # the whole coverage gate whenever the whole suite runs (a push, or a change the selection cannot narrow)
    full = paths is None or plan["targets"] == [affected_tests.TESTS]
    for name, value in outputs(args[0], plan, full, root).items():
        print(f"{name}={value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
