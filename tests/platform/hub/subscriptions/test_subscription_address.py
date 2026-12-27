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
import threading
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import b64u_decode, b64u_encode, canonical
from agent_hub.crypto.ids import uuid7
from agent_hub.crypto.subaddress import open_address, seal_address
from agent_hub.errors import HubError
from agent_hub.http.timing import TIMINGS
from agent_hub.subscriptions import addresses
from agent_hub.subscriptions.sessions import SERVED_MAX
from tests.platform.hub.credentials.login_timing import BOUND, TRIES, report, status
from tests.platform.hub.credentials.test_device import program_device
from tests.platform.hub.github.support import Studio
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.subscriptions.outcome_support import FAILED, measured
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
    """A stored subscription record of `owner` (only its owner matters here): a header and a ciphertext of the form of
    `contracts/common.json` (`credential_header`), so every answer that carries it passes its contract, under a key
    nobody holds, and the placeholder signature `PLACEHOLDER_SIG` a test's client names as the record it opened."""
    record = str(uuid7())
    sealed = studio.desk.record(
        Actor(owner, owner_kind, studio.scene.admin.identity),
        kind,
        record_id=record,
        author=studio.scene.admin,
        key=secrets.token_bytes(32),
        body={},
    )
    studio.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, owner_kind,"
        " created_at, is_primary) VALUES (%s, %s, %s, 1, 1, %s, %s, %s, now(), %s, now(), %s)",
        record,
        owner,
        kind,
        canonical(sealed["header"]).decode("ascii"),
        b64u_decode(sealed["ct"]),
        bytes(64),
        owner_kind,
        kind != "claude_subscription",
    )
    measured(studio.execute, record)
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
    measured(studio.execute, record)


def _sealed(studio: Studio, record: str, email: str = "team@example.com") -> dict[str, Any]:
    epoch = _epoch(studio)
    text = seal_address(ORG_KEY, org_id=studio.org, epoch=epoch, record_id=record, email=email)
    return {"org_id": studio.org, "epoch": epoch, "sealed": text}


PLACEHOLDER_SIG = b64u_encode(bytes(64))
"""The signature of a placeholder record of `_record`."""


def _sig(studio: Studio, record: str) -> str:
    """The signature of the stored version of `record`: the one a client that opened that version names."""
    [(sig,)] = studio.rows("SELECT sig FROM hub.credential WHERE id = %s", record)
    return b64u_encode(bytes(sig))


def _write(
    caller: Any, record: str, *items: dict[str, Any], version: int = 1, sig: str = PLACEHOLDER_SIG, **options: Any
) -> Any:
    """`PUT /v1/subscriptions/{id}/addresses` of the addresses `items` of the record the caller opened: version
    `version` with the signature `sig`."""
    body = {"version": version, "sig": sig, "addresses": list(items)}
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
    written = _write(scene.admin, ours, item)
    assert (written.status_code, written.json()) == (200, {"written": 1, "unchanged": 0}), written.text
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
    # a text of the sealed length that is no b64u (sent past the harness's own check of the body): the route's body
    # pattern (`AddressBody`) refuses it before the write runs; the write's own check is the direct test below
    bad = {**item, "sealed": "=" * 496}
    assert _write(scene.admin, ours, bad, extensions=UNCHECKED).status_code == 400
    # a body without the opened version
    unversioned = scene.admin.browser.put(
        f"/v1/subscriptions/{ours}/addresses", json={"addresses": [item]}, extensions=UNCHECKED
    )
    assert unversioned.status_code == 400, unversioned.text
    # an unknown record and a record of another kind
    assert _write(scene.admin, str(uuid7()), item).status_code == 404
    # (the caller's own `mailbox` record: an organization owns no record of that kind, `credential_org_check`)
    assert _write(scene.admin, _record(studio, str(scene.admin.id), "user", "mailbox"), item).status_code == 404
    assert studio.rows("SELECT count(*) FROM hub.subscription_address WHERE record_id = %s", ours) == [(0,)]


@pytest.mark.parametrize(
    "sealed",
    ["=" * 496, "A" * 495, "A" * 500, "\u00e9" * 496],
    ids=["no-b64u", "short", "long", "not-ascii"],
)
def test_the_write_itself_refuses_a_sealed_text_that_does_not_decode_to_the_sealed_length(
    desk: Any, sealed: str
) -> None:
    # Review 2 of #2355 at 5311fe6: the route's pattern refuses such a text first, so the write's own check
    # (`addresses._sealed_valid`, defence in depth) is called directly: an admin of the organization, the version and
    # signature of the stored record and the current epoch - only the sealed text is wrong
    studio = Studio(desk)
    ours = _record(studio, studio.org, "org")
    item = _sealed(studio, ours)
    admin = UUID(str(studio.scene.admin.id))
    opened = addresses.Opened(1, bytes(64))

    def write(text: str) -> int:
        with studio.hub.pool.connection() as connection, connection.transaction():
            items = [(item["org_id"], item["epoch"], text)]
            return addresses.write(connection, UUID(ours), admin, opened, items, now=studio.hub.clock()).written

    with pytest.raises(HubError) as refused:
        write(sealed)
    assert (refused.value.code, refused.value.detail) == ("request_invalid", {"pointers": ["/addresses/0/sealed"]})
    assert _reasons(studio, ours) == []
    # the same write with the sealed text of the address is stored: nothing else of it was wrong
    assert write(item["sealed"]) == 1
    assert _reasons(studio, ours) == [("written",)]


