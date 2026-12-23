"""U-HUB-subscriptions, ADR-1892 section 6c as amended on 2026-12-23 (owner order: every subscription is titled with its
e-mail address): the address of a subscription record sealed for the members of each organization whose members may
see a row of it (`agent_hub.subscriptions.addresses`, `hub.subscription_address`). Who writes it (the owner's client for
a person's record, an active admin's client for a record of the organization, `PUT /v1/subscriptions/{id}/addresses`),
what every list answer carries with it (`address` of a shared row, `own_addresses`, `addresses` of the organization's
list), Limit 1 (a login with a new account clears the stored addresses) and Limit 2 (the operator's pool in an
organization without the operator stays without one). The hub never sees an address: the tests seal real ones with an
invented organization key (`agent_hub.crypto.subaddress`) only to show that the hub passes them through unchanged.

The timing test measures, per ADR-1191 section 6, every single call of the list and write routes at the bound of the
records (200 subscriptions of the organization, each with ten earlier addresses in its history). It measures the other
changed routes statement by statement only: the three statements of `annotate` for the most entries one answer of a
session holds (`SERVED_MAX`, `GET /v1/sessions/{id}`) and the clear of a login (`PUT /v1/device/subscriptions/{id}`,
`PUT /v1/device/credentials/{owner}/{kind}`)."""

from __future__ import annotations

import secrets
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.crypto.ids import uuid7
from agent_hub.crypto.subaddress import open_address, seal_address
from agent_hub.http.timing import TIMINGS
from agent_hub.subscriptions import addresses
from agent_hub.subscriptions.sessions import SERVED_MAX
from tests.platform.hub.credentials.login_timing import BOUND, TRIES, report, status
from tests.platform.hub.credentials.test_device import program_device
from tests.platform.hub.github.support import Studio
from tests.platform.hub.subscriptions.test_org_owned import _body, _created, _first_key, _online, _org_record
from tests.platform.hub.subscriptions.test_org_owned_timing import _seed
from tests.platform.hub.subscriptions.test_org_program_subscription import _login, _store
from tests.platform.hub.subscriptions.test_org_program_subscription import _record as _program_record

ORG_KEY = secrets.token_bytes(32)
"""An invented member key of the organization: the hub never holds one, so any key shows the pass-through."""
UNCHECKED = {"contract": False}
"""A request the harness does not check against its contract (`tests/platform/hub/conftest.py` `_check_request`)."""


def _epoch(studio: Studio) -> int:
    found = studio.rows("SELECT max(epoch) FROM hub.scope_epoch WHERE scope = 'org' AND scope_id = %s", studio.org)
    return int(found[0][0])


def _record(studio: Studio, owner: str, owner_kind: str, kind: str = "claude_subscription") -> str:
    """A stored subscription record of `owner` (only its owner matters here; the content is a placeholder)."""
    record = str(uuid7())
    studio.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, owner_kind,"
        " created_at, is_primary) VALUES (%s, %s, %s, 1, 1, '{}', '\\x00', %s, now(), %s, now(), %s)",
        record,
        owner,
        kind,
        bytes(64),
        owner_kind,
        kind != "claude_subscription",
    )
    return record


def _released(studio: Studio, record: str, owner: str, *, pool: bool = False, orgs: list[str] | None = None) -> None:
    """The use mirror of a record (`hub.subscription_use`): released to the organization, or into the pool."""
    studio.execute(
        "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at) VALUES (%s, %s, %s, %s, now())",
        record,
        owner,
        pool,
        Jsonb([studio.org] if orgs is None else orgs),
    )


def _sealed(studio: Studio, record: str, email: str = "team@example.com") -> dict[str, Any]:
    epoch = _epoch(studio)
    text = seal_address(ORG_KEY, org_id=studio.org, epoch=epoch, record_id=record, email=email)
    return {"org_id": studio.org, "epoch": epoch, "sealed": text}


def _write(caller: Any, record: str, *items: dict[str, Any], version: int = 1, **options: Any) -> Any:
    """`PUT /v1/subscriptions/{id}/addresses` of the addresses `items` of version `version` the caller opened."""
    body = {"version": version, "addresses": list(items)}
    return caller.browser.put(f"/v1/subscriptions/{record}/addresses", json=body, **options)


