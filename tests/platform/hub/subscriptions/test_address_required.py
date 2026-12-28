"""U-HUB-subscriptions, ADR-1892 section 6e (order of 2026-12-27: a subscription without its stored address is
technically impossible): the database refuses a subscription record without its sealed address whoever writes it, every
route that creates, logs in or moves one refuses the write with the reason `address_required` and stores nothing, and
one write stores the record together with the addresses its readers see, so a new record shows its address in the first
answer that names it. No fixture completes an address here."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from tests.platform.hub import subscription_addresses as scenes
from tests.platform.hub.credentials.test_device import program_device
from tests.platform.hub.github.support import Studio
from tests.platform.hub.subscriptions.test_org_owned import _first_key, _online
from tests.platform.hub.subscriptions.test_org_program_subscription import _login
from tests.platform.hub.subscriptions.test_org_program_subscription import _record as _program_record
from tests.platform.hub.subscriptions.test_subscription_address import (
    _keyed,
    _login_body,
    _login_request,
    _org_sealed,
    _reasons,
    _sealed,
    _shared,
)
from tests.platform.kind_cases import each_kind

ALONE = {"addressed": False}
"""A request the test client sends as it is (`subscription_addresses.addressed`)."""
OWN = scenes.own_address()
Json = dict[str, Any]


@pytest.fixture(autouse=True)
def _no_fixture(hub_config: Any, owner: Any) -> None:
    del hub_config  # it installs them
    scenes.without_fixtures(owner)


def _refused(response: Any, pointer: str) -> None:
    found = (response.status_code, response.json())
    detail = {"pointers": [pointer], "reason": "address_required"}
    assert found == (400, {"error": "request_invalid", "detail": detail}), response.text


def _version(studio: Studio, record: str) -> list[tuple[Any, ...]]:
    return studio.rows("SELECT version FROM hub.credential WHERE id = %s", record)


@each_kind()
def test_the_database_refuses_a_subscription_without_its_address(desk: Any, subscription_kind: str) -> None:
    studio = Studio(desk)
    user = studio.scene.writer.id
    insert = (
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, created_at,"
        " is_primary, address, address_epoch, address_legacy)"
        " VALUES (%s, %s, %s, 1, 1, '{}', %s, %s, now(), now(), true, %s, %s, %s)"
    )
    ciphertext, record = (bytes(40), bytes(64)), str(uuid7())
    # none, only one half of it, one of another length, and the mark of a record from before on a new one
    wrong = (
        (None, None, False),
        (scenes.SEALED, None, False),
        (None, 1, False),
        ("A" * 40, 1, False),
        (None, None, True),
    )
    for address in wrong:
        with pytest.raises(psycopg.errors.CheckViolation):
            studio.execute(insert, record, user, subscription_kind, *ciphertext, *address)
    studio.execute(insert, record, user, subscription_kind, *ciphertext, scenes.SEALED, 1, False)
    # a stored address never ends
    gone = "address = NULL, address_epoch = NULL"
    for ended in (gone, f"{gone}, address_legacy = true"):
        with pytest.raises(psycopg.errors.CheckViolation):
            studio.execute(f"UPDATE hub.credential SET {ended} WHERE id = %s", record)
    # a record of another kind holds none
    with pytest.raises(psycopg.errors.CheckViolation):
        studio.execute(insert, str(uuid7()), user, "github", *ciphertext, scenes.SEALED, 1, False)


@each_kind()
def test_an_organizations_new_record_is_stored_only_with_both_addresses(desk: Any, subscription_kind: str) -> None:
    studio = Studio(desk)
    admin = studio.scene.admin
    _keyed(studio)
    record = str(uuid7())
    url = f"/v1/subscriptions/{record}"
    sealed = _org_sealed(studio, subscription_kind, record, 1, admin)
    body: Json = {"record": sealed, "expected_version": 0, "org_id": studio.org}
    item = _sealed(studio, record)
    _refused(admin.browser.put(url, json=body, extensions=ALONE), "/address")
    _refused(admin.browser.put(url, json={**body, "addresses": [item]}, extensions=ALONE), "/address")
    _refused(admin.browser.put(url, json={**body, "address": OWN}, extensions=ALONE), "/addresses")
    assert _version(studio, record) == []
    assert _reasons(studio, record) == []
    # an address sealed under another key than the record's
    wrong = admin.browser.put(url, json={**body, "address": {**OWN, "epoch": 2}, "addresses": [item]}, extensions=ALONE)
    assert (wrong.status_code, wrong.json()["detail"]) == (400, {"pointers": ["/address/epoch"]}), wrong.text
    stored = admin.browser.put(url, json={**body, "address": OWN, "addresses": [item]}, extensions=ALONE)
    assert (stored.status_code, stored.json()) == (200, {"version": 1}), stored.text
    listed = admin.browser.get(f"/v1/orgs/{studio.org}/subscriptions?records=sealed").json()["addresses"]
    [entry] = [found for found in listed if found["id"] == record]
    assert (entry["address"], entry["owner_due"], entry["sealed"], entry["due"]) == (OWN, False, [item], [])
    # another name or note of the same account keeps what is stored
    renamed = {"record": _org_sealed(studio, subscription_kind, record, 2, admin, name="Other"), "expected_version": 1}
    kept = admin.browser.put(url, json=renamed, extensions=ALONE)
    assert (kept.status_code, kept.json()) == (200, {"version": 2}), kept.text
    assert _reasons(studio, record) == [("written",)]


@each_kind()
def test_a_persons_shared_record_shows_its_address_in_the_first_answer_that_names_it(
    desk: Any, subscription_kind: str
) -> None:
    studio = Studio(desk)
    admin, reader = studio.scene.admin, studio.scene.reader
    record = str(uuid7())
    sealed = desk.record(admin, subscription_kind, record_id=record, body=_login_body(subscription_kind))
    use = {"pool": False, "orgs": [studio.org]}
    body: Json = {"record": sealed, "expected_version": 0, "use": use}
    item = _sealed(studio, record)
    _refused(admin.browser.put(f"/v1/subscriptions/{record}", json=body, extensions=ALONE), "/address")
    # released to an organization it brings no address for
    named = {**body, "address": OWN}
    _refused(admin.browser.put(f"/v1/subscriptions/{record}", json=named, extensions=ALONE), "/addresses")
    assert _version(studio, record) == []
    assert _shared(reader, record) is None
    stored = admin.browser.put(f"/v1/subscriptions/{record}", json={**named, "addresses": [item]}, extensions=ALONE)
    assert stored.status_code == 200, stored.text
    assert studio.rows("SELECT address FROM hub.credential WHERE id = %s", record) == [(scenes.SEALED,)]
    assert studio.rows("SELECT sealed FROM hub.subscription_address_head WHERE record_id = %s", record) == [
        (item["sealed"],)
    ]


@each_kind()
def test_a_use_that_newly_names_an_organization_brings_its_address(desk: Any, subscription_kind: str) -> None:
    studio = Studio(desk)
    admin = studio.scene.admin
    record = str(uuid7())
    url = f"/v1/subscriptions/{record}"

    def write(version: int, orgs: list[str], **extra: Any) -> Any:
        login = _login_body(subscription_kind, name=f"Seat {version}")
        sealed = desk.record(admin, subscription_kind, record_id=record, version=version, body=login)
        body = {"record": sealed, "expected_version": version - 1, "use": {"pool": False, "orgs": orgs}, **extra}
        return admin.browser.put(url, json=body, extensions=ALONE)

    assert write(1, [], address=OWN).status_code == 200
    _refused(write(2, [studio.org]), "/addresses")
    item = _sealed(studio, record)
    assert write(2, [studio.org], addresses=[item]).status_code == 200
    # named already: nothing to bring, and an organization the user is no member of releases nothing
    assert write(3, [studio.org, str(uuid7())]).status_code == 200
    assert _reasons(studio, record) == [("written",)]


@each_kind()
def test_a_repeat_of_the_stored_record_that_newly_names_an_organization_brings_its_address(
    desk: Any, subscription_kind: str
) -> None:
    """The same bytes again write no version, but their use counts: it releases the record to nobody without the
    address, and a repeat of the whole write stays one write."""
    studio = Studio(desk)
    admin = studio.scene.admin
    record = str(uuid7())
    login = _login_body(subscription_kind, name="Seat")
    sealed = desk.record(admin, subscription_kind, record_id=record, version=1, body=login)

    def write(orgs: list[str], **extra: Any) -> Any:
        body = {"record": sealed, "expected_version": 0, "use": {"pool": False, "orgs": orgs}, "address": OWN, **extra}
        return admin.browser.put(f"/v1/subscriptions/{record}", json=body, extensions=ALONE)

    def used() -> list[Any]:
        return [row[0] for row in studio.rows("SELECT orgs FROM hub.subscription_use WHERE credential_id = %s", record)]

    assert write([]).status_code == 200
    _refused(write([studio.org]), "/addresses")
    assert used() == []
    item = _sealed(studio, record)
    for _again in range(2):
        assert write([studio.org], addresses=[item]).status_code == 200
        assert used() == [[studio.org]]
        assert _reasons(studio, record) == [("written",)]
    assert _version(studio, record) == [(1,)]


@each_kind()
def test_an_upload_of_the_users_own_record_needs_the_address_every_time(desk: Any, subscription_kind: str) -> None:
    studio = Studio(desk)
    user = studio.scene.writer
    url = f"/v1/me/credentials/{subscription_kind}"
    body = _login_body(subscription_kind)
    first = desk.record(user, subscription_kind, body=body)
    record = str(first["header"]["id"])
    _refused(user.browser.put(url, json={"record": first, "expected_version": 0}, extensions=ALONE), "/address")
    assert _version(studio, record) == []
    item = _sealed(studio, record)
    named = {"record": first, "expected_version": 0, "address": OWN, "addresses": [item]}
    assert user.browser.put(url, json=named, extensions=ALONE).status_code == 200
    assert _reasons(studio, record) == [("written",)]
    # the next upload may be another account's: it names its own
    second = desk.record(user, subscription_kind, body=body, record_id=record, version=2)
    _refused(user.browser.put(url, json={"record": second, "expected_version": 1}, extensions=ALONE), "/address")
    assert _version(studio, record) == [(1,)]


@each_kind()
def test_a_login_on_a_device_is_stored_only_with_both_addresses(desk: Any, subscription_kind: str) -> None:
    studio = Studio(desk)
    scene = studio.scene
    _keyed(studio)
    _online(studio, scene.device)
    client = desk.client(scene.device)
    record = str(uuid7())
    url = f"/v1/device/subscriptions/{record}"
    body: Json = {
        "owner_id": studio.org,
        "record": _org_sealed(studio, subscription_kind, record, 1, scene.device),
        "expected_version": 0,
        "request_id": _login_request(studio, subscription_kind, record),
    }
    item = _sealed(studio, record)
    _refused(client.put(url, json=body, extensions=ALONE), "/address")
    _refused(client.put(url, json={**body, "address": OWN}, extensions=ALONE), "/addresses")
    assert _version(studio, record) == []
    stored = client.put(url, json={**body, "address": OWN, "addresses": [item]}, extensions=ALONE)
    assert (stored.status_code, stored.json()) == (200, {"version": 1}), stored.text
    # the device's renewal is the same account
    renewed = {
        "owner_id": studio.org,
        "record": _org_sealed(studio, subscription_kind, record, 2, scene.device, token="renewed"),
        "expected_version": 1,
    }
    kept = client.put(url, json=renewed, extensions=ALONE)
    assert (kept.status_code, kept.json()) == (200, {"version": 2}), kept.text
    assert _reasons(studio, record) == [("written",)]
    # a write without a request that names an address names the account anew (a pool secret of another account)
    other = {
        "owner_id": studio.org,
        "record": _org_sealed(studio, subscription_kind, record, 3, scene.device, token="other"),
        "expected_version": 2,
        "address": {"epoch": 1, "sealed": "B" * 496},
    }
    _refused(client.put(url, json=other, extensions=ALONE), "/addresses")
    named = client.put(url, json={**other, "addresses": [_sealed(studio, record)]}, extensions=ALONE)
    assert (named.status_code, named.json()) == (200, {"version": 3}), named.text
    assert _reasons(studio, record) == [("written",), ("login",), ("written",)]


def test_a_login_of_the_second_program_on_a_device_is_stored_only_with_both_addresses(desk: Any) -> None:
    # the organization's primary record, which only the second program has
    studio = Studio(desk)
    scene = studio.scene
    _first_key(studio)
    program_device(desk, scene.device)
    client = desk.client(scene.device)
    record = _program_record(studio, scene.device)
    found = str(record["header"]["id"])
    url = f"/v1/device/credentials/{studio.org}/openai_subscription"
    body: Json = {"record": record, "expected_version": 0, "request_id": _login(studio, scene.admin)}
    item = _sealed(studio, found)
    _refused(client.put(url, json=body, extensions=ALONE), "/address")
    _refused(client.put(url, json={**body, "address": OWN}, extensions=ALONE), "/addresses")
    assert _version(studio, found) == []
    stored = client.put(url, json={**body, "address": OWN, "addresses": [item]}, extensions=ALONE)
    assert (stored.status_code, stored.json()) == (200, {"version": 1}), stored.text
    assert _reasons(studio, found) == [("written",)]


@each_kind()
def test_a_record_that_moves_to_an_organization_brings_the_addresses_of_its_new_owner(
    desk: Any, subscription_kind: str
) -> None:
    studio = Studio(desk)
    admin = studio.scene.admin
    _keyed(studio)
    record, job = str(uuid7()), str(uuid7())
    mine = desk.record(admin, subscription_kind, record_id=record, body=_login_body(subscription_kind))
    first = {"record": mine, "expected_version": 0, "address": OWN, "addresses": [_sealed(studio, record)]}
    assert admin.browser.put(f"/v1/subscriptions/{record}", json=first, extensions=ALONE).status_code == 200
    start = {"id": job, "direction": "to_org", "filter": "", "subscriptions": [record]}
    assert admin.browser.post(f"/v1/orgs/{studio.org}/subscription-transfers", json=start).status_code == 200
    url = f"/v1/orgs/{studio.org}/subscription-transfers/{job}/items/{record}"
    body: Json = {"record": _org_sealed(studio, subscription_kind, record, 2, admin), "expected_version": 1}
    _refused(admin.browser.put(url, json=body, extensions=ALONE), "/address")
    _refused(admin.browser.put(url, json={**body, "address": OWN}, extensions=ALONE), "/addresses")
    assert studio.rows("SELECT owner_id::text, version FROM hub.credential WHERE id = %s", record) == [(admin.id, 1)]
    other = "B" * 496
    item = _sealed(studio, record)
    moved = {**body, "address": {"epoch": 1, "sealed": other}, "addresses": [item]}
    done = admin.browser.put(url, json=moved, extensions=ALONE)
    assert (done.status_code, done.json()) == (200, {"state": "done", "version": 2}), done.text
    assert studio.rows("SELECT owner_id, address FROM hub.credential WHERE id = %s", record) == [
        (UUID(studio.org), other)
    ]
    assert _reasons(studio, record) == [("written",), ("login",), ("written",)]