def test_a_login_with_a_new_account_clears_the_stored_addresses(desk: Any) -> None:
    # Limit 1 of ADR-1892 section 6c: the device of a login holds no member key; the route clears the addresses in the
    # transaction of the record's write (`routes.put_device_subscription`), and renewals keep them
    studio = Studio(desk)
    scene = studio.scene
    ours = _record(studio, studio.org, "org")
    _released(studio, ours, studio.org)
    item = _sealed(studio, ours)
    assert _write(scene.admin, ours, item).status_code == 200
    with studio.hub.pool.connection() as connection, connection.transaction():
        addresses.clear_for_login(connection, UUID(ours), studio.hub.clock())
    assert _shared(scene.reader, ours) == {"sealed": None, "missing": "admins_login"}
    listed = scene.admin.browser.get(f"/v1/orgs/{studio.org}/subscriptions?records=sealed")
    assert listed.status_code == 200, listed.text
    [due] = [entry for entry in listed.json()["addresses"] if entry["id"] == ours]
    assert (due["sealed"], due["due"]) == ([], [studio.org])
    # a second clear appends nothing: only a sealed address is cleared
    with studio.hub.pool.connection() as connection, connection.transaction():
        addresses.clear_for_login(connection, UUID(ours), studio.hub.clock())
    assert studio.rows("SELECT count(*) FROM hub.subscription_address WHERE record_id = %s", ours) == [(2,)]
    # the admin's next visit writes the new one; it is the current one again
    item = _sealed(studio, ours, "new@example.com")
    assert _write(scene.admin, ours, item).status_code == 200
    assert _shared(scene.reader, ours) == {"sealed": item, "missing": None}
    # the table keeps every row (KONZEPT E-66)
    assert studio.rows("SELECT count(*) FROM hub.subscription_address WHERE record_id = %s", ours) == [(3,)]


def _reasons(studio: Studio, record: str) -> list[tuple[Any, ...]]:
    return studio.rows("SELECT reason FROM hub.subscription_address WHERE record_id = %s ORDER BY id", record)


def _device_login(studio: Studio, record_id: str, expected: int) -> Any:
    """A login of the organization's subscription on the scene's device (`claude.login` of the admin, answered with
    `PUT /v1/device/subscriptions/{id}`); the answer."""
    return _device_login_request(studio, record_id, expected)[0]


def _device_login_request(
    studio: Studio, record_id: str, expected: int, *, request: str | None = None
) -> tuple[Any, str, dict[str, Any]]:
    """`_device_login`, or its repeat under the same request with the same bytes; the answer, the request ID and the
    record the device stored."""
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
    return studio.desk.client(scene.device).put(f"/v1/device/subscriptions/{record_id}", json=body), request, record


_LOGINS: dict[tuple[str, int], dict[str, Any]] = {}
"""The record bytes of each login version, so a repeat sends the same bytes (an idempotent retry)."""


