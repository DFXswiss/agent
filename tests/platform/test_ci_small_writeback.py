"""`scripts/ci_small_writeback.sh`: every hosted job that runs the hub's test database keeps the disk's queue short.

Its effect is measured on GitHub's runners (the figures stand in the script); here are the places that call it and what
it changes."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
OBSERVE = "scripts/ci_postgres_observe.sql"
CALL = "bash scripts/ci_small_writeback.sh"


def jobs() -> dict[str, list[dict[str, Any]]]:
    """The steps of every job whose test database is the hub's: the jobs that let it record its flush times."""
    found = {}
    for path in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        for name, job in (yaml.safe_load(path.read_text(encoding="utf-8")).get("jobs") or {}).items():
            steps = job.get("steps") or []
            if any(OBSERVE in str(step.get("run") or "") for step in steps):
                found[f"{path.name}:{name}"] = steps
    return found


def test_every_job_with_the_hub_test_database_writes_out_early() -> None:
    found = jobs()
    assert {
        "due-tests.yml:due-tests",
        "platform-hub-volume.yml:volume",
        "platform-runner.yml:realhub",
        "platform-runner.yml:runner",
        "platform-runner.yml:timing",
        "platform-web-e2e.yml:shard",
    } <= set(found)
    for name, steps in found.items():
        runs = [str(step.get("run") or "") for step in steps]
        assert runs.count(CALL) == 1, name
        assert "if" not in steps[runs.index(CALL)], name
        assert runs.index(CALL) < next(at for at, run in enumerate(runs) if OBSERVE in run), name


def test_it_changes_the_start_of_the_writing_and_nothing_else(tmp_path: Path) -> None:
    sudo = tmp_path / "sudo"
    sudo.write_text('#!/bin/sh\necho "$@" >> "$CALLS"\n', encoding="utf-8")
    sudo.chmod(0o755)
    env = {"PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "CALLS": str(tmp_path / "calls")}
    subprocess.run(["bash", "scripts/ci_small_writeback.sh"], cwd=ROOT, env=env, check=True)
    assert (tmp_path / "calls").read_text(encoding="utf-8") == "sysctl -w vm.dirty_background_bytes=4194304\n"
