"""U-HUB-credentials (HOT-39, ADR-081 section 8): the upload of an own subscription of either agent program may name its
account (`account_ref`), compared with the accounts of the same program alone. An account that is already a subscription
of one of the owner's organizations is refused with `409 subscription_duplicate_account` and nothing is stored; any
other account is stored as before and named with the record; a write without a reference forgets the naming; the field
belongs to the two subscription kinds only. A logged-out subscription of an organization refuses nobody."""

from __future__ import annotations

import secrets
import threading
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.credentials import records
from agent_hub.crypto.ids import uuid7
from agent_hub.subscriptions import accounts
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.credentials.test_rotate import _rotate, _rotated, _wraps
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.seeding import storing
from tests.platform.hub.subscriptions.test_audit_both_programs import SECOND as PROGRAM
from tests.platform.hub.subscriptions.test_audit_both_programs import Stage
from tests.platform.hub.subscriptions.test_org_owned import _key_epoch, _online
from tests.platform.hub.subscriptions.test_org_program_manage import _primary, _sealed, _studio
from tests.platform.hub.subscriptions.test_org_program_subscription import _store
from tests.platform.hub.subscriptions.test_org_rotation_parts import _finish
from tests.platform.hub.subscriptions.test_org_rotation_parts import _upload as _upload_part
from tests.platform.kind_cases import KINDS, each_kind

REF, OTHER, THIRD = "a" * 64, "b" * 64, "c" * 64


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


def _measured(
    desk: Desk,
    owner: str,
    record: str | None,
    kind: str,
    *,
    read: bytes | None = None,
    ahead: float = 0,
    ref: str = REF,
) -> None:
    """A device names `ref` as the account behind the record (None: the owner's primary one), with the
    signature of the copy it read (`_sig`) unless it is an older one, `ahead` seconds after the hub's time."""
    at = desk.hub.clock() + timedelta(seconds=ahead)
    found = None if record is None else UUID(record)
    with storing(desk.hub.pool) as connection:
        accounts.measured(connection, UUID(owner), found, ref, at, kind=kind, read=read)


def _sig(desk: Desk, record: object) -> bytes:
    [(sig,)] = desk.world.rows("SELECT sig FROM hub.credential WHERE id = %s", record)
    return bytes(sig)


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
def test_a_reading_that_names_its_copy_counts_for_that_copy_alone(desk: Desk, subscription_kind: str) -> None:
    """A last reading of the former token that comes long after the logout, or from a device whose clock is hours ahead,
    names nothing of the logged-out version nor of the login after it; one of the new login counts at once, also from a
    clock that is hours behind."""
    stage, kind = _measured_record(desk, subscription_kind), subscription_kind
    admin, writer, org = stage.studio.scene.admin, stage.studio.scene.writer, stage.studio.org
    former = _sig(desk, stage.record)
    assert stage.put(admin, stage.ours(admin, 2, relogin="logged_out"), 1).status_code == 200
    _measured(desk, org, stage.record, kind, read=former, ahead=7200)
    desk.hub.clock.advance(600)
    _measured(desk, org, stage.record, kind, read=former)
    assert _upload(desk, writer, REF, kind).status_code == 200
    assert _duplicates(desk, kind) == []
    assert stage.put(admin, stage.ours(admin, 3), 2).status_code == 200
    _measured(desk, org, stage.record, kind, read=former, ahead=7200)
    assert _duplicates(desk, kind) == []
    _measured(desk, org, stage.record, kind, read=_sig(desk, stage.record), ahead=-7200)
    assert _duplicates(desk, kind) == [desk.uuid(writer)]


@each_kind()
@pytest.mark.parametrize(("version", "ref"), [(1, OTHER), (1, None), (2, OTHER), (2, None)])
def test_a_late_reading_of_a_removed_login_names_nothing_of_the_one_stored_after_it(
    desk: Desk, subscription_kind: str, *, version: int, ref: str | None
) -> None:
    """A reading of a primary login names no record, and a login stored after a removal starts at version 1 again: the
    late one of the same version keeps the new login's naming, another account's as well as none, also from a clock
    that is ahead. A reading of the new login replaces it, also from a clock that is behind its creation."""
    writer, kind = desk.scene.writer, subscription_kind
    for number in range(1, version + 1):
        assert _upload(desk, writer, REF, kind, version=number).status_code == 200
    removed = desk.stored(writer, kind)[0][0]
    former = _sig(desk, removed)
    desk.hub.clock.advance(60)
    assert writer.browser.delete(f"/v1/me/credentials/{kind}").status_code == 200
    for number in range(1, version + 1):
        assert _upload(desk, writer, ref, kind, version=number).status_code == 200
        desk.hub.clock.advance(1)
    stored = desk.stored(writer, kind)[0][0]
    assert stored != removed
    for ahead in (-30, 7200):
        _measured(desk, writer.id, None, kind, read=former, ahead=ahead)
        assert _named(desk, writer) == [(ref, "upload")]
    _measured(desk, writer.id, None, kind, read=_sig(desk, stored), ref=THIRD, ahead=-7200)
    assert _named(desk, writer) == [(THIRD, "measured")]