def test_a_repeat_of_a_login_on_the_subscriptions_route_keeps_the_address_written_since(desk: Any) -> None:
    # The second review of #2312, finding 2, through the route itself (`routes.put_device_subscription`): the login a
    # device stores while answering a request clears the record's addresses; the repeat of that login (the same bytes,
    # the same request) stores no version and keeps the address written since; a renewal keeps it as well
    studio = Studio(desk)
    scene = studio.scene
    _first_key(studio)
    ours = _created(studio)
    _released(studio, ours, studio.org)
    _wrote(_write(scene.admin, ours, _sealed(studio, ours), sig=_sig(studio, ours)))
    answer, request, login = _device_login_request(studio, ours, 1)
    assert (answer.status_code, answer.json()) == (200, {"version": 2}), answer.text
    assert _reasons(studio, ours) == [("written",), ("login",)]
    item = _sealed(studio, ours, "new@example.com")
    _wrote(_write(scene.admin, ours, item, version=2, sig=login["sig"]))
    again, _same, _record_again = _device_login_request(studio, ours, 1, request=request)
    assert (again.status_code, again.json()) == (200, {"version": 2}), again.text
    assert _reasons(studio, ours) == [("written",), ("login",), ("written",)]
    assert _shared(scene.reader, ours) == {"sealed": item, "missing": None}
    _online(studio, scene.device)
    renewed = _org_record(studio, ours, 3, scene.device, _body(token="renewed"))
    body = {"owner_id": studio.org, "record": renewed, "expected_version": 2}
    response = desk.client(scene.device).put(f"/v1/device/subscriptions/{ours}", json=body)
    assert (response.status_code, response.json()) == (200, {"version": 3}), response.text
    assert _shared(scene.reader, ours) == {"sealed": item, "missing": None}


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
    former, opened = _sealed(studio, ours, "former@example.com"), _sig(studio, ours)
    _wrote(_write(scene.admin, ours, former, sig=opened))
    answer = _device_login(studio, ours, 1)
    assert answer.status_code == 200, answer.text
    assert _reasons(studio, ours) == [("written",), ("login",)]
    stale = _write(second, ours, _sealed(studio, ours, "former@example.com"), sig=opened)
    assert (stale.status_code, stale.json()["error"]) == (409, "version_conflict"), stale.text
    assert stale.json()["detail"] == {"expected": 2}
    assert _reasons(studio, ours) == [("written",), ("login",)]
    assert _shared(scene.reader, ours) == {"sealed": None, "missing": "admins_login"}
    # the reloaded client writes the address of the version it opened now
    fresh = _sealed(studio, ours, "new@example.com")
    _wrote(_write(second, ours, fresh, version=2, sig=_sig(studio, ours)))
    assert _shared(scene.reader, ours) == {"sealed": fresh, "missing": None}
    # the first client, still on version 1, can no longer write either
    late = _write(scene.admin, ours, former, sig=opened)
    assert late.status_code == 409, late.text
    assert _shared(scene.reader, ours) == {"sealed": fresh, "missing": None}


def test_a_write_waits_for_a_login_and_for_an_append_to_the_organizations_log(desk: Any, owner: Any) -> None:
    # The second review of #2312, finding 1: a write holds the rows of its organizations and of its record. While a
    # login holds the record (`records.put_identity`, `FOR UPDATE`) or an append to the organization's log holds the
    # organization (`logs.org_row` with `lock`), the write waits for it and stores its address once it is released
    # (read from PostgreSQL, `until_waiting`: no statement waits longer than that read).
    studio = Studio(desk)
    scene = studio.scene
    ours = _record(studio, studio.org, "org")
    item = _sealed(studio, ours)
    held = {
        "SELECT 1 FROM hub.credential WHERE id = %s FOR UPDATE": ours,
        "SELECT 1 FROM hub.org WHERE id = %s FOR UPDATE": studio.org,
    }
    written: list[int] = []

    def attempt() -> None:
        with studio.hub.pool.connection() as connection, connection.transaction():
            opened = addresses.Opened(1, bytes(64))
            items = [(item["org_id"], item["epoch"], item["sealed"])]
            now = studio.hub.clock()
            done = addresses.write(connection, UUID(ours), UUID(str(scene.admin.id)), opened, items, now=now)
            written.append(done.written)

    for count, (statement, target) in enumerate(held.items(), start=1):
        with owner.transaction():
            owner.execute(statement, (target,))
            writer = threading.Thread(target=attempt)
            writer.start()
            until_waiting(studio.hub.pool, what="the write of the record's address")
            assert len(written) == count - 1  # it waits for the held row
        writer.join(20)
        assert len(written) == count
    # the second write waits for its lock as well, then leaves the same address out (finding 9 of #2312's Review 2)
    assert written == [1, 0]
    assert _reasons(studio, ours) == [("written",)]


