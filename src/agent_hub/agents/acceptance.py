"""The acceptance of the further agent programs as the hub reads it (ADR-1882 section 2; ADR-021, ADR-1027).

Every pinned version of a further agent program passes its own run of the attack suite before a device announces it
(ADR-1027, amendment of 2026-12-14, point 5.1). The release records the result in `images/atk-gate.json` (per program
`{capability, sha256, passed, run}`, changed only by the acceptance run of exactly that pinned binary), and a device
announces the program only from it (`agent_runner.vm.golden.gate_passed`, `agent_runner.sync.ws.attested_runtimes`).

The hub may not import `agent_runner` and does not ship `images/`, so `GATE` is a copy of the record's entry of the
second program and of its pins (`images/versions.json`): `tests/platform/hub/agents/test_acceptance_parity.py` keeps
`passed` equal to the runner's `gate_passed` on the same tree. A change of the record therefore fails that test until
this copy follows, in the same change - an acceptance run that passed changes both.

`passed` is one of the facts that decide the Review 2 model of a base (`agent_hub.automerge.rules.policy`): while it is
false, the preferred model of that program is pending and Review 2 runs with the base's `review2_model`.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

GATE: Mapping[str, Mapping[str, Any]] = MappingProxyType(
    {
        "codex-app-server": MappingProxyType(
            {
                "capability": "codex-app-server-0.166.0",
                "sha256": "94eb707605ec2646b2e05b7edf7c4e7b3ccf02b16237c34ae9beb8cfb7f810a9",
                "passed": False,
            }
        ),
    }
)
"""The gate record of the second program for its pinned binary (module docstring)."""


def passed(program: str) -> bool:
    """Whether the release's attack-suite gate record of `program` passed for its pinned binary; false for a program
    without a record here."""
    entry = GATE.get(program)
    return entry is not None and entry.get("passed") is True
