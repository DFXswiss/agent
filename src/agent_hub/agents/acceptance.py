"""The acceptance of the further agent programs as the hub reads it (ADR-1882 section 2; ADR-021, ADR-1027).

Every pinned version of a further agent program passes its own run of the attack suite before a device announces it
(ADR-1027, amendment of 2026-12-14, point 5.1). The release records the result in `images/atk-gate.json`, changed only
by the acceptance run of exactly that pinned binary, and a device announces the program only from it
(`agent_runner.vm.golden.gate_passed`, `agent_runner.sync.ws.attested_runtimes`).

The hub neither imports `agent_runner` nor ships `images/`, so the release carries the verdict to it as a generated
artifact: `acceptance.json` next to this module, written by `scripts/acceptance_record.py` from
`images/atk-gate.json` and `images/versions.json` with the device's own `golden.gate_passed` - the programs whose gate
record passed for exactly their pins (`accepted`). Nobody edits it:
`tests/platform/hub/agents/test_acceptance_record.py` fails while it differs from what the script writes for the tree,
so an acceptance run that changes the record regenerates it in the same change.

`accepted` is the fact of the release from which the hub decides the Review 2 model of a base with a preferred model
(`agent_hub.automerge.rules.policy.decide`) and admits a review subagent of that program
(`agent_hub.agents.review_child`), together with the second condition of ADR-1932 section 2 (as amended on 2026-12-22):
every device the hub gives gate work takes the decision (`policy.gates_take_decision`, the one condition
`policy.in_effect`). A missing or
malformed artifact accepts nothing (fail closed).
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

SCHEMA = "acceptance/v1"
PATH = Path(__file__).with_name("acceptance.json")


@cache
def programs(path: Path = PATH) -> frozenset[str]:
    """The agent programs the release's acceptance artifact names accepted; none when it does not read or is out of
    form (read once per process: the artifact is part of the release)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return frozenset()
    found = data.get("accepted") if isinstance(data, dict) and data.get("schema") == SCHEMA else None
    if not isinstance(found, list) or not all(isinstance(item, str) for item in found):
        return frozenset()
    return frozenset(found)


def accepted(program: str) -> bool:
    """Whether the release accepted `program` (module docstring)."""
    return program in programs()