def test_two_writes_naming_the_organizations_in_opposite_orders_both_complete(desk: Any, owner: Any) -> None:
    # Review 2 of #2372 at 4ca9ea6, finding 2: a write holds its record and its organizations only for share, and the
    # trigger of each row it inserts updates the pair's row of `hub.subscription_address_head`. Two writes of one record
    # that name its organizations in opposite orders insert them by organization (`INSERT`), so they lock the head rows
    # in one order: the second waits for the first instead of a deadlock, both complete, and each head is the newest
    # history row of its pair. A third party holds the head row of the second organization until both writers wait
    # (read from PostgreSQL, `until_waiting`: no statement waits longer than that read); the writer that names the
    # organizations in reverse starts first, so in request order it would take that row before the other one.
    studio = Studio(desk)
    person = studio.scene.admin
    other = desk.world.public_org(person).id
    first, second = sorted([studio.org, other], key=UUID)
    mine = _record(studio, str(person.id), "user")
    opened = addresses.Opened(1, bytes(64))

    def items(email: str, *orgs: str) -> list[tuple[str, int, str | None]]:
        found: list[tuple[str, int, str | None]] = []
        for org in orgs:
            [(epoch,)] = studio.rows(
                "SELECT max(epoch) FROM hub.scope_epoch WHERE scope = 'org' AND scope_id = %s", org
            )
            sealed = seal_address(ORG_KEY, org_id=org, epoch=int(epoch), record_id=mine, email=email)
            found.append((org, int(epoch), sealed))
        return found

    written: dict[str, list[int]] = {"start": [], "reverse": [], "forward": []}
    failures: list[Exception] = []

    def write(name: str, batch: list[tuple[str, int, str | None]]) -> None:
        try:
            with studio.hub.pool.connection() as connection, connection.transaction():
                now = studio.hub.clock()
                done = addresses.write(connection, UUID(mine), UUID(str(person.id)), opened, batch, now=now)
                written[name].append(done.written)
        except (psycopg.Error, HubError) as error:
            failures.append(error)

    write("start", items("start@example.com", first, second))
    held = "SELECT 1 FROM hub.subscription_address_head WHERE record_id = %s AND org_id = %s FOR UPDATE"
    with owner.transaction():
        owner.execute(held, (mine, second))
        reverse = threading.Thread(target=write, args=("reverse", items("one@example.com", second, first)))
        reverse.start()
        until_waiting(studio.hub.pool, what="the write naming the organizations in reverse")
        forward = threading.Thread(target=write, args=("forward", items("two@example.com", first, second)))
        forward.start()
        until_waiting(studio.hub.pool, 2, what="the write naming the organizations in order")
    reverse.join(20)
    forward.join(20)
    assert failures == []
    assert written == {"start": [2], "reverse": [2], "forward": [2]}
    heads = studio.rows(
        "SELECT h.org_id, h.history_id = (SELECT max(a.id) FROM hub.subscription_address a"
        " WHERE a.record_id = h.record_id AND a.org_id = h.org_id)"
        " FROM hub.subscription_address_head h WHERE h.record_id = %s ORDER BY h.org_id",
        mine,
    )
    assert [(str(org), newest) for org, newest in heads] == [(first, True), (second, True)]
    # the items are checked in the order of the request, so a refusal names the item the client sent
    wrong = items("three@example.com", second, first)
    body = [{"org_id": org, "epoch": epoch, "sealed": sealed} for org, epoch, sealed in wrong]
    body[1]["epoch"] = wrong[1][1] + 1
    refused = _write(person, mine, *body)
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"]["pointers"] == ["/addresses/1/epoch"]


def test_a_verified_version_without_an_address_ends_the_stored_one(desk: Any) -> None:
    # The second review of #2312, finding 3: a client whose verified record of the version names no address (a setup
    # token after a new login) ends the stored address with `sealed` null; the hub stores it as a cleared row, as a
    # login does, so every member's row names who writes the next one
    studio = Studio(desk)
    scene = studio.scene
    ours = _record(studio, studio.org, "org")
    _released(studio, ours, studio.org)
    item = _sealed(studio, ours)
    _wrote(_write(scene.admin, ours, item))
    ended = {"org_id": studio.org, "epoch": item["epoch"], "sealed": None}
    # the address was written for this very version: the measuring device had it from the provider, so it stays
    # (ADR-1892 section 6d)
    _wrote(_write(scene.admin, ours, ended), written=0, unchanged=1)
    assert _shared(scene.reader, ours) == {"sealed": item, "missing": None}
    studio.execute("UPDATE hub.credential SET version = 2 WHERE id = %s", ours)
    _wrote(_write(scene.admin, ours, ended, version=2))
    assert studio.rows(
        "SELECT reason, sealed, epoch, author_id FROM hub.subscription_address WHERE record_id = %s ORDER BY id", ours
    ) == [("written", item["sealed"], item["epoch"], UUID(str(scene.admin.id))), ("absent", None, None, None)]
    assert _shared(scene.reader, ours) == {"sealed": None, "missing": "absent"}
    # its epoch is checked as any other: an epoch that is not the current one is refused
    refused = _write(scene.admin, ours, {**ended, "epoch": item["epoch"] + 1}, version=2)
    assert refused.status_code == 400, refused.text


def test_an_owners_upload_of_another_account_clears_and_of_the_same_keeps(desk: Any) -> None:
    # The second review of #2312, finding 3: the owner's own upload of the primary record
    # (`PUT /v1/me/credentials/claude_subscription`) that names another account - or none - replaces the account, so
    # its stored addresses end with the write; an upload of the account the stored version holds keeps them
    studio = Studio(desk)
    owner = studio.scene.admin

    def upload(version: int, ref: str | None) -> str:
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
    _wrote(_write(owner, primary, _sealed(studio, primary, "own@example.com"), sig=_sig(studio, primary)))
    upload(2, first)
    assert _reasons(studio, primary) == [("written",)]
    upload(3, other)
    assert _reasons(studio, primary) == [("written",), ("login",)]
    other_address = _sealed(studio, primary, "other@example.com")
    _wrote(_write(owner, primary, other_address, version=3, sig=_sig(studio, primary)))
    upload(4, None)
    assert _reasons(studio, primary) == [("written",), ("login",), ("written",), ("login",)]


