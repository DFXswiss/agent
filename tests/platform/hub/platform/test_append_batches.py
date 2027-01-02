"""A batch of `POST /v1/platform/log` as a whole (ADR-1191): its statements do not grow with its entries, its first
entry that fails decides the refusal, each entry is judged on top of the ones before it, and its projections are those
of the same entries appended one by one and of a rebuild."""

from __future__ import annotations

import logging
import re
import secrets
from collections.abc import Callable
from typing import Any

import pytest

from agent_hub.crypto import invite as invite_codes
from agent_hub.crypto.encoding import b64u_encode
from agent_hub.device.features import LOG_POLICY
from agent_hub.http import timing
from agent_hub.log.platform import CERTIFIED, PlatformState, verify_platform_log
from agent_hub.platform import projection, rules
from agent_hub.platform.projections import rebuild
from tests.platform.hub.conftest import HubHarness, uuid7
from tests.platform.hub.platform.conftest import (
    CAPACITY,
    FORMER_CAPACITY,
    Enrolled,
    Platform,
    new_org,
    new_user,
    orchestrators,
    released,
)

Body = dict[str, object]
SWITCH = "open_platform_access"


def code() -> invite_codes.InviteSecrets:
    return invite_codes.invite_secrets(invite_codes.generate_code())


def invitation(plat: Platform, found: invite_codes.InviteSecrets, kind: str = "device_invite") -> Body:
    return plat.body(kind, invite_id=found.invite_id, pk_inv=found.pk_inv, expires=plat.expires())


def certified(plat: Platform, device: Enrolled) -> Body:
    return plat.body("device_certify", **device.certify_fields())


def ended(plat: Platform, device: Enrolled) -> Body:
    return plat.body("device_decertify", device=device.device_id)


def switched(plat: Platform, on: bool, name: str = SWITCH) -> Body:
    return plat.body("platform_policy", name=name, on=on)


def accepted(plat: Platform, *bodies: Body) -> None:
    response = plat.post(plat.chain(*bodies))
    assert response.status_code == 200, response.text


def refused(plat: Platform, *bodies: Body) -> tuple[int, str, Any]:
    """The refusal of the batch, of which nothing is stored."""
    stored = len(plat.entries)
    response = plat.post(plat.chain(*bodies))
    assert plat.query("SELECT count(*) FROM hub.platform_entry") == [(stored,)]
    answer = response.json()
    return response.status_code, answer["error"], answer.get("detail")


def invited(plat: Platform, count: int) -> list[Body]:
    return [invitation(plat, code(), "user_invite") for _ in range(count)]


def granted(plat: Platform, count: int) -> list[Body]:
    return [plat.body("role_grant", subject=str(new_user(plat.hub)), role="inviter") for _ in range(count)]


def opened(plat: Platform, count: int) -> list[Body]:
    return [plat.body("org_platform_access", org=new_org(plat.hub), granted=False) for _ in range(count)]


def enrolled(plat: Platform, count: int) -> list[Body]:
    return [certified(plat, plat.enroll()) for _ in range(count)]


def finished(plat: Platform, count: int) -> list[Body]:
    devices = [plat.enroll() for _ in range(count)]
    accepted(plat, *(certified(plat, device) for device in devices))
    return [ended(plat, device) for device in devices]


def supported(plat: Platform, count: int) -> list[Body]:
    """As many people join support as further organizations have a release."""
    users = [str(new_user(plat.hub)) for _ in range(count)]
    pub = {name: b64u_encode(secrets.token_bytes(32)) for name in ("kem", "sig")}
    accepted(plat, *(plat.body("user_certify", user=user, pub=pub) for user in users))
    released(plat.hub, [new_org(plat.hub) for _ in users])
    return [plat.body("role_grant", subject=user, role="support") for user in users]


def orchestrated(plat: Platform, count: int) -> list[Body]:
    """Each device that ends runs an orchestrator."""
    bodies = finished(plat, count)
    orchestrators(plat.hub, [new_org(plat.hub) for _ in bodies], [str(body["device"]) for body in bodies])
    return bodies


