"""An organization admin's earlier `GUEST_OPERATOR_ROOT=on` is carried over once (ADR-820, Review 1 of #1966;
`agent_hub.device.decisions.carry_operator_root`): a runner of this release reports it as `runner.alert
guest_operator_root_on`; the push leaves one row of `hub.device_decision_carry` and nothing else (ADR-1191 section 4,
the open call takes no lock of the device or of the audit chain for it), and the job `device.decision_carry` writes
the device override `guest_operator_root` true with an audit row of the device in the organization's audit, only while
the device has no override row of its own; afterwards only the hub decides. The other alerts, a platform device and a
device with an override row are left alone."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from agent_hub.device import decisions
from tests.platform.hub.outbox.support import Outbox

ALERT = {"alert": "guest_operator_root_on", "value": 1}


def _org_device(outbox: Outbox) -> None:
    outbox.desk.execute("UPDATE hub.device SET kind = 'org' WHERE id = %s", outbox.device.id)


def _override(outbox: Outbox) -> list[Any]:
    return [
        row[0]
        for row in outbox.desk.rows(
            "SELECT value FROM hub.device_decision WHERE device_id = %s AND field = 'guest_operator_root'",
            outbox.device.id,
        )
    ]


def _carried(outbox: Outbox) -> list[tuple[Any, ...]]:
    return [
        tuple(row)
        for row in outbox.desk.rows(
            "SELECT actor_kind, actor_id::text, org_id::text, device_id::text, detail FROM hub.audit"
            " WHERE action = 'device.decision' ORDER BY seq"
        )
    ]


def _open(outbox: Outbox) -> int:
    return int(outbox.desk.rows("SELECT count(*) FROM hub.device_decision_carry WHERE decided_at IS NULL")[0][0])


def test_the_earlier_choice_of_an_organizations_device_is_carried_over_once(outbox: Outbox) -> None:
    _org_device(outbox)
    other = outbox.audit(
        1, "runner.alert", {"alert": "config_moved", "value": 2, "names": "GUEST_OPERATOR_ROOT,VM_CPUS"}
    )
    assert {status for _seq, status, _error in outbox.statuses(other)} == {"ok"}
    assert (_override(outbox), _open(outbox)) == ([], 0)  # only the carry alert asks for a carry
    assert {status for _seq, status, _error in outbox.statuses(outbox.audit(2, "runner.alert", ALERT))} == {"ok"}
    # the push wrote the open carry and no decision: the job writes it outside the request
    assert (_override(outbox), _carried(outbox), _open(outbox)) == ([], [], 1)
    device = outbox.device.id
    assert [str(found) for found in decisions.carry_pass(outbox.hub)] == [device]
    assert (_override(outbox), _open(outbox)) == ([True], 0)
    detail = {"field": "guest_operator_root", "scope": "device", "kind": None, "value": True, "value_sha256": None}
    assert _carried(outbox) == [("device", device, outbox.desk.org, device, detail)]
    # an admin withdraws it: the next report (a restart of the daemon) carries nothing over again
    outbox.desk.execute(
        "UPDATE hub.device_decision SET value = NULL WHERE device_id = %s AND field = 'guest_operator_root'", device
    )
    assert {status for _seq, status, _error in outbox.statuses(outbox.audit(3, "runner.alert", ALERT))} == {"ok"}
    assert (decisions.carry_pass(outbox.hub), _open(outbox)) == ([], 0)
    assert _override(outbox) == [None]
    assert len(_carried(outbox)) == 1
    names = outbox.desk.rows("SELECT detail FROM hub.audit WHERE action = 'runner.alert' ORDER BY seq")
    assert names[0][0] == {"alert": "config_moved", "value": 2, "names": "GUEST_OPERATOR_ROOT,VM_CPUS"}


def test_a_device_whose_admin_decided_first_keeps_that_decision(outbox: Outbox) -> None:
    """An override written between the push and the job (an admin's off) wins: the job closes the carry without a
    decision of its own (a platform device: `test_decisions.py`)."""
    _org_device(outbox)
    assert {status for _seq, status, _error in outbox.statuses(outbox.audit(1, "runner.alert", ALERT))} == {"ok"}
    assert _open(outbox) == 1
    with outbox.hub.pool.connection() as connection, connection.transaction():
        device = UUID(outbox.device.id)
        decisions.write(connection, "guest_operator_root", False, now=outbox.hub.clock(), device_id=device)
    assert decisions.carry_pass(outbox.hub) == []
    assert (_override(outbox), _carried(outbox), _open(outbox)) == ([False], [], 0)


def test_an_explicit_off_is_asked_with_its_value(outbox: Outbox) -> None:
    """`runner.alert guest_operator_root_off` (Review 1 of #1966) leaves the carry with the value false; on an
    organization's device it equals the kind default, so the job closes it without a decision (a platform device gets
    the override false: `test_decisions.py`)."""
    _org_device(outbox)
    off = outbox.audit(1, "runner.alert", {"alert": "guest_operator_root_off", "value": 0})
    assert {status for _seq, status, _error in outbox.statuses(off)} == {"ok"}
    rows = outbox.desk.rows("SELECT value FROM hub.device_decision_carry WHERE device_id = %s", outbox.device.id)
    assert [row[0] for row in rows] == [False]
    assert decisions.carry_pass(outbox.hub) == []
    assert (_override(outbox), _carried(outbox), _open(outbox)) == ([], [], 0)


def test_names_outside_their_form_are_refused(outbox: Outbox) -> None:
    bad = outbox.audit(1, "runner.alert", {"alert": "config_moved", "value": 1, "names": "vm cpus"})
    response = outbox.push(bad, extensions={"contract": False})
    assert [result["status"] for result in response.json()["results"]] == ["rejected"]