def test_an_owners_upload_of_a_new_version_of_the_second_program_clears_its_addresses(desk: Any) -> None:
    # Review 1 of #2355, finding 3: the owner's own upload of the second program's primary record
    # (`PUT /v1/me/credentials/openai_subscription`) names no account (`account_ref`), so every newly stored version
    # may hold another account and ends the stored addresses with the write; a repeat of the stored bytes keeps them
    studio = Studio(desk)
    owner = studio.scene.admin

    def upload(version: int, record_id: str | None = None, *, repeat: Any = None) -> Any:
        body = {"token": f"t-{version}", "refresh_token": "r", "account_id": f"acc-{version}", "kind": "oauth_login"}
        record = repeat or desk.record(owner, "openai_subscription", version=version, body=body, record_id=record_id)
        payload = {"record": record, "expected_version": record["header"]["version"] - 1}
        response = owner.browser.put("/v1/me/credentials/openai_subscription", json=payload)
        assert response.status_code == 200, response.text
        return record

    first = upload(1)
    primary = str(first["header"]["id"])
    _wrote(_write(owner, primary, _sealed(studio, primary, "own-gpt@example.com"), sig=first["sig"]))
    assert _own_due(owner, primary) == []
    second = upload(2, primary)
    assert _reasons(studio, primary) == [("written",), ("login",)]
    # the owner's client writes the address of the new version; a repeat of the stored bytes writes no version
    _wrote(_write(owner, primary, _sealed(studio, primary, "other-gpt@example.com"), version=2, sig=second["sig"]))
    upload(2, repeat=second)
    assert _reasons(studio, primary) == [("written",), ("login",), ("written",)]


def test_a_record_deleted_and_created_again_with_its_id_and_version_takes_no_delayed_write(desk: Any) -> None:
    # Review 2 of #2355, finding 1: the pair of ID and version restarts when the owner deletes the primary record and
    # creates another account's record under the same ID at version 1. The deletion clears the stored addresses, and
    # a delayed publication or a delayed clear of the former record (its version and its signature) is
    # `409 version_conflict`, so it neither restores the former account's address nor ends the new one.
    studio = Studio(desk)
    owner = studio.scene.admin

    def upload(token: str, record_id: str | None = None) -> dict[str, Any]:
        body = {"token": token, "email": None, "kind": "login_token"}
        record = desk.record(owner, "claude_subscription", version=1, body=body, record_id=record_id)
        response = owner.browser.put(
            "/v1/me/credentials/claude_subscription", json={"record": record, "expected_version": 0}
        )
        assert response.status_code == 200, response.text
        return dict(record)

    former = upload("former-login")
    primary = str(former["header"]["id"])
    _wrote(_write(owner, primary, _sealed(studio, primary, "former@example.com"), sig=former["sig"]))
    # a second client of the owner opened the former record and holds its write
    delayed = _sealed(studio, primary, "former@example.com")
    removed = owner.browser.delete("/v1/me/credentials/claude_subscription")
    assert removed.status_code == 200, removed.text
    assert _reasons(studio, primary) == [("written",), ("login",)]
    again = upload("new-login", primary)
    assert (again["header"]["id"], again["header"]["version"]) == (primary, 1)
    assert again["sig"] != former["sig"]
    # the delayed publication of the former record
    late = _write(owner, primary, delayed, sig=former["sig"])
    assert (late.status_code, late.json()["detail"]) == (409, {"expected": 1}), late.text
    assert _reasons(studio, primary) == [("written",), ("login",)]
    current = _sealed(studio, primary, "new@example.com")
    _wrote(_write(owner, primary, current, sig=again["sig"]))
    # the delayed clear of the former record (it named no address) ends nothing
    ended = {"org_id": studio.org, "epoch": current["epoch"], "sealed": None}
    assert _write(owner, primary, ended, sig=former["sig"]).status_code == 409
    assert _reasons(studio, primary) == [("written",), ("login",), ("written",)]
    own = owner.browser.get("/v1/me/subscriptions").json()["own_addresses"]
    [entry] = [item for item in own if item["id"] == primary]
    assert entry["sealed"] == [current]