def _wrote(response: Any, written: int = 1, unchanged: int = 0) -> None:
    assert (response.status_code, response.json()) == (200, {"written": written, "unchanged": unchanged}), response.text


def _shared(reader: Any, record: str) -> dict[str, Any]:
    answer = reader.browser.get("/v1/me/subscriptions?shared=brief")
    assert answer.status_code == 200, answer.text
    [row] = [row for row in answer.json()["shared"] if row["id"] == record]
    return dict(row["address"])


def test_an_admin_writes_the_address_of_the_organizations_record_and_every_member_reads_it(desk: Any) -> None:
    studio = Studio(desk)
    scene = studio.scene
    ours = _record(studio, studio.org, "org")
    _released(studio, ours, studio.org)
    # before any write: the member's row names who writes it
    assert _shared(scene.reader, ours) == {"sealed": None, "missing": "admins"}
    # the admin's list names it as due
    listed = scene.admin.browser.get(f"/v1/orgs/{studio.org}/subscriptions?records=sealed")
    assert listed.status_code == 200, listed.text
    [due] = [item for item in listed.json()["addresses"] if item["id"] == ours]
    assert (due["kind"], due["sealed"], due["due"]) == ("claude_subscription", [], [studio.org])
    # without `records=sealed` the list carries neither the records nor their addresses
    plain = scene.admin.browser.get(f"/v1/orgs/{studio.org}/subscriptions").json()
    assert "records" not in plain
    assert "addresses" not in plain
    # a member who is no admin may not write it; the admin may
    item = _sealed(studio, ours)
    assert _write(scene.reader, ours, item).status_code == 404
    _wrote(_write(scene.admin, ours, item))
    address = _shared(scene.reader, ours)
    assert address == {"sealed": item, "missing": None}
    # the member's client opens it with the organization's key, bound to the organization, the epoch and the record
    opened = open_address(ORG_KEY, org_id=studio.org, epoch=item["epoch"], record_id=ours, sealed=item["sealed"])
    assert opened == "team@example.com"
    # a stranger reads and writes nothing of it
    assert _write(scene.stranger, ours, item).status_code == 404


def test_the_owner_writes_the_address_of_a_persons_record(desk: Any) -> None:
    studio = Studio(desk)
    scene = studio.scene
    owner = str(scene.admin.id)
    mine = _record(studio, owner, "user")
    _released(studio, mine, owner)
    assert _shared(scene.reader, mine) == {"sealed": None, "missing": "owner"}
    # the owner's own list names the record and where its address is due: every organization of the owner
    own = scene.admin.browser.get("/v1/me/subscriptions").json()["own_addresses"]
    [entry] = [item for item in own if item["id"] == mine]
    assert (entry["sealed"], entry["due"]) == ([], [studio.org])
    # nobody else writes it, also not the reader for whom the row is shown
    item = _sealed(studio, mine, "person@example.com")
    assert _write(scene.reader, mine, item).status_code == 404
    assert _write(scene.admin, mine, item).status_code == 200
    assert _shared(scene.reader, mine) == {"sealed": item, "missing": None}
    own = scene.admin.browser.get("/v1/me/subscriptions").json()["own_addresses"]
    [entry] = [item for item in own if item["id"] == mine]
    assert (entry["sealed"], entry["due"]) == ([item], [])


def test_a_write_names_only_target_organizations_once_under_their_current_epoch(desk: Any) -> None:
    studio = Studio(desk)
    scene = studio.scene
    ours = _record(studio, studio.org, "org")
    item = _sealed(studio, ours)

    def refused(response: Any, pointer: str) -> None:
        assert response.status_code == 400, response.text
        assert response.json()["detail"]["pointers"] == [pointer], response.text

    refused(_write(scene.admin, ours, {**item, "org_id": str(uuid7())}), "/addresses/0/org_id")
    refused(_write(scene.admin, ours, item, item), "/addresses/1/org_id")
    refused(_write(scene.admin, ours, {**item, "epoch": item["epoch"] + 1}), "/addresses/0/epoch")
    # a text of the sealed length that is no b64u, and one of another length (sent past the harness's own check of the
    # body): the request's model refuses both, the only check of the sealed text (`routes.AddressBody`)
    for bad in ("=" * 496, item["sealed"][:-4]):
        refusal = _write(scene.admin, ours, {**item, "sealed": bad}, extensions=UNCHECKED)
        assert refusal.status_code == 400, refusal.text
    # a body without the opened version
    unversioned = scene.admin.browser.put(
        f"/v1/subscriptions/{ours}/addresses", json={"addresses": [item]}, extensions=UNCHECKED
    )
    assert unversioned.status_code == 400, unversioned.text
    # an unknown record and a record of another kind
    assert _write(scene.admin, str(uuid7()), item).status_code == 404
    assert _write(scene.admin, _record(studio, studio.org, "org", "mailbox"), item).status_code == 404
    assert studio.rows("SELECT count(*) FROM hub.subscription_address WHERE record_id = %s", ours) == [(0,)]


