"""The hub's Review 2 model of each base, as the device state names it (ADR-1882; rule E-76, ADR-820).

`review2_models` of `GET /v1/device/state`: per base of the approval policy that names a preferred Review 2 model, the
model the hub decided Review 2 must name now (`agent_hub.automerge.rules.policy.Policy.decisions`: the preferred model
while the release's acceptance artifact names its program accepted, else the base's `review2_model`). The device's
gates take it (`agent_runner.github.review2_decision`) and decide nothing of their own. A policy that does not load
names nothing, and the device then refuses every merge into such a base (`review_unreadable`), as it would without a
decision. The decision is a fact of the hub's release, the same for every device and every request: no statement runs.
"""

from __future__ import annotations

from agent_hub.automerge.rules import policy

FIELD = "review2_models"


def models() -> dict[str, str]:
    """`review2_models` of the device state (module docstring)."""
    try:
        return policy.load().decisions()
    except ValueError:
        return {}