def test_a_record_created_again_under_its_id_and_version_finds_an_absent_address_due_again(desk: Any) -> None:
    # Review 2 of #2372 at 3cc55cd, finding 1: the former record named no address, so its head ended as `absent` for
    # version 1. The deletion clears that head as well, so a record created again under the same ID at version 1 is due
    # for its writer and names the login's reason to a reader, never the former record's `absent`. A clear of a head a
    # login already cleared appends nothing.
    studio = Studio(desk)
    owner = studio.scene.admin

    def upload(token: str, record_id: str | None = None) -> dict[str, Any]:
        body = {"token": token, "email": None, "kind": "login_token"}
        record = desk.record(owner, "claude_subscription", version=1, body=body, record_id=record_id)
        response = owner.browser.put(
            "/v1/me/credentials/claude_subscription", json={"record": record, "expected_version": 0}
        )
        assert response.status_code == 200, response.text
        return dict(record)

    former = upload("former-login")
    primary = str(former["header"]["id"])
    ended = {"org_id": studio.org, "epoch": _epoch(studio), "sealed": None}
    _wrote(_write(owner, primary, ended, sig=former["sig"]))
    assert _own_due(owner, primary) == []
    removed = owner.browser.delete("/v1/me/credentials/claude_subscription")
    assert removed.status_code == 200, removed.text
    assert _reasons(studio, primary) == [("absent",), ("login",)]
    again = upload("new-login", primary)
    assert (again["header"]["id"], again["header"]["version"]) == (primary, 1)
    # the writer's list names the organization due, the reader's row the login's reason
    assert _own_due(owner, primary) == [studio.org]
    with studio.hub.pool.connection() as connection, connection.transaction():
        [shown] = addresses.annotate(connection, [addresses.Wanted(primary, owner.id, (studio.org,))])
        addresses.clear_for_login(connection, UUID(primary), studio.hub.clock())
    assert shown == {"sealed": None, "missing": "owner_login"}
    assert _reasons(studio, primary) == [("absent",), ("login",)]
    current = _sealed(studio, primary, "new@example.com")
    _wrote(_write(owner, primary, current, sig=again["sig"]))
    assert _own_due(owner, primary) == []


def test_a_new_sealing_of_the_same_version_and_epoch_repairs_the_stored_one_and_a_repeat_stores_nothing(
    desk: Any,
) -> None:
    # Review 2 of #2372 at 3cc55cd, finding 2: the hub cannot read a sealed text, so a stored one that does not open or
    # names another address is repaired by a write of the same version under the same epoch; only the same sealed text
    # is a repeat (`unchanged`)
    studio = Studio(desk)
    scene = studio.scene
    ours = _record(studio, studio.org, "org")
    wrong = _sealed(studio, ours, "former@example.com")
    _wrote(_write(scene.admin, ours, wrong))
    # the stored text names another address; then one that does not open (another record's sealing, stored directly)
    unreadable = {**wrong, "sealed": _sealed(studio, str(uuid7()))["sealed"]}
    studio.execute(
        "INSERT INTO hub.subscription_address (record_id, org_id, epoch, sealed, reason, author_id, written_at,"
        " record_version) VALUES (%s, %s, %s, %s, 'written', %s, now(), 1)",
        ours,
        studio.org,
        unreadable["epoch"],
        unreadable["sealed"],
        scene.admin.id,
    )
    # the repair of either is a new sealing of the right address at the same version and epoch
    _wrote(_write(scene.admin, ours, _sealed(studio, ours)))
    repair = _sealed(studio, ours)
    _wrote(_write(scene.admin, ours, repair))
    head = "SELECT sealed, epoch, record_version FROM hub.subscription_address_head WHERE record_id = %s"
    assert studio.rows(head, ours) == [(repair["sealed"], repair["epoch"], 1)]
    # the same sealed text again is a repeat
    _wrote(_write(scene.admin, ours, repair), written=0, unchanged=1)
    # another address at the same version and epoch is written
    other = _sealed(studio, ours, "other@example.com")
    _wrote(_write(scene.admin, ours, other))
    assert studio.rows(head, ours) == [(other["sealed"], other["epoch"], 1)]
    assert _reasons(studio, ours) == [("written",)] * 5


def test_the_deletion_of_a_further_subscription_clears_its_addresses(desk: Any) -> None:
    # Review 2 of #2355, finding 1: `DELETE /v1/subscriptions/{id}` clears the addresses in its transaction, so a
    # record created again under the ID shows none of the former record's; a delayed write to the deleted record is
    # `404 not_found`
    studio = Studio(desk)
    scene = studio.scene
    _first_key(studio)
    ours = _created(studio)
    _released(studio, ours, studio.org)
    item = _sealed(studio, ours)
    _wrote(_write(scene.admin, ours, item, sig=_sig(studio, ours)))
    opened = _sig(studio, ours)
    removed = scene.admin.browser.delete(f"/v1/subscriptions/{ours}")
    assert removed.status_code == 200, removed.text
    assert _reasons(studio, ours) == [("written",), ("login",)]
    assert _write(scene.admin, ours, item, sig=opened).status_code == 404