@pytest.mark.parametrize("batch", [invited, granted, opened, enrolled, finished, supported, orchestrated])
def test_the_statements_of_a_batch_do_not_grow_with_its_entries(
    plat: Platform, caplog: pytest.LogCaptureFixture, batch: Callable[[Platform, int], list[Body]]
) -> None:
    """Counted by the hub itself for the request (`agent_hub.http.timing`), so nothing that runs after the answer.
    Nor do they grow with the support releases or with the orchestrators the batch ends."""
    plat.init()
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    took = []
    for count in (1, 2, 12):
        bodies = batch(plat, count)
        caplog.clear()
        accepted(plat, *bodies)
        took += re.findall(r"hub\.request method=POST route=/v1/platform/log .* statements=(\d+)", caplog.text)
    assert len(took) == 3
    assert len(set(took)) == 1, took
    assert plat.query("SELECT count(*) FROM hub.agent WHERE state <> 'revoked'") == [(0,)]


def test_the_first_entry_that_fails_decides_the_refusal(plat: Platform, hub: HubHarness) -> None:
    """A rule of the hub and the verification of the log: whichever entry comes first."""
    plat.init()
    late = plat.body("user_invite", invite_id=code().invite_id, pk_inv=code().pk_inv, expires=plat.expires(-1))
    unheld = plat.body("role_revoke", subject=str(new_user(hub)), role="inviter")
    good = invitation(plat, code())
    expired = {"pointers": ["/entries/1/body/expires"]}
    assert refused(plat, good, late, unheld) == (400, "request_invalid", expired)
    assert refused(plat, good, unheld, late) == (400, "log_rights", {"pointers": ["/entries/1"]})


@pytest.mark.parametrize(("name", "other"), [("enroll_sig", "inv_sig"), ("inv_sig", "enroll_sig")])
def test_both_signatures_of_an_enrollment_are_checked_whatever_is_stored(plat: Platform, name: str, other: str) -> None:
    """The certification decides by its own signatures, and the stored log verifies as a whole."""
    device = plat.enroll(store=False)
    changed: Body = {name: device.request[other]}
    plat.store_enrollment(device, request={**device.request, **changed})
    wrong = {"pointers": ["/entries/0"]}
    assert refused(plat, {**certified(plat, device), **changed}) == (400, "log_accept", wrong)
    accepted(plat, certified(plat, device))
    root = b64u_encode(plat.root.public_key().public_bytes_raw())
    assert verify_platform_log(plat.entries, root).state.status(device.device_id) == CERTIFIED