def _reasons(studio: Studio, record: str) -> list[tuple[Any, ...]]:
    return studio.rows("SELECT reason FROM hub.subscription_address WHERE record_id = %s ORDER BY id", record)


def _device_login(studio: Studio, record_id: str, expected: int, *, request: str | None = None) -> tuple[Any, str]:
    """A login of the organization's subscription on the scene's device (`claude.login` of the admin, answered with
    `PUT /v1/device/subscriptions/{id}`), or its repeat under the same request; the answer and the request ID."""
    scene = studio.scene
    if request is None:
        envelope = studio.desk.request(
            scene.admin, scene.device, "claude.login", body={"mode": "automatic", "subscription_id": record_id}
        )
        sent = scene.admin.browser.post("/v1/device-requests", json={"envelope": envelope, "org_id": studio.org})
        assert sent.status_code == 200, sent.text
        request = str(envelope["header"]["id"])
    record = _LOGINS.setdefault(
        (record_id, expected + 1),
        _org_record(studio, record_id, expected + 1, scene.device, _body(token=f"login-{expected + 1}")),
    )
    body = {"owner_id": studio.org, "record": record, "expected_version": expected, "request_id": request}
    return studio.desk.client(scene.device).put(f"/v1/device/subscriptions/{record_id}", json=body), request


_LOGINS: dict[tuple[str, int], dict[str, Any]] = {}
"""The record bytes of each login version, so a repeat sends the same bytes (an idempotent retry)."""


def test_a_login_on_the_subscriptions_route_clears_and_a_renewal_and_a_repeat_keep(desk: Any) -> None:
    # Limit 1 of ADR-1892 section 6c through the route itself (`routes.put_device_subscription`): the login a device
    # stores while answering a request clears the record's addresses in the transaction of its write; the repeat of
    # that login (the same bytes, the same request) stores no version and keeps the address written since; a renewal
    # by the elected device keeps them
    studio = Studio(desk)
    scene = studio.scene
    _first_key(studio)
    ours = _created(studio)
    _released(studio, ours, studio.org)
    _wrote(_write(scene.admin, ours, _sealed(studio, ours)))
    answer, request = _device_login(studio, ours, 1)
    assert (answer.status_code, answer.json()) == (200, {"version": 2}), answer.text
    assert _reasons(studio, ours) == [("written",), ("login",)]
    assert _shared(scene.reader, ours) == {"sealed": None, "missing": "admins_login"}
    listed = scene.admin.browser.get(f"/v1/orgs/{studio.org}/subscriptions?records=sealed")
    assert listed.status_code == 200, listed.text
    [due] = [entry for entry in listed.json()["addresses"] if entry["id"] == ours]
    assert (due["sealed"], due["due"]) == ([], [studio.org])
    # the admin's client writes the new address of version 2; the device's retry of the same login keeps it
    item = _sealed(studio, ours, "new@example.com")
    _wrote(_write(scene.admin, ours, item, version=2))
    again, _same = _device_login(studio, ours, 1, request=request)
    assert (again.status_code, again.json()) == (200, {"version": 2}), again.text
    assert _reasons(studio, ours) == [("written",), ("login",), ("written",)]
    assert _shared(scene.reader, ours) == {"sealed": item, "missing": None}
    # a renewal by the elected device (no request) keeps it as well
    _online(studio, scene.device)
    renewed = _org_record(studio, ours, 3, scene.device, _body(token="renewed"))
    body = {"owner_id": studio.org, "record": renewed, "expected_version": 2}
    response = desk.client(scene.device).put(f"/v1/device/subscriptions/{ours}", json=body)
    assert (response.status_code, response.json()) == (200, {"version": 3}), response.text
    assert _shared(scene.reader, ours) == {"sealed": item, "missing": None}
    # the table keeps every row (KONZEPT E-66)
    assert studio.rows("SELECT count(*) FROM hub.subscription_address WHERE record_id = %s", ours) == [(3,)]


