"""An organization admin's earlier `GUEST_OPERATOR_ROOT=on` is carried over once (ADR-820, Review 1 of #1966;
`agent_hub.device.decisions.carry_operator_root`): a runner of this release reports it as `runner.alert
guest_operator_root_on`, and the hub writes the device override `guest_operator_root` true with an audit row of the
device in the organization's audit, only while the device has no override row of its own; afterwards only the hub
decides. The other alerts, a platform device and a device with an override row are left alone."""

from __future__ import annotations

from typing import Any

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


def test_the_earlier_choice_of_an_organizations_device_is_carried_over_once(outbox: Outbox) -> None:
    _org_device(outbox)
    other = outbox.audit(
        1, "runner.alert", {"alert": "config_moved", "value": 2, "names": "GUEST_OPERATOR_ROOT,VM_CPUS"}
    )
    assert {status for _seq, status, _error in outbox.statuses(other)} == {"ok"}
    assert _override(outbox) == []  # only the carry alert writes a decision
    assert {status for _seq, status, _error in outbox.statuses(outbox.audit(2, "runner.alert", ALERT))} == {"ok"}
    assert _override(outbox) == [True]
    device = outbox.device.id
    detail = {"field": "guest_operator_root", "scope": "device", "kind": None, "value": True, "value_sha256": None}
    assert _carried(outbox) == [("device", device, outbox.desk.org, device, detail)]
    # an admin withdraws it: the next report (a restart of the daemon) carries nothing over again
    outbox.desk.execute(
        "UPDATE hub.device_decision SET value = NULL WHERE device_id = %s AND field = 'guest_operator_root'", device
    )
    assert {status for _seq, status, _error in outbox.statuses(outbox.audit(3, "runner.alert", ALERT))} == {"ok"}
    assert _override(outbox) == [None]
    assert len(_carried(outbox)) == 1
    names = outbox.desk.rows("SELECT detail FROM hub.audit WHERE action = 'runner.alert' ORDER BY seq")
    assert names[0][0] == {"alert": "config_moved", "value": 2, "names": "GUEST_OPERATOR_ROOT,VM_CPUS"}


def test_names_outside_their_form_are_refused(outbox: Outbox) -> None:
    bad = outbox.audit(1, "runner.alert", {"alert": "config_moved", "value": 1, "names": "vm cpus"})
    response = outbox.push(bad, extensions={"contract": False})
    assert [result["status"] for result in response.json()["results"]] == ["rejected"]