def test_a_batch_holds_a_bounded_number_of_certifications(plat: Platform, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only entries `device_certify` count, and the first one too many is named; an entry of no form is none."""
    monkeypatch.setattr(rules, "MAX_CERTIFICATIONS", 2)
    bodies = enrolled(plat, 3)
    other = invitation(plat, code())
    assert refused(plat, bodies[0], other, *bodies[1:]) == (400, "request_invalid", {"pointers": ["/entries/3"]})
    accepted(plat, bodies[0], other, bodies[1])
    accepted(plat, bodies[2])
    rules.check_size(["text", {"body": "text"}, {"body": {"type": "device_invite"}}])


def test_a_device_certified_in_the_batch_holds_back_what_it_cannot_read(plat: Platform) -> None:
    """A device the hub first knows by its certification has announced no feature: an entry behind it in the batch waits
    for it as long as it is active."""
    found = code()
    device = plat.enroll(found, store=False, capacity=FORMER_CAPACITY)
    plat.init()
    first = invitation(plat, found)
    held = (409, "peer_outdated", {"devices": [device.device_id]})
    assert refused(plat, first, certified(plat, device), switched(plat, True)) == held
    accepted(plat, switched(plat, False), first, certified(plat, device), ended(plat, device), switched(plat, True))
    assert plat.query("SELECT state FROM hub.device") == [("decertified",)]


def test_a_retired_device_holds_nothing_back_and_stays_removed(plat: Platform, hub: HubHarness) -> None:
    device = plat.enroll()
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "UPDATE hub.device SET features = '{}', state = 'removed', retired_at = %s, retired_by = %s,"
            " retire_reason = 'broken' WHERE id = %s",
            (hub.clock(), uuid7(), device.device_id),
        )
    accepted(plat, certified(plat, device), switched(plat, True), ended(plat, device))
    assert plat.query("SELECT state, certified_seq FROM hub.device") == [("removed", None)]


def state(hub: HubHarness) -> dict[str, list[tuple[Any, ...]]]:
    queries = {
        "roles": "SELECT user_id, role, granted_seq, revoked_seq FROM hub.platform_role ORDER BY user_id, role",
        "orgs": "SELECT id, platform_access, platform_access_grant FROM hub.org ORDER BY id",
        "policies": 'SELECT name, "on", seq FROM hub.platform_policy ORDER BY name',
        "devices": "SELECT id, state, certified_seq, kem_pub, sig_pub, capacity, updated_at FROM hub.device"
        " ORDER BY id",
        "principals": "SELECT id, kind FROM hub.principal ORDER BY id",
        "invites": "SELECT id, scope, kind, created_at, expires_at, pk_inv, used_at, used_by FROM hub.invite"
        " ORDER BY id",
        "enrollments": "SELECT invite_id, certified_at FROM hub.device_enrollment ORDER BY invite_id",
    }
    with hub.pool.connection() as connection:
        return {name: list(connection.execute(sql).fetchall()) for name, sql in queries.items()}


def test_a_batch_projects_as_its_entries_one_by_one_and_as_a_rebuild(plat: Platform, hub: HubHarness) -> None:
    """Several entries about the same device, role, organization and switch in one batch: the last one counts."""
    first = plat.enroll(capacity=FORMER_CAPACITY)
    again = plat.enroll(device_id=first.device_id, capacity=FORMER_CAPACITY)
    other = plat.enroll()
    with hub.pool.connection() as connection:
        connection.execute("UPDATE hub.device SET features = features || %s::text[]", ([LOG_POLICY],))
    fresh_code, before = code(), len(plat.entries)
    fresh = plat.enroll(fresh_code, store=False, capacity=CAPACITY)
    orgs = [new_org(hub), new_org(hub), new_org(hub, private=True), new_org(hub)]
    kept, gone = str(new_user(hub)), str(new_user(hub))

    def role(kind: str, user: str) -> Body:
        return plat.body(kind, subject=user, role="inviter")

    def access(org: str, given: bool) -> Body:
        return plat.body("org_platform_access", org=org, granted=given)

    accepted(plat, role("role_grant", gone))
    hub.clock.advance(30)
    bodies = [
        certified(plat, first),
        ended(plat, first),
        certified(plat, again),
        certified(plat, other),
        ended(plat, other),
        role("role_grant", kept),
        role("role_revoke", kept),
        role("role_grant", kept),
        role("role_revoke", gone),
        access(orgs[0], True),
        access(orgs[0], False),
        switched(plat, True),
        access(orgs[1], True),
        access(orgs[2], False),
        switched(plat, True, "open_platform_invites"),
        switched(plat, False),
        switched(plat, True),
        invitation(plat, fresh_code),
        *invited(plat, 2),
        certified(plat, fresh),
    ]
    accepted(plat, *bodies)
    batch = state(hub)
    by_id = {str(row[0]): (row[1], row[2], bytes(row[4])) for row in batch["devices"]}
    start = before + 1
    assert by_id[first.device_id] == ("active", start + 2, again.sig.public_key().public_bytes_raw())
    assert by_id[other.device_id][:2] == ("decertified", start + 3)
    assert by_id[fresh.device_id][:2] == ("active", start + len(bodies) - 1)
    assert {str(row[0]): row[2:] for row in batch["roles"]} == {
        kept: (start + 7, None),
        gone: (before, start + 8),
    }
    assert {str(row[0]): row[1:] for row in batch["orgs"]} == {
        orgs[0]: (False, False),
        orgs[1]: (True, True),
        orgs[2]: (True, False),
        orgs[3]: (True, None),
    }

    def forget() -> None:
        with hub.pool.connection() as connection, connection.transaction():
            connection.execute("DELETE FROM hub.platform_role")
            connection.execute("DELETE FROM hub.platform_policy")
            connection.execute("UPDATE hub.org SET platform_access = private, platform_access_grant = NULL")
            connection.execute("UPDATE hub.device_enrollment SET certified_at = NULL")
            connection.execute("DELETE FROM hub.invite")
            connection.execute("DELETE FROM hub.device WHERE id = %s", (fresh.device_id,))
            connection.execute("DELETE FROM hub.principal WHERE id = %s", (fresh.device_id,))
            connection.execute("UPDATE hub.device SET state = 'pending_certification', certified_seq = NULL")
        assert state(hub) != batch

    forget()
    received = plat.query("SELECT seq, received_at FROM hub.platform_entry ORDER BY seq")
    with hub.pool.connection() as connection, connection.transaction():
        for (seq, at), entry in zip(received, plat.entries, strict=True):
            body = entry["body"]
            assert isinstance(body, dict)
            projection.project(connection, [(seq, body)], at)
    assert state(hub) == batch
    forget()
    with hub.pool.connection() as connection, connection.transaction():
        assert rebuild(connection) == len(plat.entries)
    assert state(hub) == batch


def decided(org: str, given: bool) -> Body:
    return {"type": "org_platform_access", "org": org, "granted": given}


def policy(on: bool, name: str = SWITCH) -> Body:
    return {"type": "platform_policy", "name": name, "on": on}


@pytest.mark.parametrize(
    ("on", "grants", "bodies", "expected"),
    [
        (True, {}, [{"type": "role_grant"}], (set(), False)),
        (True, {}, [policy(False), policy(True)], (set(), True)),
        (True, {}, [decided("o", True)], (set(), False)),
        (True, {"o": True}, [decided("o", False), decided("o", True)], ({"o"}, False)),
        (True, {"o": False}, [policy(True, "other"), decided("o", True)], ({"o"}, False)),
        (True, {}, [policy(False), decided("o", True), policy(True)], ({"o"}, True)),
        (False, {}, [decided("o", True)], (set(), True)),
        (False, {}, [policy(True), decided("o", False)], ({"o"}, False)),
        (None, {}, [decided("o", False)], ({"o"}, True)),
    ],
)
def test_the_orgs_without_access_at_any_entry_of_a_batch(
    on: bool | None, grants: dict[str, bool], bodies: list[Body], expected: tuple[set[str], bool]
) -> None:
    before = None if on is None else PlatformState("root", 5, "head", org_access=grants, policies={SWITCH: on})
    assert projection.without_access(before, bodies) == expected


def test_access_lost_and_given_back_in_one_batch_owes_the_rotation(plat: Platform, hub: HubHarness) -> None:
    """A device that joined by itself was excluded in between: what it could read is rotated, as after two appends.
    An organization that named no loss, and one whose device an admin assigned, owe nothing."""
    device = plat.enroll()
    plat.certify(device)
    lost, kept, private = new_org(hub), new_org(hub), new_org(hub, private=True)
    accepted(plat, *(plat.body("org_platform_access", org=org, granted=True) for org in (lost, kept)))
    wgs = {org: str(uuid7()) for org in (lost, kept, private)}
    with hub.pool.connection() as connection, connection.transaction():
        for org, wg in wgs.items():
            connection.execute(
                "INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, true, 1)", (wg, org)
            )
            connection.execute(
                "INSERT INTO hub.wg_device (wg_id, device_id, assigned_seq) VALUES (%s, %s, 2)", (wg, device.device_id)
            )
            connection.execute(
                "INSERT INTO hub.org_device (org_id, device_id, assigned_seq) VALUES (%s, %s, 1)",
                (org, device.device_id),
            )
            connection.execute(
                "INSERT INTO hub.membership_entry (org_id, seq, entry_text, entry_hash, type, by_id, subject_id,"
                " received_at) VALUES (%s, 1, '{}', %s, 'device_assign_org', %s, %s, %s)",
                (org, b64u_encode(uuid7().bytes), device.device_id, device.device_id, hub.clock()),
            )
    for _again in range(2):  # the second time everything is owed already
        accepted(
            plat,
            plat.body("org_platform_access", org=lost, granted=False),
            plat.body("org_platform_access", org=private, granted=False),
            plat.body("org_platform_access", org=lost, granted=True),
        )
        pending = dict(plat.query("SELECT id::text, rotation_pending FROM hub.org"))
        assert pending == {
            lost: [{"scope": "org", "scope_id": lost}, {"scope": "wg", "scope_id": wgs[lost]}],
            kept: [],
            private: [],
        }
    assert plat.query("SELECT platform_access FROM hub.org WHERE id = %s", (lost,)) == [(True,)]