def test_a_write_of_a_version_a_login_replaced_is_refused_in_either_order(desk: Any) -> None:
    # The second review of #2312, finding 1: two admins' clients opened version 1. Publication first: the first
    # client's write is stored and the login after it clears it. Login first: the second client's delayed write of
    # version 1 cannot restore the former account's address; it is `409 version_conflict` naming version 2, and the
    # client loads again and writes the address of version 2.
    studio = Studio(desk)
    scene = studio.scene
    second = studio.promote(scene.writer)
    _first_key(studio, second)
    ours = _created(studio)
    _released(studio, ours, studio.org)
    former = _sealed(studio, ours, "former@example.com")
    _wrote(_write(scene.admin, ours, former))
    answer, _request = _device_login(studio, ours, 1)
    assert answer.status_code == 200, answer.text
    assert _reasons(studio, ours) == [("written",), ("login",)]
    stale = _write(second, ours, _sealed(studio, ours, "former@example.com"))
    assert (stale.status_code, stale.json()["error"]) == (409, "version_conflict"), stale.text
    assert stale.json()["detail"] == {"expected": 2}
    assert _reasons(studio, ours) == [("written",), ("login",)]
    assert _shared(scene.reader, ours) == {"sealed": None, "missing": "admins_login"}
    # the reloaded client writes the address of the version it opened now
    fresh = _sealed(studio, ours, "new@example.com")
    _wrote(_write(second, ours, fresh, version=2))
    assert _shared(scene.reader, ours) == {"sealed": fresh, "missing": None}
    # the first client, still on version 1, can no longer write either
    late = _write(scene.admin, ours, former)
    assert late.status_code == 409, late.text
    assert _shared(scene.reader, ours) == {"sealed": fresh, "missing": None}


def test_a_write_waits_for_a_login_and_for_an_append_to_the_organizations_log(desk: Any, owner: Any) -> None:
    # The second review of #2312, finding 1: a write holds the rows of its organizations and of its record. While a
    # login holds the record (`records.put_identity`, `FOR UPDATE`) or an append to the organization's log holds the
    # organization (`logs.org_row` with `lock`), the write waits for it; here it gives up after its lock timeout.
    studio = Studio(desk)
    scene = studio.scene
    ours = _record(studio, studio.org, "org")
    item = _sealed(studio, ours)
    held = {
        "SELECT 1 FROM hub.credential WHERE id = %s FOR UPDATE": ours,
        "SELECT 1 FROM hub.org WHERE id = %s FOR UPDATE": studio.org,
    }
    for statement, target in held.items():
        with owner.transaction():
            owner.execute(statement, (target,))
            with (
                pytest.raises(psycopg.errors.LockNotAvailable),
                studio.hub.pool.connection() as connection,
                connection.transaction(),
            ):
                connection.execute("SET LOCAL lock_timeout = '200ms'")
                addresses.write(
                    connection,
                    UUID(ours),
                    UUID(str(scene.admin.id)),
                    1,
                    [(item["org_id"], item["epoch"], item["sealed"])],
                    studio.hub.clock(),
                )
    assert _reasons(studio, ours) == []
    _wrote(_write(scene.admin, ours, item))


