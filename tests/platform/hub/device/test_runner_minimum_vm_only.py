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
  gates no longer run on a runner;
- while the minimum is below 8 (`runner_version.DECISIONS_VERSION`, ADR-820 WP-00): a platform or kind default of
  `decisions` the migrations store that is not the former runner default, which a runner before 8 keeps.
"""

from __future__ import annotations

from agent_hub.automerge.rules import policy
from agent_hub.device import decisions, runner_version
from agent_hub.sessions import review2
from agent_runner.sync import ws as runner_ws
from tests.platform.hub.conftest import HubDatabase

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


FORMER_DEFAULTS: dict[tuple[str | None, str], object] = {
    (None, "vm_size.cpus"): 4,
    (None, "idle.session_s"): 1800,
    (None, "idle.vm_s"): 1800,
    (None, "idle.workvm_s"): 600,
    (None, "idle.workvm_keep_stopped_s"): 86_400,
    (None, "idle.browser_s"): 600,
    (None, "idle.mac_s"): 3600,
    (None, "idle.mac_lost_s"): 300,
    (None, "queue.workvm_s"): 900,
    (None, "queue.mac_s"): 3600,
    (None, "pool.session"): 1,
    (None, "pool.workvm"): 1,
    (None, "workvm.max_size"): 8,
    (None, "context.interval_s"): 600,
    (None, "context.workspace_mib"): 4096,
    (None, "context.transcript_mib"): 4096,
    (None, "context.wait_s"): 180,
    (None, "log_max_mib"): 256,
    (None, "browser.live_max_kbps"): 3000,
    (None, "browser.search_url"): "",
    ("platform", "guest_operator_root"): True,
    ("org", "guest_operator_root"): False,
}
"""The defaults a runner before `DECISIONS_VERSION` holds in its own code (`agent_runner.config` of `develop` c9625021,
the last before ADR-820 WP-00), by device kind (None: every kind) and leaf: such a runner ignores `decisions` and runs
with these."""


def test_the_defaults_of_decisions_stay_the_former_runner_defaults_below_the_decisions_version(
    migrated_db: HubDatabase,
) -> None:
    """While the hub accepts runners that ignore `decisions` (`MINIMUM` below `DECISIONS_VERSION`, Review 1 of #1966),
    every platform and kind default the migrations store is the former runner default, so a runner of 8 and an older
    one run the same: a default may change only in the release that raises the minimum."""
    if runner_version.MINIMUM >= runner_version.DECISIONS_VERSION:
        return
    assert runner_version.RAISES[runner_version.DECISIONS_VERSION].kind == runner_version.VM
    with migrated_db.connect(migrated_db.owner_role) as connection:
        rows = connection.execute(
            "SELECT device_kind, field, value FROM hub.device_decision WHERE device_id IS NULL"
        ).fetchall()
    stored = {(row[0], row[1]): row[2] for row in rows}
    assert stored == FORMER_DEFAULTS
    # the hub's own copy, which `PUT /v1/platform/decisions` takes as the only allowed default meanwhile
    assert dict(decisions.FORMER_DEFAULTS) == FORMER_DEFAULTS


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
