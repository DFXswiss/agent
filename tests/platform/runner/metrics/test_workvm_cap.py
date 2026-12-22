"""U-RUN-metrics (WORKVM-CAP): the runner cuts its `metrics` items at 1,000 samples and at 256 distinct work VMs
(`agent_runner.metrics.outbox.items_of`), in order, without losing or repeating a sample."""

from __future__ import annotations

from typing import Any

from agent_runner.metrics.outbox import MAX_SAMPLES, WORKVM_CAP, items_of


def workvm(index: int, round_: int) -> dict[str, Any]:
    return {"entity_kind": "workvm", "entity_id": f"wvm-{index:08x}", "ts": str(round_)}


def device(round_: int) -> dict[str, Any]:
    return {"entity_kind": "device", "entity_id": "d", "ts": str(round_)}


def test_items_hold_at_most_the_cap_of_work_vms_and_every_sample_once() -> None:
    held = [sample for round_ in range(6) for sample in [device(round_), *(workvm(i, round_) for i in range(300))]]
    items = items_of(held)
    assert [sample for one in items for sample in one] == held
    for one in items:
        assert len(one) <= MAX_SAMPLES
        assert len({s["entity_id"] for s in one if s["entity_kind"] == "workvm"}) <= WORKVM_CAP
    assert len({s["entity_id"] for s in items[0] if s["entity_kind"] == "workvm"}) == WORKVM_CAP


def test_repeated_work_vms_fill_an_item_up_to_its_samples() -> None:
    held = [workvm(i, round_) for round_ in range(20) for i in range(100)]
    items = items_of(held)
    assert [len(one) for one in items] == [MAX_SAMPLES, MAX_SAMPLES]


def test_no_work_vm_and_an_empty_round() -> None:
    assert items_of([]) == []
    held = [device(round_) for round_ in range(2500)]
    assert [len(one) for one in items_of(held)] == [1000, 1000, 500]