def test_a_repeated_write_stores_nothing_and_an_absent_address_ends_the_stored_one(desk: Any) -> None:
    # The second review of #2312, findings 3 and 9: a write that repeats the current row of an organization - the same
    # version under the same epoch - is left (`unchanged`); a version that names no address ends the stored one
    # (`absent`) once, and only another version makes the organization due again
    studio = Studio(desk)
    scene = studio.scene
    ours = _record(studio, studio.org, "org")
    item = _sealed(studio, ours)
    _wrote(_write(scene.admin, ours, item))
    _wrote(_write(scene.admin, ours, _sealed(studio, ours)), written=0, unchanged=1)
    absent = {"org_id": studio.org, "epoch": item["epoch"], "sealed": None}
    studio.execute("UPDATE hub.credential SET version = 2 WHERE id = %s", ours)
    _wrote(_write(scene.admin, ours, absent, version=2))
    _wrote(_write(scene.admin, ours, absent, version=2), written=0, unchanged=1)
    assert _reasons(studio, ours) == [("written",), ("absent",)]
    assert studio.rows(
        "SELECT reason, sealed, epoch, record_version FROM hub.subscription_address_head WHERE record_id = %s", ours
    ) == [("absent", None, None, 2)]
    listed = scene.admin.browser.get(f"/v1/orgs/{studio.org}/subscriptions?records=sealed").json()["addresses"]
    [entry] = [found for found in listed if found["id"] == ours]
    assert (entry["sealed"], entry["due"]) == ([], [])
    studio.execute("UPDATE hub.credential SET version = 3 WHERE id = %s", ours)
    listed = scene.admin.browser.get(f"/v1/orgs/{studio.org}/subscriptions?records=sealed").json()["addresses"]
    [entry] = [found for found in listed if found["id"] == ours]
    assert entry["due"] == [studio.org]


def test_the_current_row_is_one_per_pair_however_long_the_history(desk: Any, owner: Any) -> None:
    # The second review of #2312, finding 9: the reads probe `hub.subscription_address_head`, one row per record and
    # organization, which the history's insert trigger keeps for every writer, also for rows that arrive out of order
    # (a backup restore): a row is replaced only by a newer one
    studio = Studio(desk)
    ours = _record(studio, studio.org, "org")
    newest = "B" * 495 + "w"
    with owner.transaction():
        owner.execute(
            "INSERT INTO hub.subscription_address (record_id, org_id, epoch, sealed, reason, author_id, written_at)"
            " SELECT %s, %s, 1, %s, 'written', %s, now() FROM generate_series(1, 1000)",
            (ours, studio.org, "A" * 495 + "w", studio.scene.admin.id),
        )
        owner.execute(
            "INSERT INTO hub.subscription_address (id, record_id, org_id, epoch, sealed, reason, author_id, written_at)"
            " OVERRIDING SYSTEM VALUE VALUES (900000000, %s, %s, 1, %s, 'written', %s, now()),"
            " (899999999, %s, %s, NULL, NULL, 'login', NULL, now())",
            (ours, studio.org, newest, studio.scene.admin.id, ours, studio.org),
        )
    assert studio.rows("SELECT count(*) FROM hub.subscription_address_head WHERE record_id = %s", ours) == [(1,)]
    with studio.hub.pool.connection() as connection:
        found = addresses.current(connection, [ours], [studio.org])
    assert found[ours][studio.org].sealed == newest
    assert addresses.CURRENT.count("subscription_address_head") == 1
    assert "DISTINCT" not in addresses.CURRENT
    assert "DISTINCT" not in addresses.CLEAR


def test_a_login_of_the_credentials_route_clears_the_addresses_and_a_renewal_keeps_them(desk: Any) -> None:
    # Limit 1 of ADR-1892 section 6c on the primary records (`PUT /v1/device/credentials/{owner}/{kind}`): the login a
    # device stores while answering a request clears the record's addresses in the transaction of its write, the
    # elected device's renewal of the same account keeps them
    studio = Studio(desk)
    scene = studio.scene
    _first_key(studio)
    program_device(desk, scene.device)
    first = _program_record(studio, scene.device)
    assert _store(studio, first, 0, request_id=_login(studio, scene.admin)).status_code == 200
    record = str(first["header"]["id"])
    _released(studio, record, studio.org)
    assert _write(scene.admin, record, _sealed(studio, record)).status_code == 200
    _online(studio, scene.device)
    renewed = _program_record(studio, scene.device, version=2, record_id=record)
    assert _store(studio, renewed, 1, renewal=True).status_code == 200
    assert _reasons(studio, record) == [("written",)]
    login = _program_record(studio, scene.device, version=3, record_id=record)
    request = _login(studio, scene.admin)
    assert _store(studio, login, 2, request_id=request).status_code == 200
    assert _reasons(studio, record) == [("written",), ("login",)]
    # the second review of #2312, finding 2: the admin's client writes the address of version 3, and the device's
    # retry of the same login (the same bytes, the same request) stores no version and keeps it
    item = _sealed(studio, record, "new@example.com")
    _wrote(_write(scene.admin, record, item, version=3))
    again = _store(studio, login, 2, request_id=request)
    assert (again.status_code, again.json()) == (200, {"version": 3}), again.text
    assert _reasons(studio, record) == [("written",), ("login",), ("written",)]
    assert studio.rows("SELECT sealed FROM hub.subscription_address_head WHERE record_id = %s", record) == [
        (item["sealed"],)
    ]


