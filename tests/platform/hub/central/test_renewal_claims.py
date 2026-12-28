"""U-HUB-central-measurement (ADR-092 section 2; `agent_hub.credentials.claims`): the hub gives one device at a time the
renewal of a subscription login at the provider - the elected one, on exactly the stored version - and lets it write
what it renewed when the election moved meanwhile. One rule for the logins of either agent program, primary and
further."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from agent_hub.credentials.claims import CLAIM_S, FINISH
from agent_hub.crypto.ids import uuid7
from tests.platform.hub.central.test_renewals import (
    KIND,
    PROGRAM_KIND,
    PROGRAM_LOGIN,
    WINDOW,
    device_put,
    further,
    name,
    online,
    pair,
    polls,
)
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.orgs.support import Actor

__all__ = ["pair"]
Json = dict[str, Any]
CLAIMS = "/v1/device/renewal-claims"
Store = Callable[[Desk, Actor], Json]


def _primary(kind: str) -> Store:
    def store(desk: Desk, owner: Actor) -> Json:
        record = desk.record(owner, kind, body=PROGRAM_LOGIN)
        assert desk.put(owner, record, 0).json() == {"version": 1}
        return record

    return store


def _further(kind: str) -> Store:
    return lambda desk, owner: further(desk, owner, kind)


EVERY_LOGIN = pytest.mark.parametrize(
    ("store", "primary"),
    [(_primary(KIND), True), (_further(KIND), False), (_primary(PROGRAM_KIND), True), (_further(PROGRAM_KIND), False)],
    ids=["first-primary", "first-further", "second-primary", "second-further"],
)


def claim(desk: Desk, device: Actor, owner: Actor, record: Json, version: int = 1) -> bool:
    body = {"owner_id": owner.id, "subscription_id": record["header"]["id"], "version": version}
    response = desk.client(device).post(CLAIMS, json=body)
    assert response.status_code == 200, response.text
    return bool(response.json()["claimed"])


def renewed(desk: Desk, device: Actor, owner: Actor, record: Json, version: int, *, primary: bool) -> Any:
    """The device writes its renewal of `record` as `version`."""
    header = record["header"]
    new = desk.record(owner, header["kind"], record_id=header["id"], version=version, author=device, body=PROGRAM_LOGIN)
    if not primary:
        return device_put(desk, device, owner, new, version - 1)
    body = {"record": new, "expected_version": version - 1, "renewal": True}
    return desk.client(device).put(f"/v1/device/credentials/{owner.id}/{header['kind']}", json=body)


def passed(desk: Desk, seconds: float, *here: Actor) -> None:
    """Time passes; the devices `here` stay online."""
    desk.hub.clock.advance(seconds)
    for device in here:
        online(desk, device)


@EVERY_LOGIN
def test_only_the_elected_device_claims_and_only_the_stored_version(
    desk: Desk, pair: tuple[Actor, Actor], store: Store, primary: bool
) -> None:
    lower, higher = pair  # sorted by ID, both online: the lower one is elected
    writer, reader = desk.scene.writer, desk.scene.reader
    record = store(desk, writer)
    assert (polls(desk, lower), polls(desk, higher)) == ([writer.id], [])
    assert not claim(desk, higher, writer, record)
    assert not claim(desk, lower, writer, record, version=2)
    assert not claim(desk, lower, writer, {"header": {"id": uuid7()}})
    other = store(desk, reader)
    assert not claim(desk, lower, writer, other)  # a record of somebody else
    assert claim(desk, lower, writer, record)
    assert claim(desk, lower, writer, record)  # the same device may ask again
    outsider = desk.stranger_device()
    online(desk, outsider)
    body = {"owner_id": writer.id, "subscription_id": record["header"]["id"], "version": 1}
    refused = desk.client(outsider).post(CLAIMS, json=body)
    assert (refused.status_code, refused.json()) == (403, {"error": "forbidden"})
    rows = desk.world.rows("SELECT device_id::text, version FROM hub.renewal_claim")
    assert rows == [(lower.id, 1)]


@EVERY_LOGIN
def test_a_claim_outlasts_a_change_of_the_election_and_its_device_writes_the_renewal(
    desk: Desk, pair: tuple[Actor, Actor], store: Store, primary: bool
) -> None:
    """The first device asks the provider, goes offline, and the hub elects the other one; then a central executor takes
    the measurement. Neither gets a claim while the first one holds it, and the renewal of the first one is stored."""
    lower, higher = pair
    writer = desk.scene.writer
    record = store(desk, writer)
    assert claim(desk, lower, writer, record)
    online(desk, lower, ago=WINDOW)
    assert polls(desk, higher) == [writer.id]
    assert not claim(desk, higher, writer, record)
    name(desk, higher)
    assert not claim(desk, higher, writer, record)
    answer = renewed(desk, lower, writer, record, 2, primary=primary)
    assert answer.json() == {"version": 2}, answer.text
    # the new version belongs to the elected device as soon as the claim ended, not before: a record that was only
    # sealed again would still carry the refresh token the first device is replacing
    assert not claim(desk, higher, writer, record, version=2)
    passed(desk, CLAIM_S, higher)
    assert claim(desk, higher, writer, record, version=2)
    assert renewed(desk, higher, writer, record, 3, primary=primary).json() == {"version": 3}


@EVERY_LOGIN
def test_the_elected_device_takes_a_renewal_over_that_never_arrived(
    desk: Desk, pair: tuple[Actor, Actor], store: Store, primary: bool
) -> None:
    lower, higher = pair
    writer = desk.scene.writer
    record = store(desk, writer)
    assert claim(desk, lower, writer, record)
    online(desk, lower, ago=WINDOW)
    passed(desk, CLAIM_S - 1, higher)
    assert not claim(desk, higher, writer, record)
    passed(desk, 1, higher)
    assert claim(desk, higher, writer, record)
    assert renewed(desk, higher, writer, record, 2, primary=primary).json() == {"version": 2}
    late = renewed(desk, lower, writer, record, 2, primary=primary)  # the first device comes back with its old renewal
    assert (late.status_code, late.json()["error"]) == (409, "version_conflict")


@EVERY_LOGIN
def test_a_device_without_a_claim_or_with_an_old_one_writes_nothing(
    desk: Desk, pair: tuple[Actor, Actor], store: Store, primary: bool
) -> None:
    lower, higher = pair
    writer = desk.scene.writer
    record = store(desk, writer)
    refused = {"error": "forbidden"}
    assert renewed(desk, higher, writer, record, 2, primary=primary).json() == refused
    assert claim(desk, lower, writer, record)
    online(desk, lower, ago=WINDOW)
    passed(desk, FINISH.total_seconds(), higher)
    assert renewed(desk, lower, writer, record, 2, primary=primary).json() == refused


@EVERY_LOGIN
def test_a_record_that_was_only_sealed_again_stays_with_the_claiming_device(
    desk: Desk, pair: tuple[Actor, Actor], store: Store, primary: bool
) -> None:
    lower, higher = pair
    writer = desk.scene.writer
    record = store(desk, writer)
    assert claim(desk, lower, writer, record)
    desk.world.rows("UPDATE hub.credential SET version = 2 WHERE id = %s RETURNING id", record["header"]["id"])
    online(desk, lower, ago=WINDOW)
    assert polls(desk, higher) == [writer.id]
    assert not claim(desk, higher, writer, record, version=2)
