"""U-HUB-device: the hub's minimum runner version rises for VM operation only (owner, 2026-12-21; rule E-78, ADR-538,
ADR-820; `agent_hub.device.runner_version`, "The minimum rises for VM operation only").

The owner's words: „sowas hat nichts auf einem runner software verloren, runner sind lim vm runner, sie lassen eine lim
vm laufen“. A business rule must never need a runner release: ADR-1882 raised the minimum to 7 for `review2_models`, the
hub went live before the runners, and no new session of the DFX organization started.

What fails here:

- a runner version without its reason in `RAISES`, or a reason of an unknown kind;
- a `MINIMUM` whose reason is not of the kind `VM` - a hub change that needs a runner change for anything but running,
  stopping, sizing or connecting Lima VMs;
- while the minimum is below 7: a Review 2 decision of the hub that a runner of version 6, whose GitHub gates take the
  base's `review2_model` themselves, would not take - the preferred model of a base can only take effect once those
  gates no longer run on a runner.
"""

from __future__ import annotations

from agent_hub.automerge.rules import policy
from agent_hub.device import runner_version
from agent_hub.sessions import review2
from agent_runner.sync import ws as runner_ws

KINDS = frozenset({runner_version.VM, runner_version.RULE})
REVIEW2_DEVICE_VERSION = 7
"""The runner version from which a device's GitHub gates take the hub's `review2_models` (ADR-1882)."""


def test_every_runner_version_names_its_reason_and_kind() -> None:
    """Every runner version above 1 up to the one this release ships has an entry, with a decision record, a kind of
    `KINDS` and a sentence: no version rises without saying why, and whether it is VM operation."""
    assert set(runner_version.RAISES) == set(range(2, runner_ws.RUNNER_VERSION + 1))
    for version, found in runner_version.RAISES.items():
        assert found.kind in KINDS, version
        assert found.adr.startswith("ADR-"), version
        assert found.reason.strip(), version


def test_the_minimum_rises_for_vm_operation_only() -> None:
    """The version the hub expects is one whose reason is VM operation: a version of the kind `RULE` is never the one
    the hub expects (a business rule never makes a device outdated)."""
    assert runner_version.MINIMUM <= runner_ws.RUNNER_VERSION
    assert runner_version.RAISES[runner_version.MINIMUM].kind == runner_version.VM


def test_the_review2_model_rule_is_recorded_as_a_rule() -> None:
    """The incident's version is recorded as a business rule, so it can never be the minimum again."""
    assert runner_version.RAISES[REVIEW2_DEVICE_VERSION].kind == runner_version.RULE


def test_a_runner_below_the_review2_version_decides_what_the_hub_decides() -> None:
    """While the hub accepts runners that ignore `review2_models`, the hub's decision of every base is the base's own
    `review2_model`, which such a runner takes itself: the hub and every accepted runner require the same Review 2
    model. A preferred model takes effect only once the GitHub gates no longer run on a runner."""
    if runner_version.MINIMUM >= REVIEW2_DEVICE_VERSION:
        return
    shipped = policy.load()
    decided = review2.models()
    for name, base in shipped.rule.bases.items():
        if base.review2_preferred is None:
            continue
        assert decided.get(name) == base.review2_model, (name, decided.get(name), base.review2_model)