@each_kind()
def test_a_late_reading_of_a_removed_record_names_nothing_of_one_created_under_its_id(
    desk: Desk, subscription_kind: str
) -> None:
    """The same for a further record, whose reading names its ID: a record may be created again under it."""
    stage, kind = Stage.of(desk, subscription_kind), subscription_kind
    admin = stage.studio.scene.admin
    stage.hold(admin)
    former = _sig(desk, stage.record)
    assert admin.browser.delete(f"/v1/subscriptions/{stage.record}").status_code == 200
    assert stage.put(admin, stage.own(admin), 0).status_code == 200
    named = "SELECT account_ref FROM hub.subscription_account WHERE credential_id = %s"
    _measured(desk, admin.id, stage.record, kind, read=former)
    assert desk.world.rows(named, stage.record) == []
    _measured(desk, admin.id, stage.record, kind, read=_sig(desk, stage.record), ref=OTHER)
    _measured(desk, admin.id, stage.record, kind, read=former, ahead=7200)
    assert desk.world.rows(named, stage.record) == [(OTHER,)]


@each_kind()
def test_a_reading_that_names_its_copy_replaces_a_naming_ahead_of_it(desk: Desk, subscription_kind: str) -> None:
    """The naming an older runner whose clock is ahead left does not keep the account of a newer version out."""
    stage = _measured_record(desk, subscription_kind)
    org, seen = stage.studio.org, "SELECT account_ref, seen_at FROM hub.subscription_account WHERE credential_id = %s"
    _measured(desk, org, stage.record, subscription_kind, ahead=7200)
    _measured(desk, org, stage.record, subscription_kind, read=_sig(desk, stage.record), ref=OTHER)
    [(stored,)] = desk.world.rows("SELECT updated_at FROM hub.credential WHERE id = %s", stage.record)
    assert desk.world.rows(seen, stage.record) == [(OTHER, stored)]


@each_kind()
def test_a_transfer_carries_the_account_on(desk: Desk, subscription_kind: str) -> None:
    """A moved record keeps its login, so its account is the new owner's at once, in both directions."""
    stage, kind = Stage.of(desk, subscription_kind), subscription_kind
    admin, writer, org = stage.studio.scene.admin, stage.studio.scene.writer, stage.studio.org
    current = (
        "SELECT a.account_ref FROM hub.subscription_account a JOIN hub.credential c ON c.id = a.credential_id"
        " WHERE c.id = %s AND a.seen_at >= c.updated_at"
    )
    stage.hold(admin)
    _measured(desk, admin.id, stage.record, kind)
    desk.hub.clock.advance(60)
    job, started = stage.move("<job>", "to_org")
    assert started.status_code == 200, started.text
    use = {"pool": False, "orgs": [org]}
    moved = stage.item(job, record=stage.ours(admin, 2), expected_version=1, use=use)
    assert moved.status_code == 200, moved.text
    assert _upload(desk, writer, REF, kind).status_code == 409
    desk.hub.clock.advance(60)
    back, started = stage.move("<back>", "to_user")
    assert started.status_code == 200, started.text
    moved = stage.item(back, record=stage.own(admin, 3), expected_version=2, use=use)
    assert moved.status_code == 200, moved.text
    assert desk.world.rows(current, stage.record) == [(REF,)]


@each_kind()
@pytest.mark.parametrize("parts", [False, True])
def test_a_rotation_of_the_organizations_key_carries_the_account_on(
    desk: Desk, subscription_kind: str, *, parts: bool
) -> None:
    """The same login under a new key, in one request and in parts; that of a logged-out record is not named again."""
    stage = _measured_record(desk, subscription_kind)
    scene = stage.studio.scene

    def rotated(epoch: int, record: Any) -> None:
        if parts:
            rotation = str(uuid7())
            assert _upload_part(stage.studio, rotation, [record], epoch).status_code == 200
            answer = _finish(stage.studio, rotation, epoch)
        else:
            answer = _key_epoch(stage.studio, epoch, [scene.device, scene.other_device, scene.admin], [record])
        assert answer.status_code == 200, answer.text

    rotated(2, stage.ours(scene.admin, 2, epoch=2))
    assert _upload(desk, scene.writer, REF, subscription_kind).status_code == 409
    desk.hub.clock.advance(1)
    logged_out = stage.ours(scene.admin, 3, epoch=2, relogin="logged_out")
    assert stage.put(scene.admin, logged_out, 2).status_code == 200
    desk.hub.clock.advance(1)
    rotated(3, stage.ours(scene.admin, 4, epoch=3, relogin="logged_out"))
    assert _upload(desk, scene.writer, REF, subscription_kind).status_code == 200


