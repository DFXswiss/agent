"""U-HUB-credentials (HOT-39, ADR-081 section 8): the upload of an own subscription of either agent program may name its
account (`account_ref`), compared with the accounts of the same program alone. An account that is already a subscription
of one of the owner's organizations is refused with `409 subscription_duplicate_account` and nothing is stored; any
other account is stored as before and named with the record; a write without a reference forgets the naming; the field
belongs to the two subscription kinds only. A logged-out subscription of an organization refuses nobody."""

from __future__ import annotations

import secrets
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub.crypto.ids import uuid7
from agent_hub.subscriptions import accounts
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.seeding import storing
from tests.platform.hub.subscriptions.test_audit_both_programs import SECOND as PROGRAM
from tests.platform.hub.subscriptions.test_audit_both_programs import Stage
from tests.platform.hub.subscriptions.test_org_owned import _online
from tests.platform.hub.subscriptions.test_org_program_manage import _primary, _sealed, _studio
from tests.platform.hub.subscriptions.test_org_program_subscription import _store
from tests.platform.kind_cases import KINDS, each_kind

REF, OTHER = "a" * 64, "b" * 64


def _org_subscription(desk: Desk, owner: Actor, ref: str, kind: str, *, orgs: list[str], pool: bool = False) -> str:
    """A further subscription of `owner` whose mirrored use names `orgs` and whose measured account is `ref`."""
    record = uuid7()
    now = desk.hub.clock()
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
            " created_at, is_primary) VALUES (%s, %s, %s, 1, 1, 'h', %s, %s, %s, %s, false)",
            (record, owner.id, kind, secrets.token_bytes(32), secrets.token_bytes(64), now, now),
        )
        if orgs or pool:
            connection.execute(
                "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)"
                " VALUES (%s, %s, %s, %s, %s)",
                (record, owner.id, pool, Jsonb(orgs), now),
            )
        connection.execute(
            "INSERT INTO hub.subscription_account (credential_id, owner_id, account_ref, seen_at, source)"
            " VALUES (%s, %s, %s, %s, 'measured')",
            (record, owner.id, ref, now),
        )
    return record


def _upload(desk: Desk, owner: Actor, ref: str | None, kind: str, *, version: int = 1) -> Any:
    stored = desk.stored(owner, kind)
    record_id = str(stored[0][0]) if stored else None  # a new version keeps the record's ID
    record = desk.record(owner, kind, version=version, body={"token": "login-token"}, record_id=record_id)
    payload: dict[str, Any] = {"record": record, "expected_version": version - 1}
    if ref is not None:
        payload["account_ref"] = ref
    return owner.browser.put(f"/v1/me/credentials/{kind}", json=payload)


def _named(desk: Desk, owner: Actor) -> list[tuple[Any, ...]]:
    return desk.world.rows(
        "SELECT a.account_ref, a.source FROM hub.subscription_account a JOIN hub.credential c ON c.id = a.credential_id"
        " WHERE c.owner_id = %s AND c.is_primary",
        owner.id,
    )


@each_kind()
def test_an_account_of_an_organization_subscription_is_refused_and_nothing_is_stored(
    desk: Desk, subscription_kind: str
) -> None:
    scene = desk.scene
    _org_subscription(desk, scene.admin, REF, subscription_kind, orgs=[scene.org])
    response = _upload(desk, scene.writer, REF, subscription_kind)
    assert (response.status_code, response.json()) == (409, {"error": "subscription_duplicate_account"})
    assert desk.stored(scene.writer, subscription_kind) == []
    assert _named(desk, scene.writer) == []


@each_kind()
def test_another_account_is_stored_and_named_as_before(desk: Desk, subscription_kind: str) -> None:
    scene = desk.scene
    _org_subscription(desk, scene.admin, REF, subscription_kind, orgs=[scene.org])
    response = _upload(desk, scene.writer, OTHER, subscription_kind)
    assert (response.status_code, response.json()) == (200, {"version": 1})
    assert _named(desk, scene.writer) == [(OTHER, "upload")]
    # a write without a reference (an older client) forgets the naming until the next measurement
    assert _upload(desk, scene.writer, None, subscription_kind, version=2).status_code == 200
    assert _named(desk, scene.writer) == [(None, "upload")]


@each_kind()
def test_only_a_subscription_of_one_of_the_owners_organizations_counts(desk: Desk, subscription_kind: str) -> None:
    scene = desk.scene
    # the stranger is no member of the scene's organization
    _org_subscription(desk, scene.admin, REF, subscription_kind, orgs=[scene.org])
    assert _upload(desk, scene.stranger, REF, subscription_kind).status_code == 200
    # measured only, or only the operator's pool: no organization's subscription
    _org_subscription(desk, scene.admin, OTHER, subscription_kind, orgs=[])
    _org_subscription(desk, scene.reader, OTHER, subscription_kind, orgs=[], pool=True)
    assert _upload(desk, scene.writer, OTHER, subscription_kind).status_code == 200
    # the owner's own primary record never counts against itself
    assert _upload(desk, scene.writer, OTHER, subscription_kind, version=2).status_code == 200


def test_the_reference_belongs_to_the_subscription_kind_only(desk: Desk) -> None:
    response = _upload(desk, desk.scene.writer, REF, "github")
    assert (response.status_code, response.json()) == (400, {"error": "params_invalid"})
    assert desk.stored(desk.scene.writer) == []