def test_an_owners_upload_of_another_account_clears_and_of_the_same_keeps(desk: Any) -> None:
    # The second review of #2312, finding 3: the owner's own upload of the primary record
    # (`PUT /v1/me/credentials/claude_subscription`) that names another account - or none - replaces the account, so
    # its stored addresses end with the write; an upload of the account the stored version holds keeps them
    studio = Studio(desk)
    scene = studio.scene
    owner = scene.admin

    def upload(version: int, ref: str | None) -> Any:
        stored = desk.stored(owner, "claude_subscription")
        record_id = str(stored[0][0]) if stored else None
        body = {"token": f"login-{version}", "email": None, "kind": "login_token"}
        record = desk.record(owner, "claude_subscription", version=version, body=body, record_id=record_id)
        payload: dict[str, Any] = {"record": record, "expected_version": version - 1}
        if ref is not None:
            payload["account_ref"] = ref
        response = owner.browser.put("/v1/me/credentials/claude_subscription", json=payload)
        assert response.status_code == 200, response.text
        return str(record["header"]["id"])

    first, other = "a" * 64, "b" * 64
    primary = upload(1, first)
    _wrote(_write(owner, primary, _sealed(studio, primary, "own@example.com")))
    upload(2, first)
    assert _reasons(studio, primary) == [("written",)]
    upload(3, other)
    assert _reasons(studio, primary) == [("written",), ("login",)]
    _wrote(_write(owner, primary, _sealed(studio, primary, "other@example.com"), version=3))
    upload(4, None)
    assert _reasons(studio, primary) == [("written",), ("login",), ("written",), ("login",)]


def test_the_reasons_without_an_address(desk: Any) -> None:
    studio = Studio(desk)
    scene = studio.scene
    person, outsider = str(scene.admin.id), str(uuid7())
    mine = _record(studio, person, "user")
    pooled = _record(studio, outsider, "user")
    with studio.hub.pool.connection() as connection, connection.transaction():
        found = addresses.annotate(
            connection,
            [
                addresses.Wanted(mine, person, (studio.org,)),
                # Limit 2: the owner of a pooled record is no member of the reader's organization
                addresses.Wanted(pooled, outsider, (studio.org,)),
                addresses.Wanted(mine, person, ()),
            ],
        )
    assert [item["missing"] for item in found] == ["owner", "outside", "outside"]
    assert all(item["sealed"] is None for item in found)
    assert _write(scene.admin, mine, _sealed(studio, mine)).status_code == 200
    with studio.hub.pool.connection() as connection, connection.transaction():
        addresses.clear_for_login(connection, UUID(mine), studio.hub.clock())
        [cleared] = addresses.annotate(connection, [addresses.Wanted(mine, person, (studio.org,))])
    assert cleared == {"sealed": None, "missing": "owner_login"}