@each_kind()
def test_a_rotation_of_a_persons_key_carries_the_account_of_a_further_record_on(
    desk: Desk, subscription_kind: str
) -> None:
    stage, kind = Stage.of(desk, subscription_kind), subscription_kind
    reader, org = stage.studio.scene.reader, stage.studio.org
    record = stage.own(reader)
    assert stage.put(reader, record, 0, use={"pool": False, "orgs": [org]}).status_code == 200
    _measured(desk, reader.id, stage.record, kind)
    desk.hub.clock.advance(60)
    assert _rotate(reader, 2, _wraps(desk, reader), _rotated(desk, reader, {kind: record})).status_code == 200
    assert _upload(desk, stage.studio.scene.writer, REF, kind).status_code == 409


@each_kind()
@pytest.mark.parametrize("write", ["renewal", "transfer", "rotation"])
def test_a_write_that_keeps_the_login_runs_a_deadlock_victim_once_more(
    desk: Desk, subscription_kind: str, monkeypatch: pytest.MonkeyPatch, *, write: str
) -> None:
    """The write takes the naming's row beside the lock of the audit chain, and an outbox push takes both: a deadlock
    there is answered by one more attempt, whose rows are the only ones."""
    job = ""
    if write == "transfer":  # a person's record: only its former owner moves one back
        stage = Stage.of(desk, subscription_kind)
        stage.hold(stage.studio.scene.admin)
        job, started = stage.move("<job>", "to_org")
        assert started.status_code == 200, started.text
    else:
        stage = _measured_record(desk, subscription_kind)
    scene, studio = stage.studio.scene, stage.studio
    _online(studio, scene.device)
    name = "logins_kept" if write == "rotation" else "login_renewed"
    kept, attempts = getattr(accounts, name), list[int]()

    def deadlocked_once(*args: Any, **options: Any) -> None:
        attempts.append(1)
        if len(attempts) == 1:
            raise psycopg.errors.DeadlockDetected("deadlock detected")
        kept(*args, **options)

    monkeypatch.setattr(accounts, name, deadlocked_once)
    stage.rows()
    if write == "renewal":
        answer = stage.device_put(scene.device, studio.org, stage.ours(scene.device, 2), 1)
    elif write == "transfer":
        answer = stage.item(job, record=stage.ours(scene.admin, 2), expected_version=1)
    else:
        readers = [scene.device, scene.other_device, scene.admin]
        answer = _key_epoch(studio, 2, readers, [stage.ours(scene.admin, 2, epoch=2)])
    assert answer.status_code == 200, answer.text
    assert (len(attempts), len(stage.rows())) == (2, 1)
    assert desk.world.rows("SELECT version FROM hub.credential WHERE id = %s", stage.record) == [(2,)]


@each_kind()
@pytest.mark.parametrize("write", ["upload", "token", "renewal"])
def test_a_reading_of_the_former_version_beside_an_open_write_names_nothing(
    desk: Desk, subscription_kind: str, *, write: str
) -> None:
    """Two connections: the write of version 2 is not committed when a reading of version 1 is taken in. The reading
    waits for it and names nothing: neither the former account over that of an upload (`token`: one that names none),
    nor the time of the former version over that of an organization's renewal."""
    kind = subscription_kind
    if write == "renewal":
        stage = _measured_record(desk, kind)
        owner, record = stage.studio.org, stage.record
    else:
        assert _upload(desk, desk.scene.writer, REF, kind).status_code == 200
        owner, record = desk.scene.writer.id, str(desk.stored(desk.scene.writer, kind)[0][0])
        desk.hub.clock.advance(60)
    former = _sig(desk, record)
    late = threading.Thread(target=lambda: _measured(desk, owner, record, kind, read=former))
    ref = {"upload": OTHER, "token": None, "renewal": REF}[write]
    now = desk.hub.clock()
    with storing(desk.hub.pool) as connection:
        found = connection.execute("SELECT updated_at FROM hub.credential WHERE id = %s FOR UPDATE", (record,))
        [(stored_at,)] = found.fetchall()
        written = (secrets.token_bytes(64), now, record)
        connection.execute("UPDATE hub.credential SET version = 2, sig = %s, updated_at = %s WHERE id = %s", written)
        if write == "renewal":
            accounts.login_renewed(connection, UUID(record), version=1, stored_at=stored_at, now=now)
        else:
            accounts.uploaded(connection, UUID(owner), ref, now, kind)
        late.start()
        until_waiting(desk.hub.pool, what="the reading of version 1")
    late.join(30)
    assert not late.is_alive()
    named = "SELECT account_ref, seen_at, source FROM hub.subscription_account WHERE credential_id = %s"
    assert desk.world.rows(named, record) == [(ref, now, "measured" if write == "renewal" else "upload")]


