"""Checks before anything starts; each failure stops the run with its name.

- `CON-04` (07-testing.md section 4): the contracts version, computed by `scripts/contracts_version.py` of each
  checkout, is the same in the hub and the runner checkout (one repository since INF-06; on a second device the runner
  runs from a copy of the same commit).
- `traceability` (R-P.4): `test_traceability` structure checks (matrix, document mirror, spec tags).
- `ports`: every port of the run is free on its device.
- `vm-budget`: the planned VMs (one per runner when a selected spec needs VMs) fit into the device's VM memory
  budget.
(The VM prefix is checked when the configuration is built.)
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import NamedTuple

from orchestrator import traceability, vms
from orchestrator.config import RunConfig
from orchestrator.node import Node

VERSION_RE = re.compile(r"[0-9a-f]{64}")
"""The output of `scripts/contracts_version.py`: one SHA-256 in lowercase hex."""


@dataclass(frozen=True)
class Problem:
    check: str
    detail: str

    def __str__(self) -> str:
        return f"pre-check {self.check} failed: {self.detail}"


class Checkout(NamedTuple):
    """A checkout of the repository on a device and the Python that runs its scripts."""

    node: Node
    path: str
    python: str


def contracts_version(hub: Checkout, runner: Checkout) -> Problem | None:
    """CON-04: both checkouts carry the same contracts (the version computed in each checkout)."""
    versions = []
    for node, path, python in (hub, runner):
        done = node.run([python, f"{path}/scripts/contracts_version.py", "--root", f"{path}/contracts"])
        value = str(done["stdout"]).strip()
        if done["rc"] != 0 or not VERSION_RE.fullmatch(value):
            reason = f"exit {done['rc']}" if done["rc"] != 0 else "no version in the output"
            return Problem("CON-04", f"{path}: the contracts version cannot be computed ({reason})")
        versions.append(value)
    if versions[0] != versions[1]:
        hub_version, runner_version = versions[0][:12], versions[1][:12]
        return Problem("CON-04", f"the contracts differ (hub checkout {hub_version}, runner checkout {runner_version})")
    return None


def trace(config: RunConfig) -> Problem | None:
    report = traceability.check_suite(config.suite)
    if not report.ok:
        return Problem("traceability", "; ".join(report.problems[:10]))
    return None


def ports(node: Node, numbers: list[int], host: str = "127.0.0.1") -> Problem | None:
    busy = node.busy_ports(numbers, host)
    if busy:
        return Problem("ports", f"{node.name}: ports in use: {', '.join(map(str, busy))}")
    return None


def budget(
    node: Node, config: RunConfig, needs_vm: bool, default: Callable[[Node], int] = vms.default_budget
) -> Problem | None:
    try:
        listed = vms.list_vms(node)
        if listed is None:
            return None if not needs_vm else Problem("vm-budget", f"{node.name}: Lima is not installed")
        limit = config.memory_budget_mib if config.memory_budget_mib is not None else default(node)
        vms.check_budget(listed, config.runners * config.vm_memory_mib if needs_vm else 0, limit)
    except vms.VmError as exc:
        return Problem("vm-budget", f"{node.name}: {exc}")
    return None