def test_a_publication_during_a_primary_deletion_ends_with_it_and_a_record_created_under_its_id_shows_none(
    desk: Any,
) -> None:
    # Review 2 of #2355 at 6daec3d, finding 1: a publication holds the primary record while its owner deletes it. The
    # deletion waits for the publication's lock and then clears the ID it removed, so the published address ends with
    # the record. A further subscription created later under the retired ID clears an address its history still holds
    # (a deletion before this change) in its own transaction, so the new record never shows the former address.
    studio = Studio(desk)
    owner = studio.scene.admin
    body = {"token": "former-login", "email": None, "kind": "login_token"}
    former = desk.record(owner, "claude_subscription", version=1, body=body)
    stored = owner.browser.put("/v1/me/credentials/claude_subscription", json={"record": former, "expected_version": 0})
    assert stored.status_code == 200, stored.text
    primary = str(former["header"]["id"])
    item = _sealed(studio, primary, "former@example.com")
    outcomes: list[int] = []

    def remove() -> None:
        outcomes.append(owner.browser.delete("/v1/me/credentials/claude_subscription").status_code)

    with studio.hub.pool.connection() as connection, connection.transaction():
        opened = addresses.Opened(1, b64u_decode(former["sig"]))
        items = [(item["org_id"], item["epoch"], item["sealed"])]
        done = addresses.write(connection, UUID(primary), UUID(str(owner.id)), opened, items, now=studio.hub.clock())
        assert done.written == 1
        deletion = threading.Thread(target=remove)
        deletion.start()
        until_waiting(studio.hub.pool, what="the deletion of the primary record")
        assert outcomes == []  # the deletion waits for the publication's lock on the record
    deletion.join(20)
    assert outcomes == [200]
    assert _reasons(studio, primary) == [("written",), ("login",)]
    # an address of the retired ID a deletion before this change left behind
    studio.execute(
        "INSERT INTO hub.subscription_address (record_id, org_id, epoch, sealed, reason, author_id, written_at)"
        " VALUES (%s, %s, %s, %s, 'written', %s, now())",
        primary,
        studio.org,
        item["epoch"],
        item["sealed"],
        str(owner.id),
    )
    new = desk.record(
        owner,
        "claude_subscription",
        version=1,
        body={"token": "new-login", "email": None, "kind": "login_token"},
        record_id=primary,
    )
    created = owner.browser.put(f"/v1/subscriptions/{primary}", json={"record": new, "expected_version": 0})
    assert created.status_code == 200, created.text
    assert _reasons(studio, primary) == [("written",), ("login",), ("written",), ("login",)]
    own = owner.browser.get("/v1/me/subscriptions").json()["own_addresses"]
    [entry] = [found for found in own if found["id"] == primary]
    assert entry["sealed"] == []
    assert studio.org in entry["due"]


def test_a_write_that_waits_for_a_deletion_of_its_record_is_not_found_and_stores_nothing(desk: Any, owner: Any) -> None:
    # Review 2 of #2355 at bc58158: a deletion holds the record's row and has not committed yet. The write passes its
    # read of the record before the locks (`targets`), then waits for that row (`addresses.LOCK_RECORD`); once the
    # deletion commits, the read under the lock finds no record, and the write is `404 not_found` with no row of its
    # own - no publication and no clear after the deletion's clear
    studio = Studio(desk)
    scene = studio.scene
    ours = _record(studio, studio.org, "org")
    _released(studio, ours, studio.org)
    _wrote(_write(scene.admin, ours, _sealed(studio, ours)))
    late = _sealed(studio, ours, "late@example.com")
    outcomes: list[tuple[int, str]] = []

    def publish() -> None:
        response = _write(scene.admin, ours, late)
        outcomes.append((response.status_code, response.json()["error"]))

    with owner.transaction():
        # the deletion of the record as `DELETE /v1/subscriptions/{id}` makes it, its clear in the same transaction
        owner.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", (ours,))
        owner.execute("DELETE FROM hub.credential WHERE id = %s", (ours,))
        addresses.clear_for_login(owner, UUID(ours), studio.hub.clock())
        writer = threading.Thread(target=publish)
        writer.start()
        until_waiting(studio.hub.pool, what="the write of the record's address")
        assert outcomes == []  # the write passed its first read and waits for the deleted row
    writer.join(20)
    assert outcomes == [(404, "not_found")]
    assert _reasons(studio, ours) == [("written",), ("login",)]


def _own_due(owner: Any, record: str) -> list[str]:
    """The organizations the owner's list names the address of `record` due in (`own_addresses`)."""
    own = owner.browser.get("/v1/me/subscriptions").json()["own_addresses"]
    [entry] = [item for item in own if item["id"] == record]
    return list(entry["due"])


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
    assert _write(scene.admin, record, _sealed(studio, record), sig=first["sig"]).status_code == 200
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
    _wrote(_write(scene.admin, record, item, version=3, sig=login["sig"]))
    again = _store(studio, login, 2, request_id=request)
    assert (again.status_code, again.json()) == (200, {"version": 3}), again.text
    assert _reasons(studio, record) == [("written",), ("login",), ("written",)]
    assert studio.rows("SELECT sealed FROM hub.subscription_address_head WHERE record_id = %s", record) == [
        (item["sealed"],)
    ]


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