@each_kind()
def test_an_upload_waits_for_a_reading_at_the_record_and_holds_no_naming(desk: Desk, subscription_kind: str) -> None:
    """The reading holds the record and then takes its naming's row (`accounts.NAME`): an upload of the same account
    that waits for the record must not hold that row already, or both would wait for each other."""
    writer, kind = desk.scene.writer, subscription_kind
    assert _upload(desk, writer, REF, kind).status_code == 200
    record = desk.stored(writer, kind)[0][0]
    desk.hub.clock.advance(60)
    answers, stored = list[Any](), _sig(desk, record)
    upload = threading.Thread(target=lambda: answers.append(_upload(desk, writer, REF, kind, version=2)))
    with storing(desk.hub.pool) as connection:
        connection.execute("SELECT 1 FROM hub.credential WHERE id = %s FOR SHARE", (record,))
        upload.start()
        until_waiting(desk.hub.pool, what="the upload (for the record)")
        connection.execute("SET LOCAL lock_timeout = '500ms'")  # below the time a deadlock is looked for
        accounts.measured(connection, desk.uuid(writer), record, OTHER, desk.hub.clock(), kind=kind, read=stored)
    upload.join(30)
    assert [answer.status_code for answer in answers] == [200]
    assert _named(desk, writer) == [(REF, "upload")]


@each_kind()
@pytest.mark.parametrize("write", ["put", "delete", "delete_primary"])
def test_a_write_of_a_record_a_reading_waits_for_runs_a_deadlock_victim_once_more(
    desk: Desk, subscription_kind: str, monkeypatch: pytest.MonkeyPatch, *, write: str
) -> None:
    """A push may hold the lock of the audit chain and wait for the record the write holds: one more attempt."""
    kind, stage, admin = subscription_kind, Stage.of(desk, subscription_kind), desk.scene.admin
    if write == "delete_primary":
        assert _upload(desk, admin, REF, kind).status_code == 200
    else:
        stage.hold(stage.studio.scene.admin)
        admin = stage.studio.scene.admin
    name = {"put": "put_identity", "delete": "delete_identity", "delete_primary": "delete_record"}[write]
    written, attempts = getattr(records, name), list[int]()

    def deadlocked_once(*args: Any, **options: Any) -> Any:
        attempts.append(1)
        change = written(*args, **options)
        if len(attempts) == 1:
            raise psycopg.errors.DeadlockDetected("deadlock detected")
        return change

    monkeypatch.setattr(records, name, deadlocked_once)
    if write == "put":
        answer = stage.put(admin, stage.own(admin, 2), 1)
    elif write == "delete":
        answer = admin.browser.delete(f"/v1/subscriptions/{stage.record}")
    else:
        answer = admin.browser.delete(f"/v1/me/credentials/{kind}")
    assert (answer.status_code, len(attempts)) == (200, 2), answer.text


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


@each_kind()
def test_a_renewal_of_the_organizations_primary_login_carries_its_account_on(
    desk: Desk, subscription_kind: str
) -> None:
    """An organization holds a primary record of `ORG_PRIMARY_KINDS` alone: for any other kind the hub refuses the write
    by the kind, and the account of the organization's further record stays named."""
    if subscription_kind not in records.ORG_PRIMARY_KINDS:
        stage = _measured_record(desk, subscription_kind)
        scene, org = stage.studio.scene, stage.studio.org
        _online(stage.studio, scene.device)
        body = {"record": stage.ours(scene.device, 2), "expected_version": 1, "renewal": True}
        refused = desk.client(scene.device).put(f"/v1/device/credentials/{org}/{subscription_kind}", json=body)
        assert (refused.status_code, refused.json()) == (403, {"error": "forbidden"})
        assert desk.world.rows("SELECT version FROM hub.credential WHERE id = %s", stage.record) == [(1,)]
        assert _upload(desk, scene.writer, REF, subscription_kind).status_code == 409
        return
    assert subscription_kind == PROGRAM  # the kind `_primary` and `_sealed` write
    studio = _studio(desk)
    record, device = _primary(studio), studio.scene.device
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