def test_a_pool_owner_who_left_shows_no_stored_address_and_another_operator_does_not_repair_it(desk: Any) -> None:
    # finding 4 of the second review of #2312: a stored address no longer wins once its writer left the organization
    studio = Studio(desk)
    scene = studio.scene
    owner = str(scene.reader.id)
    pooled = _record(studio, owner, "user")
    _released(studio, pooled, owner, pool=True, orgs=[])
    item = _sealed(studio, pooled, "pool@example.com")
    _wrote(_write(scene.reader, pooled, item))

    def annotated() -> dict[str, Any]:
        with studio.hub.pool.connection() as connection, connection.transaction():
            [found] = addresses.annotate(connection, [addresses.Wanted(pooled, owner, (studio.org,))])
        return found

    # while the pool's owner is a member, the address it stored is the row's
    assert annotated() == {"sealed": item, "missing": None}
    # the owner leaves: nobody of the organization can replace that address any more, so it is never shown
    studio.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 1000 WHERE org_id = %s AND principal_id = %s",
        studio.org,
        owner,
    )
    assert annotated() == {"sealed": None, "missing": "outside"}
    # another member - an operator joining or any other - does not repair it: only the subscription's own owner can
    # store it, so the reason stays and its step names that owner
    other = str(scene.admin.id)
    assert studio.rows(
        "SELECT 1 FROM hub.org_member WHERE org_id = %s AND principal_id = %s AND removed_seq IS NULL",
        studio.org,
        other,
    ) == [(1,)]
    assert annotated() == {"sealed": None, "missing": "outside"}


def test_an_ended_address_names_the_record_without_one(desk: Any) -> None:
    # finding 5 of the second review of #2312: a verified record that names no address is told apart from a login's
    # clear
    studio = Studio(desk)
    scene = studio.scene
    person = str(scene.admin.id)
    mine = _record(studio, person, "user")
    _wrote(_write(scene.admin, mine, _sealed(studio, mine)))
    _wrote(_write(scene.admin, mine, {"org_id": studio.org, "epoch": _epoch(studio), "sealed": None}))
    with studio.hub.pool.connection() as connection, connection.transaction():
        [ended] = addresses.annotate(connection, [addresses.Wanted(mine, person, (studio.org,))])
    assert ended == {"sealed": None, "missing": "absent"}
    # a new address of the record replaces the end
    item = _sealed(studio, mine, "again@example.com")
    _wrote(_write(scene.admin, mine, item))
    with studio.hub.pool.connection() as connection, connection.transaction():
        [found] = addresses.annotate(connection, [addresses.Wanted(mine, person, (studio.org,))])
    assert found == {"sealed": item, "missing": None}


def test_the_removed_event_kind_is_refused(desk: Any) -> None:
    # the event kind `subscription.address` of #2260 is gone (ADR-1892 section 6c as amended): a client that still
    # writes it or names it in a read gets the answer of a kind the matrix does not have; the fixture
    # `contracts/fixtures/api/events-post.request/invalid/removed-kind-subscription-address.json` refuses its form
    studio = Studio(desk)
    scene = studio.scene
    ours = _record(studio, studio.org, "org")
    event = scene.org_event(scene.admin, "subscription.address", wg="", task="", ref=ours)
    refused = scene.post(scene.admin, event, extensions=UNCHECKED)
    assert (refused.status_code, refused.json()["error"]) == (400, "kind_not_allowed"), refused.text
    read = scene.reader.browser.get(
        f"/v1/scopes/{studio.org}/events?kinds=subscription.address&limit=10", extensions=UNCHECKED
    )
    assert read.status_code == 400, read.text


def test_the_table_is_append_only_for_the_writer(desk: Any) -> None:
    studio = Studio(desk)
    ours = _record(studio, studio.org, "org")
    assert _write(studio.scene.admin, ours, _sealed(studio, ours)).status_code == 200
    # the hub's role lacks the privilege, and the trigger refuses it for the owner
    # (`tests/platform/hub/db/test_append_only.py`)
    with pytest.raises(psycopg.Error):
        studio.execute("DELETE FROM hub.subscription_address WHERE record_id = %s", ours)
    assert studio.rows("SELECT count(*) FROM hub.subscription_address WHERE record_id = %s", ours) == [(1,)]


def _measured(method: str, route: str, call: Callable[[], object]) -> tuple[float, float]:
    """One call measured at the client and at the hub: the hub's own figure of the route (`agent_hub.http.timing`, the
    measure of ADR-1191), started anew before the call."""
    TIMINGS.snapshot(interval=True)
    TIMINGS.written()
    started = time.perf_counter()
    call()
    client = time.perf_counter() - started
    hub = [found.largest for found in TIMINGS.snapshot().routes if (found.method, found.route) == (method, route)]
    assert hub, f"the hub measured no {method} {route}"
    return client, max(hub)


