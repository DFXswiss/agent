"""Every hosted job that runs the hub's test database keeps the disk's queue short.

Linux keeps written data in memory and writes it out in bursts. A burst fills the queue of the runner's one disk with
about 32 MB, which takes it over 100 ms, and a COMMIT of the test database waits behind it: up to 140 ms on a runner
without any test, up to 252 ms beside the databases the hub tests make. With 4 MiB as the amount that starts the
writing, no COMMIT of 10,618 took over 29.8 ms; without it 14 of 10,444 took over 100 ms (runs 52130668645 and
52143002585, 2026-12-27).

Nothing the database promises changes: fsync, synchronous_commit and every other setting stay as they are, and data
reaches the disk earlier than before, never later.

The command stands in the workflows themselves. These jobs check out the revision they measure, and a script of the
repository would be missing in every revision older than the script."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
DATABASE = "AGENT_HUB_TEST_POSTGRES"
CALL = "sudo sysctl -w vm.dirty_background_bytes=4194304"
"""One command without a file of the checkout, so neither the revision nor the working directory matters."""


def jobs() -> dict[str, list[dict[str, Any]]]:
    """The steps of every job whose environment names the hub's test database."""
    found = {}
    for path in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        for name, job in (yaml.safe_load(path.read_text(encoding="utf-8")).get("jobs") or {}).items():
            if DATABASE in (job.get("env") or {}):
                found[f"{path.name}:{name}"] = job["steps"]
    return found


def uses_the_database(run: str) -> bool:
    return DATABASE in run or "pytest" in run


def test_every_job_with_the_hub_test_database_writes_out_early() -> None:
    found = jobs()
    assert {
        "due-tests.yml:due-tests",
        "platform-guest-linux.yml:linux-root",
        "platform-hub-volume.yml:volume",
        "platform-runner.yml:realhub",
        "platform-runner.yml:runner",
        "platform-runner.yml:timing",
        "platform-web-e2e.yml:shard",
    } <= set(found)
    for name, steps in found.items():
        runs = [str(step.get("run") or "") for step in steps]
        assert runs.count(CALL) == 1, name
        assert set(steps[runs.index(CALL)]) == {"name", "run"}, name
        assert runs.index(CALL) < next(at for at, run in enumerate(runs) if uses_the_database(run)), name
