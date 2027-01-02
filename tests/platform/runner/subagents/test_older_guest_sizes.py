"""VM requests without a size and sessions of a guest older than the VM sizes in cores (KONZEPT E-84 point 2, owner
decision of 2026-12-15, ADR-1085 addendum): a refused size reaches an older guest at once as an error code its
contracts know, and a request of any guest that names no size gets the default the hub names in the device state
(`default_cpus`, 1 core); the runner chooses no size itself."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from agent_runner import vm_size
from agent_runner.subagents import guest_features

ROOT = Path(__file__).resolve().parents[4]


def test_an_older_guest_reads_vm_size_invalid_as_params_invalid() -> None:
    """The guest validates its answers against its contracts: one without `ADR-1085-vm-cpus` refused an answer with
    `vm_size_invalid`, so its `workvm.request` stayed `pending` for good."""
    answer = {"operation_id": "o", "status": "rejected", "error": {"code": "vm_size_invalid", "message": "m"}}
    assert guest_features.without_size_codes(answer)["error"] == {"code": "params_invalid", "message": "m"}
    assert guest_features.without_size_codes({"status": "ok"}) == {"status": "ok"}
    assert guest_features.code_for("vm_size_invalid", forks=True, moves=True, sizes=False) == "params_invalid"
    assert guest_features.code_for("vm_size_invalid", forks=True, moves=True) == "vm_size_invalid"
    assert guest_features.size_code(None) is None
    assert guest_features.VM_CPUS.name == "ADR-1085-vm-cpus"
    assert (ROOT / "src/agent_guest/contract_changes/ADR-1085-vm-cpus.json").is_file()


def test_the_operation_answer_of_an_older_guest_names_params_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    everything = [path.stem for path in (ROOT / "src/agent_guest/contract_changes").glob("*.json")]
    changes = {"vm-old": [name for name in everything if name != "ADR-1085-vm-cpus"], "vm-new": everything}

    async def current_guest(_db: Any, vm_id: str | None, version: Any = guest_features.CURRENT) -> bool:
        return vm_id is None or guest_features.supports(("0.32.0", changes[vm_id]), version)

    monkeypatch.setattr(guest_features, "current_guest", current_guest)
    refused = {"operation_id": "o", "status": "rejected", "error": {"code": "vm_size_invalid", "message": "m"}}
    nothing: Any = None
    old = asyncio.run(guest_features.answer_for(nothing, "vm-old", refused))
    assert old["error"] == {"code": "params_invalid", "message": "m"}
    assert asyncio.run(guest_features.answer_for(nothing, "vm-new", refused)) == refused


def test_every_gate_of_an_answer_has_its_older_form() -> None:
    """`answer_for` applies the older form of every gate in one table (`older_forms`), the size codes among them."""
    gates = [feature for feature, _form in guest_features.older_forms()]
    # with OUTDATED, MAC_BOOKING, READABLE, MERGE_REQUESTS, HUB_PULL_STATE, RUN_LIFETIME (#1849) and QUESTION_RULE
    # (#2194), RUN_FILES (#2488), VM_ROOM_WAITING and PUSH_BEFORE (#4172), PUSH_BASE (finding 3 of Review 2 of #4172),
    # TODO_TEXTS (#4476), FORK_NOTICE (#4713), SUBAGENT_START_WAITING (#4719), SUBAGENT_WAITS (#4686),
    # MIRROR_SOURCE (#4717), FORK_OF (HOT-33 addendum of 2026-12-31, point 12), SESSION_MIRROR (#5951)
    assert len(gates) == len(set(map(repr, gates))) == 32
    assert (guest_features.FORK_OF, guest_features.without_fork_of) in guest_features.older_forms()
    assert (
        guest_features.SUBAGENT_START_WAITING,
        guest_features.without_subagent_start,
    ) in guest_features.older_forms()
    assert (guest_features.PUSH_BEFORE, guest_features.without_push_before) in guest_features.older_forms()
    assert (guest_features.PUSH_BASE, guest_features.without_push_base) in guest_features.older_forms()


def test_a_guest_before_the_base_gets_the_push_result_without_it() -> None:
    """Finding 3 of Review 2 of #4172: the push result's `base`, the default branch's head the walk passed over, is left
    out for a guest without `PUSH_BASE`, which knows `before` and `boundaries`; any other result stays as it is."""
    pushed: dict[str, Any] = {
        "branch": "b",
        "sha": "a" * 40,
        "url": "u",
        "before": None,
        "boundaries": [],
        "base": None,
    }
    answer = {"operation_id": "o", "status": "succeeded", "result": pushed}
    assert guest_features.without_push_base(answer)["result"] == {
        key: value for key, value in pushed.items() if key != "base"
    }
    other = {"operation_id": "o", "status": "succeeded", "result": {"base": "x"}}
    assert guest_features.without_push_base(other) == other


def test_a_guest_before_the_head_before_gets_the_push_result_without_it() -> None:
    """ADR-695 addendum of 2026-12-29: the push result's `before` is left out for a guest without `PUSH_BEFORE`; any
    other result stays as it is."""
    pushed: dict[str, Any] = {"branch": "b", "sha": "a" * 40, "url": "u", "commits": [], "before": None}
    answer = {"operation_id": "o", "status": "succeeded", "result": pushed}
    older = guest_features.without_push_before(answer)
    assert older["result"] == {key: value for key, value in pushed.items() if key != "before"}
    rebased = {"operation_id": "o", "status": "succeeded", "result": {"old_sha": "a" * 40, "before": "x"}}
    assert guest_features.without_push_before(rebased) == rebased
    assert (guest_features.VM_CPUS, guest_features.without_size_codes) in guest_features.older_forms()


@pytest.mark.parametrize(
    ("desired", "expected"),
    [
        ({"default_cpus": 1}, 1),
        ({"default_cpus": 16}, 16),
        ({"default_cpus": None}, None),
        ({}, None),  # an older hub
        (None, None),
        ({"default_cpus": 3}, None),  # no size of any class
        ({"default_cpus": True}, None),
        ({"default_cpus": "1"}, None),
    ],
)
def test_the_runner_reads_the_hubs_default_size(desired: Any, expected: int | None) -> None:
    """The device state's `default_cpus`; `test.run`, `workvm.request` and the implicit start apply it through a real
    `WorkVms` (`tests/platform/runner/workvm/test_manager.py`)."""
    assert vm_size.default_cpus(desired) == expected