HISTORY = 10
"""Earlier addresses of each record: far more than a record gathers (a login with a new account, a rotation)."""


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_address_calls_answer_within_100_ms(desk: Any, owner: Any) -> None:
    studio = Studio(desk)
    scene, admin = studio.scene, studio.scene.admin
    _first_key(studio)
    _job, ids = _seed(studio)
    epoch = _epoch(studio)
    text = "A" * 495 + "w"
    # every record released to the organization, with `HISTORY` earlier addresses and a current one (seeded through
    # the owner's connection, outside the hub's statements)
    with owner.transaction():
        owner.execute(
            "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)"
            " SELECT r, %s, false, %s, now() FROM unnest(%s::uuid[]) r",
            (studio.org, Jsonb([studio.org]), ids),
        )
        owner.execute(
            "INSERT INTO hub.subscription_address (record_id, org_id, epoch, sealed, reason, author_id, written_at)"
            " SELECT r, %s, %s, %s, 'written', %s, now() FROM unnest(%s::uuid[]) r, generate_series(0, %s) i",
            (studio.org, epoch, text, admin.id, ids, HISTORY),
        )
    owner.execute("ANALYZE hub.subscription_address")
    owner.execute("ANALYZE hub.subscription_address_head")
    figures: dict[str, float] = {}
    at_hub: dict[str, float] = {}
    base = f"/v1/orgs/{studio.org}/subscriptions"
    item = {"org_id": studio.org, "epoch": epoch, "sealed": text}
    [(version,)] = studio.rows("SELECT version FROM hub.credential WHERE id = %s", ids[0])
    calls = {
        "GET /v1/me/subscriptions?shared=brief (200 shared rows with addresses)": (
            "GET",
            "/v1/me/subscriptions",
            lambda: status(scene.reader.browser.get("/v1/me/subscriptions?shared=brief"), 200),
        ),
        "GET /v1/me/subscriptions (200 shared rows, own addresses)": (
            "GET",
            "/v1/me/subscriptions",
            lambda: status(admin.browser.get("/v1/me/subscriptions"), 200),
        ),
        "GET /v1/orgs/{org}/subscriptions?records=sealed (200 records with addresses)": (
            "GET",
            "/v1/orgs/{org}/subscriptions",
            lambda: status(admin.browser.get(f"{base}?records=sealed"), 200),
        ),
        "PUT /v1/subscriptions/{id}/addresses": (
            "PUT",
            "/v1/subscriptions/{id}/addresses",
            lambda: status(_write(admin, ids[0], item, version=int(version)), 200),
        ),
    }
    for name, (method, route, call) in calls.items():
        for _ in range(TRIES):
            client, hub = _measured(method, route, call)
            figures[name], at_hub[name] = max(figures.get(name, 0.0), client), max(at_hub.get(name, 0.0), hub)
    # the three statements of `annotate` for the most entries of one session (`SERVED_MAX`), as `served` runs them for
    # `GET /v1/sessions/{session}` and the consumption of a task: measured at the statements, the route's other reads
    # are unchanged
    wanted = [addresses.Wanted(ids[index % len(ids)], studio.org, (studio.org,)) for index in range(SERVED_MAX)]
    for _ in range(TRIES):
        with studio.hub.pool.connection() as connection, connection.transaction():
            started = time.perf_counter()
            found = addresses.annotate(connection, wanted)
            seconds = time.perf_counter() - started
        assert all(entry["sealed"] is not None for entry in found)
        name = f"annotate ({SERVED_MAX} served entries)"
        figures[name] = max(figures.get(name, 0.0), seconds)
    # the clear of a login, inside the route's transaction
    for rid in ids[:TRIES]:
        with studio.hub.pool.connection() as connection, connection.transaction():
            started = time.perf_counter()
            addresses.clear_for_login(connection, UUID(rid), studio.hub.clock())
            seconds = time.perf_counter() - started
        figures["clear_for_login"] = max(figures.get("clear_for_login", 0.0), seconds)
    report(figures)
    report({f"{name} at the hub": seconds for name, seconds in at_hub.items()})
    # every call at the hub (ADR-1191's measure) and at the client, and every statement group (ADR-1191: no call
    # unasserted)
    assert all(seconds < BOUND for seconds in [*figures.values(), *at_hub.values()]), (figures, at_hub)
