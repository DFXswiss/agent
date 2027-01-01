"""U-HUB-outbox-unlogged (ADR-3022, `agent_hub.outbox.process` rule 3a): work VMs are not logged, and a read of a
session is audited as `read.session.<tool>` alone. A runner still pushes `platform.read`, one from before the rule
also `workvm.run` and `workvm.state`; the hub acknowledges them and keeps nothing but the receipt."""

from __future__ import annotations

import pytest

from agent_hub.outbox.process import UNLOGGED_KINDS
from tests.platform.hub.events.support import Json
from tests.platform.hub.outbox.support import Outbox
from tests.platform.hub.outbox.test_heads_last import Runs, runs

__all__ = ["runs"]
KINDS = sorted(UNLOGGED_KINDS)
AUDITED = ("event.append", "event.append_batch", "outbox.rejected")


def _event(outbox: Outbox, session: str, kind: str) -> Json:
    ref = "tasks.list" if kind == "platform.read" else ""
    return outbox.scene.session_event(outbox.device, session, kind, ref=ref)


def _stored(outbox: Outbox) -> list[tuple[str, int]]:
    rows = outbox.desk.rows("SELECT kind, scope_seq FROM hub.event WHERE scope_id = %s ORDER BY 2", outbox.desk.wg)
    return [(str(kind), int(seq)) for kind, seq in rows]


def _audited(outbox: Outbox) -> int:
    """The audit rows an event leaves when it is stored or refused."""
    return int(outbox.desk.rows("SELECT count(*) FROM hub.audit WHERE action = ANY(%s)", list(AUDITED))[0][0])


def test_the_kinds_are_those_of_a_work_vm_and_the_reads() -> None:
    assert KINDS == ["platform.read", "workvm.run", "workvm.state"]


@pytest.mark.parametrize("kind", KINDS)
def test_an_unlogged_event_is_acknowledged_and_leaves_only_its_receipt(outbox: Outbox, kind: str) -> None:
    session = outbox.session()[1]
    before, audited = _stored(outbox), _audited(outbox)
    pushed = outbox.event(1, _event(outbox, session, kind))
    assert outbox.statuses(pushed) == [(1, "ok", None)]
    assert _stored(outbox) == before
    assert _audited(outbox) == audited
    assert outbox.receipts() == [(1, "event", "ok", None)]
    assert outbox.statuses(pushed) == [(1, "replayed", None)]
    changed = outbox.event(1, _event(outbox, session, kind))
    assert outbox.push(changed).json() == {"error": "origin_seq_conflict"}


def test_the_events_around_an_unlogged_one_are_stored_without_a_gap(outbox: Outbox, runs: Runs) -> None:
    """The kinds take no seq of the scope, and the push still takes its scope heads last (rule 2a)."""
    session = outbox.session()[1]
    items = [
        outbox.output(1, session),
        outbox.event(2, _event(outbox, session, "workvm.run")),
        outbox.event(3, _event(outbox, session, "workvm.state")),
        outbox.usage(4, session),
        outbox.output(5, session),
    ]
    assert outbox.statuses(*items) == [(seq, "ok", None) for seq in range(1, 6)]
    assert runs.last == [True]
    assert _stored(outbox) == [("session.output", 1), ("session.output", 2)]
    assert outbox.position() == 5


def test_an_unlogged_event_ends_no_part_of_a_push(outbox: Outbox, runs: Runs) -> None:
    """It takes no scope head, so it may stand between items that wait for the audit lock (rule 2)."""
    session = outbox.session()[1]
    alert = {"alert": "vm_budget_exceeded", "value": 2}
    items = [
        outbox.audit(1, "runner.alert", alert, target_kind="device"),
        outbox.event(2, _event(outbox, session, "workvm.run")),
        outbox.audit(3, "runner.alert", alert, target_kind="device"),
    ]
    assert outbox.statuses(*items) == [(seq, "ok", None) for seq in range(1, 4)]
    assert runs.last == [True]
    assert _stored(outbox) == []


def test_an_unlogged_event_is_never_refused_for_its_content(outbox: Outbox) -> None:
    """It is not checked: an event the store would refuse (a session of nobody, a broken signature) is acknowledged as
    well, so no old runner is held up or audited for a record nobody keeps."""
    session = outbox.session()[1]
    broken = _event(outbox, session, "workvm.run")
    broken["sig"] = broken["sig"][:-4] + "AAAA"
    assert outbox.statuses(outbox.event(1, broken)) == [(1, "ok", None)]
    assert outbox.rejected_audit() == []
