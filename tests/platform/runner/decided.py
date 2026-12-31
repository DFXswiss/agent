"""The hub's decisions a test device runs with (ADR-820, work package WP-00; `agent_runner.decisions`).

`PLATFORM` are the values the hub's seed sends a platform device of class M6 (migration
`20261221211500_device_decision`, `tests/platform/hub/device/test_decisions.py`); every test of the platform suites
starts with them held (`tests/platform/conftest.py`), as a device that received its first device state. `install`
holds other values for one test (`decided.install({"idle.session_s": 60})`), `install(None)` none at all.
"""

from __future__ import annotations

from collections.abc import Mapping

from agent_runner import decisions, vm_size

PLATFORM: Mapping[str, object] = {
    "vm_size.cpus": 4,
    "vm_size.memory_mib": vm_size.memory_mib(4, vm_size.DEFAULT_CLASS),
    "vm_size.disk_gib": vm_size.disk_gib(4, vm_size.DEFAULT_CLASS),
    "idle.session_s": 1800,
    "idle.vm_s": 1800,
    "idle.workvm_s": 600,
    "idle.workvm_keep_stopped_s": 86_400,
    "idle.browser_s": 600,
    "idle.mac_s": 3600,
    "idle.mac_lost_s": 300,
    "queue.workvm_s": 900,
    "queue.mac_s": 3600,
    "pool.session": 1,
    "pool.workvm": 1,
    "workvm.max_size": 8,
    "workvm.max_size_by_person": False,
    "context.interval_s": 600,
    "context.workspace_mib": 4096,
    "context.transcript_mib": 4096,
    "context.wait_s": 180,
    "log_max_mib": 256,
    "browser.live_max_kbps": 3000,
    "browser.search_url": "",
    "guest_operator_root": True,
    "default_models.opus": "claude-opus-5-6",
    "default_models.sonnet": "claude-sonnet-5-5",
    "model_guest_changes": {
        "claude-opus-5-6": "CLI-355-default-models",
        "claude-sonnet-5-6": "CLI-355-default-models",
    },
    "vm_held_warn_s": 86_400,
}
"""The decisions of a platform device of class M6 with the hub's seeded defaults, the first program's default models
of the example catalog (`first_program_defaults`, decisions/CLI-355.md decision 9) and the guest changes its models
need (`requires_guest_change`, the amendment of decision 9 of 2026-12-23)."""


def wired(leaves: Mapping[str, object] = PLATFORM) -> dict[str, object]:
    """The device state's section `decisions` of `leaves` (dotted names, grouped as the hub sends them): what a test's
    desired state names so that the reconcile step `decisions` keeps them held instead of installing none."""
    out: dict[str, object] = {}
    for name, value in leaves.items():
        group, _, key = name.partition(".")
        if key:
            found = out.setdefault(group, {})
            assert isinstance(found, dict)
            found[key] = value
        else:
            out[group] = value
    return out


def install(changes: Mapping[str, object] | None = None, *, base: Mapping[str, object] | None = PLATFORM) -> None:
    """Hold `base` with `changes` (dotted names, each a leaf of `agent_runner.decisions.LEAVES`); `base` None and no
    changes: no decisions at all."""
    if base is None and changes is None:
        decisions.install(None)
        return
    found = {**(base or {}), **(changes or {})}
    unknown = sorted(name for name in found if name not in decisions.LEAVES)
    assert not unknown, f"no decision: {unknown}"
    decisions.install(found)
