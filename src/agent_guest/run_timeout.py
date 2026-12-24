"""The longest time limit a test run may ask for: `timeout_seconds` of `test.run` (ADR-1849, addendum of 2026-12-24).

The VM of a test run lives at most 90 minutes from its allocation, and its last 60 s are kept for the output and its
last 60 s for its deletion (`agent_hub.sessions.run_lifetime`: 5400 - 60 - 60), so the job of a run never gets more than
`MAX_SECONDS`. A request for more is a promise the platform does not keep: it is refused with `SENTENCE`, never cut
silently. The value is the hub's (`agent_hub.sessions.run_lifetime.TIMEOUT_MAX_SECONDS`), held here so the guest
refuses before it forwards a call (`agent_guest.mcp_tools.request_operation.local_check`) and the runner repeats it with
the same sentence (`agent_runner.operations.checks`); `tests/platform/guest/mcp_tools/test_run_timeout.py` keeps it
equal to the hub's and to `contracts/ops/test.run.params.json`. The same maximum bounds a CI check
(`agent_runner.ci.definition.TIMEOUT_MAX`) and a central build rule (`agent_hub.central.buildrule.TIMEOUT_RANGE`).

An older guest does not know this rule: its contract takes up to 86400, the runner refuses the call with the same code
and sentence, and an older runner, which takes the call, cuts the job to the VM's life (ADR-1849).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

FIELD = "timeout_seconds"
MAX_SECONDS = 5280
"""5400 - 60 - 60: the work time of a test or CI VM (module docstring)."""
CODE = "params_invalid"
POINTER = "/params/timeout_seconds"
SENTENCE = (
    "A test run may ask for at most 5280 seconds (timeout_seconds): its VM lives 90 minutes from its allocation, and"
    " its last 2 minutes are kept for the output and the deletion (ADR-1849)."
)
"""The fixed message of a refused `timeout_seconds` (printable ASCII)."""


def too_long(params: Mapping[str, object]) -> bool:
    """`timeout_seconds` is a whole number above `MAX_SECONDS`; any other form is the schema's to refuse."""
    value = params.get(FIELD)
    return type(value) is int and value > MAX_SECONDS


def operation_error(kind: str, params: Mapping[str, object]) -> dict[str, Any] | None:
    """The error of a `test.run` that asks for more than `MAX_SECONDS`, else None."""
    if kind != "test.run" or not too_long(params):
        return None
    return {"code": CODE, "message": SENTENCE, "pointers": [POINTER]}
