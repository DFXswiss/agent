"""U-HUB-outbox: the signal `device.reachable` (`agent_hub.outbox.handlers_metrics.turned`, ADR-4753): the newest sample
of a device that changes whether it is reachable is announced after the commit of its push, once; a sample that repeats
it, an older one and one of another entity announce nothing."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub import signals
from agent_hub.outbox.handlers_metrics import REACHABLE
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.outbox.support import Outbox, item, sample


@pytest.fixture
def told(outbox: Outbox, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The devices the signal named, with what the hub had stored by then."""
    found: list[str] = []
    emit = signals.emit

    def record(name: str, **ids: Any) -> int:
        if name == REACHABLE:
            stored = outbox.desk.rows(
                "SELECT count(*) FROM hub.metric_sample WHERE entity_id = %s", str(ids["device_id"])
            )
            assert stored[0][0] > 0  # after the commit
            found.append(str(ids["device_id"]))
        return emit(name, **ids)

    monkeypatch.setattr(signals, "emit", record)
    return found


def push(outbox: Outbox, seq: int, *samples: tuple[float, bool], device: Actor | None = None) -> None:
    """One `metrics` item with a sample of the device per (seconds from now, reachable)."""
    outbox.hub.clock.advance(5)
    entity = (device or outbox.device).id
    body = {"samples": [sample("device", entity, outbox.now(at), reachable=there) for at, there in samples]}
    assert outbox.statuses(item(seq, "metrics", body), device=device) == [(seq, "ok", None)]


def test_a_changed_reachability_is_announced_once(outbox: Outbox, told: list[str]) -> None:
    device = outbox.device.id
    push(outbox, 1, (0, True))
    assert told == []  # the first sample says what held without one
    push(outbox, 2, (0, False))
    assert told == [device]
    push(outbox, 3, (0, False))
    push(outbox, 4, (-60, True))  # older than the newest one
    assert told == [device]
    push(outbox, 5, (0, True), (-1, False))  # the newest of the item counts
    assert told == [device, device]
    push(outbox, 6, (-1, False), (0, True))
    assert told == [device, device]


def test_a_first_sample_that_is_not_reachable_is_announced(outbox: Outbox, told: list[str]) -> None:
    other = outbox.scene.other_device
    push(outbox, 1, (0, False), device=other)
    assert told == [other.id]


def test_a_sample_of_another_entity_announces_nothing(outbox: Outbox, told: list[str]) -> None:
    _task, session = outbox.session()
    body = {"samples": [sample("session", session, outbox.now(), reachable=False)]}
    assert outbox.statuses(item(1, "metrics", body)) == [(1, "ok", None)]
    assert told == []