def test_a_repeated_write_stores_nothing_and_an_absent_address_ends_the_stored_one(desk: Any) -> None:
    # The second review of #2312, findings 5 and 9: a write that repeats the current row of an organization - the same
    # version and sealed text under the same epoch - is left (`unchanged`); a version that names no address ends the
    # stored one (`absent`) once, and only another version makes the organization due again
    studio = Studio(desk)
    scene = studio.scene
    ours = _record(studio, studio.org, "org")
    item = _sealed(studio, ours)
    _wrote(_write(scene.admin, ours, item))
    _wrote(_write(scene.admin, ours, item), written=0, unchanged=1)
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


def test_a_pool_owner_who_left_still_shows_the_stored_address(desk: Any) -> None:
    # ADR-1892 section 6d: the row of a pooled record keeps its address after its owner left the organization, because
    # the measuring device keeps it current for every organization the pool reaches; without a stored one the row says
    # that nobody of the organization can store it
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
    # the owner leaves
    studio.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 1000 WHERE org_id = %s AND principal_id = %s",
        studio.org,
        owner,
    )
    assert annotated() == {"sealed": item, "missing": None}
    # a login ends it: nobody of the organization can store the new one, only the measuring device
    with studio.hub.pool.connection() as connection, connection.transaction():
        addresses.clear_for_login(connection, UUID(pooled), studio.hub.clock())
    assert annotated() == {"sealed": None, "missing": "outside"}


def test_an_ended_address_names_the_record_without_one(desk: Any) -> None:
    # finding 5 of the second review of #2312: a verified record that names no address is told apart from a login's
    # clear, and a new address of the record replaces the end
    studio = Studio(desk)
    scene = studio.scene
    person = str(scene.admin.id)
    mine = _record(studio, person, "user")
    _wrote(_write(scene.admin, mine, _sealed(studio, mine)))
    studio.execute("UPDATE hub.credential SET version = 2 WHERE id = %s", mine)
    _wrote(_write(scene.admin, mine, {"org_id": studio.org, "epoch": _epoch(studio), "sealed": None}, version=2))
    with studio.hub.pool.connection() as connection, connection.transaction():
        [ended] = addresses.annotate(connection, [addresses.Wanted(mine, person, (studio.org,))])
    assert ended == {"sealed": None, "missing": "absent"}
    item = _sealed(studio, mine, "again@example.com")
    _wrote(_write(scene.admin, mine, item, version=2))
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
        owner.cursor().executemany(FAILED, [(rid,) for rid in ids])  # listed only with an outcome
    owner.execute("ANALYZE hub.subscription_address")
    owner.execute("ANALYZE hub.subscription_address_head")
    figures: dict[str, float] = {}
    at_hub: dict[str, float] = {}
    at_client: dict[str, float] = {}
    base = f"/v1/orgs/{studio.org}/subscriptions"
    item = {"org_id": studio.org, "epoch": epoch, "sealed": text}
    [(version, sig)] = studio.rows("SELECT version, sig FROM hub.credential WHERE id = %s", ids[0])
    _online(studio, scene.device)
    device = desk.client(scene.device)
    # the write that changes every address of a record: a new sealing each time, as after a login
    fresh = iter([{**item, "sealed": f"{index:04d}" + text[4:]} for index in range(2 * TRIES)])

    def measured_write() -> None:
        body = {"version": int(version), "sig": b64u_encode(bytes(sig)), "addresses": [next(fresh)]}
        status(device.put(f"/v1/device/subscriptions/{ids[0]}/addresses", json=body), 200)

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
            lambda: status(_write(admin, ids[0], item, version=int(version), sig=b64u_encode(bytes(sig))), 200),
        ),
        "GET /v1/device/subscription-addresses (200 records with addresses)": (
            "GET",
            "/v1/device/subscription-addresses",
            lambda: status(device.get(f"/v1/device/subscription-addresses?owner_id={studio.org}"), 200),
        ),
        "PUT /v1/device/subscriptions/{id}/addresses": (
            "PUT",
            "/v1/device/subscriptions/{id}/addresses",
            measured_write,
        ),
    }
    for name, (method, route, call) in calls.items():
        for _ in range(TRIES):
            client, hub = _measured(method, route, call)
            at_client[name], at_hub[name] = max(at_client.get(name, 0.0), client), max(at_hub.get(name, 0.0), hub)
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
    report({f"{name} at the client": seconds for name, seconds in at_client.items()})
    # every call at the hub, from its hand-over to the last byte of its answer (ADR-1191 section 2), and every statement
    # group; the client's figure is printed only, since the test client checks the answer against its contract after the
    # hub sent it (as in `test_org_owned_timing.py`)
    assert all(seconds < BOUND for seconds in [*figures.values(), *at_hub.values()]), (figures, at_hub)