@each_kind()
def test_an_account_is_compared_within_its_own_program_alone(desk: Desk, subscription_kind: str) -> None:
    """The same reference named for a record of the other program is no account of this one."""
    scene, other = desk.scene, next(found for found in KINDS if found != subscription_kind)
    _org_subscription(desk, scene.admin, REF, other, orgs=[scene.org])
    assert _upload(desk, scene.writer, REF, subscription_kind).status_code == 200
    refused = _upload(desk, scene.writer, REF, other)
    assert (refused.status_code, refused.json()) == (409, {"error": "subscription_duplicate_account"})
    with desk.hub.pool.connection() as connection:
        assert accounts.duplicate_owners(connection, None, subscription_kind) == []
        # stored before the organization's one of its own program: found as a duplicate in that program alone
        _org_subscription(desk, scene.admin, REF, subscription_kind, orgs=[scene.org])
        assert accounts.duplicate_owners(connection, None, subscription_kind) == [desk.uuid(scene.writer)]
        assert accounts.duplicate_owners(connection, None, other) == []
        assert accounts.duplicate_owners(connection, [desk.uuid(scene.reader)], subscription_kind) == []


def _measured(desk: Desk, owner: str, record: str, kind: str) -> None:
    """A device names `REF` as the account behind the record, at the hub's time."""
    with storing(desk.hub.pool) as connection:
        accounts.measured(connection, UUID(owner), UUID(record), REF, desk.hub.clock(), kind=kind)


def _duplicates(desk: Desk, kind: str) -> list[UUID]:
    with desk.hub.pool.connection() as connection:
        return accounts.duplicate_owners(connection, None, kind)


def _measured_record(desk: Desk, kind: str) -> Stage:
    """The organization's record of the account `REF`, released for it and measured, a minute ago."""
    stage = Stage.of(desk, kind)
    admin, org = stage.studio.scene.admin, stage.studio.org
    use = {"pool": False, "orgs": [org]}
    assert stage.put(admin, stage.ours(admin), 0, org_id=org, use=use).status_code == 200
    _measured(desk, org, stage.record, kind)
    desk.hub.clock.advance(60)
    return stage


@each_kind()
def test_a_logged_out_subscription_of_an_organization_refuses_nobody(desk: Desk, subscription_kind: str) -> None:
    """The logout keeps the record's use and the name of its account, and the hub cannot see it in the sealed record:
    the account is a person's own again at once, and the organization's once a new login of it was measured."""
    stage = _measured_record(desk, subscription_kind)
    admin, writer, org = stage.studio.scene.admin, stage.studio.scene.writer, stage.studio.org
    assert _upload(desk, writer, REF, subscription_kind).status_code == 409
    assert stage.put(admin, stage.ours(admin, 2, relogin="logged_out"), 1).status_code == 200
    # a device that has not read the logout yet answers with a last reading of the former token
    desk.hub.clock.advance(30)
    _measured(desk, org, stage.record, subscription_kind)
    named = "SELECT account_ref FROM hub.subscription_account WHERE credential_id = %s"
    assert desk.world.rows(named, stage.record) == [(REF,)]  # nothing of it was repaired by hand
    assert _upload(desk, writer, REF, subscription_kind).status_code == 200
    assert _duplicates(desk, subscription_kind) == []
    assert stage.put(admin, stage.ours(admin, 3), 2).status_code == 200
    desk.hub.clock.advance(90)
    _measured(desk, org, stage.record, subscription_kind)
    assert _duplicates(desk, subscription_kind) == [desk.uuid(writer)]


@each_kind()
def test_a_renewal_by_a_device_carries_the_account_on(desk: Desk, subscription_kind: str) -> None:
    """The renewal keeps the login, so its account stays the organization's without a new reading; the renewal of a
    logged-out record names nothing again."""
    stage = _measured_record(desk, subscription_kind)
    scene, org = stage.studio.scene, stage.studio.org
    _online(stage.studio, scene.device)
    assert stage.device_put(scene.device, org, stage.ours(scene.device, 2), 1).status_code == 200
    assert _upload(desk, scene.writer, REF, subscription_kind).status_code == 409
    desk.hub.clock.advance(1)
    assert stage.put(scene.admin, stage.ours(scene.admin, 3, relogin="logged_out"), 2).status_code == 200
    assert stage.device_put(scene.device, org, stage.ours(scene.device, 4), 3).status_code == 200
    assert _upload(desk, scene.writer, REF, subscription_kind).status_code == 200


def test_a_renewal_of_the_organizations_primary_login_carries_its_account_on(desk: Desk) -> None:
    studio = _studio(desk)
    record, device, now = _primary(studio), studio.scene.device, desk.hub.clock()
    studio.execute(
        "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at) VALUES (%s, %s, false, %s, %s)",
        *(record, studio.org, Jsonb([studio.org]), now),
    )
    _measured(desk, studio.org, record, PROGRAM)
    desk.hub.clock.advance(60)
    _online(studio, device)
    assert _store(studio, _sealed(studio, device, record, 2), 1, renewal=True).status_code == 200
    assert _upload(desk, studio.scene.writer, REF, PROGRAM).status_code == 409


@each_kind()
def test_a_moved_upload_is_named_by_its_readings(desk: Desk, subscription_kind: str) -> None:
    """A former primary login keeps its upload's naming at the organization; a reading of the same account confirms it
    for the version the move wrote, as for every other record that can be an organization's subscription."""
    scene, kind = desk.scene, subscription_kind
    record = _org_subscription(desk, scene.admin, REF, kind, orgs=[scene.org])
    desk.hub.clock.advance(60)
    with storing(desk.hub.pool) as connection:
        connection.execute("UPDATE hub.subscription_account SET source = 'upload' WHERE credential_id = %s", (record,))
        connection.execute(
            "UPDATE hub.credential SET version = 2, updated_at = %s WHERE id = %s", (desk.hub.clock(), record)
        )
    desk.hub.clock.advance(90)
    _measured(desk, scene.admin.id, str(record), kind)
    assert _upload(desk, scene.writer, REF, kind).status_code == 409
