"""U-HUB-central-measurement (rule E-62, ADR-538 sections 2 and 6, step P2): the election of the device that measures
and renews an owner's subscriptions runs among central executors only, a renewal is written by the measuring device
only, and a runner device hands its pending renewals sealed to the central executor, which confirms them. Without a
central executor that takes the measurement nothing changes.

ADR-092 section 2 (`agent_hub.credentials.claims`): the hub gives one device at a time the renewal of a subscription
login at the provider - the elected one, on exactly the stored version - and lets it write what it renewed when the
election moved meanwhile, as long as the record holds the login the claim was for. One rule for the logins of either
agent program, primary and further."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_hub.central import device_state, renewals, store
from agent_hub.credentials import claims
from agent_hub.credentials.claims import CLAIM_S, FINISH, RULE, UNANSWERED
from agent_hub.crypto import central as crypto
from agent_hub.crypto.ids import uuid7
from agent_hub.device.features import PROGRAM_RENEWAL, RENEWAL_ABILITIES, RENEWAL_FRESHNESS, RENEWAL_HEADER
from agent_hub.errors import HubError
from agent_hub.platform import log as platform_log
from agent_hub.platformjoin import store as join_store
from agent_hub.usage import polling
from tests.platform.hub.central.test_central import central_state, certificate, features, join, post, root_public
from tests.platform.hub.conftest import contracts_registry
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.lock_waits import until_waiting, waiting
from tests.platform.hub.orgs.support import Actor

Json = dict[str, Any]
KIND = "claude_subscription"
MEASUREMENT = "central.measurement"
WINDOW = 30
HANDOVERS = "/v1/device/renewal-handovers"
UNCHECKED = {"contract": False}
"""A request the test client does not hold against its contract: the hub refuses it."""


def online(desk: Desk, device: Actor, *, ago: int = 0) -> None:
    """The device's live channel with a heartbeat `ago` seconds old."""
    seen = desk.hub.clock() - timedelta(seconds=ago)
    desk.world.rows(
        "INSERT INTO hub.device_presence (device_id, hub_instance, connected_at, last_heartbeat_at)"
        " VALUES (%s, 'test', %s, %s) ON CONFLICT (device_id) DO UPDATE SET connected_at = EXCLUDED.connected_at,"
        " last_heartbeat_at = EXCLUDED.last_heartbeat_at, disconnected_at = NULL RETURNING device_id",
        device.id,
        seen,
        seen,
    )


def polls(desk: Desk, device: Actor) -> list[str]:
    response = desk.client(device).get("/v1/device/state")
    assert response.status_code == 200, response.text
    return list(response.json()["quota_poll_owners"])


def further(desk: Desk, owner: Actor, kind: str = KIND, record_id: str | None = None) -> Json:
    """A further subscription of the owner, written by the owner under the current epoch."""
    record = desk.record(owner, kind, record_id=record_id or uuid7())
    response = owner.browser.put(
        f"/v1/subscriptions/{record['header']['id']}", json={"record": record, "expected_version": 0}
    )
    assert response.json() == {"version": 1}, response.text
    return record


def device_put(desk: Desk, device: Actor, owner: Actor, record: Json, expected: int) -> Any:
    body = {"owner_id": owner.id, "record": record, "expected_version": expected}
    return desk.client(device).put(f"/v1/device/subscriptions/{record['header']['id']}", json=body)


@pytest.fixture
def pair(desk: Desk) -> tuple[Actor, Actor]:
    """A runner device and a central executor that takes the measurement (the executor has the larger ID, so the
    election of before names the runner device); both serve the scene's workgroup and are online."""
    first, _ = desk.fleet.platform_device()
    second, _ = desk.fleet.platform_device()
    runner, executor = sorted((first, second), key=lambda actor: actor.id)
    join(desk, runner)
    join(desk, executor)
    return runner, executor


def name(desk: Desk, executor: Actor) -> None:
    """The operator names the executor, and its runner announces the measurement and the renewals of both kinds."""
    assert post(desk, certificate(desk, executor)).json() == {"stored": True}
    features(desk, executor, MEASUREMENT, PROGRAM_RENEWAL)


def certification(desk: Desk, device: Actor) -> int:
    """The `platform_seq` of the device's certification (`hub.device.certified_seq`, -1 for a device without one)."""
    row = desk.world.rows("SELECT coalesce(certified_seq, -1) FROM hub.device WHERE id = %s", device.id)
    return int(row[0][0])


def sealed(desk: Desk, sender: Actor, recipient: Actor, record: Json, base_version: int = 1, **changes: Any) -> Json:
    """One item of a hand-over: the sender's renewal of `record` for one executor, sealed to the keys of its current
    certification (or `seq`) and signed for the generation of `record`; `legacy`, as an older runner sends it."""
    fields = crypto.renewal_fields(
        sender=sender.id,
        recipient=recipient.id,
        subscription=record["header"]["id"],
        owner=record["header"]["owner"],
        base_version=base_version,
    )
    signer = changes.get("signer", sender.identity.sig)
    made = crypto.seal_renewal(
        recipient.identity.kem_public(), signer, fields, base_record=record, record={"next": True}
    )
    if not changes.get("legacy"):
        generation = crypto.renewal_generation(record)
        made["generation_sig"] = crypto.sign_generation(signer, fields, generation, sealed=made["sealed"])
    seq = changes.get("seq", certification(desk, recipient))
    return {"device": recipient.id, "seq": max(seq, 0), **made}


def named(desk: Desk, device: Actor) -> dict[str, str]:
    """The header with which the runner that announced the device's features asks: one of this release names its
    abilities in every request, one of before `RENEWAL_FRESHNESS` names nothing."""
    [(announced,)] = desk.world.rows("SELECT features FROM hub.device WHERE id = %s", device.id)
    if RENEWAL_FRESHNESS not in announced:
        return {}
    return {RENEWAL_HEADER: ",".join(sorted(RENEWAL_ABILITIES.intersection(announced)))}


def hand(
    desk: Desk,
    sender: Actor,
    record: Json,
    items: list[Json],
    base_version: int = 1,
    *,
    headers: dict[str, str] | None = None,
) -> Any:
    body = {
        "subscription_id": record["header"]["id"],
        "owner_id": record["header"]["owner"],
        "base_version": base_version,
        "items": items,
    }
    if all("generation_sig" in item for item in items):
        body["generation"] = crypto.renewal_generation(record)
    asks = named(desk, sender) if headers is None else headers
    return desk.client(sender).post(HANDOVERS, json=body, headers=asks)


def removed(desk: Desk, owner: Actor, record: Json) -> None:
    """The owner deletes the subscription."""
    answer = owner.browser.delete(f"/v1/subscriptions/{record['header']['id']}")
    assert answer.status_code == 200, answer.text


def confirmed_by(desk: Desk, executor: Actor, handover: str, outcome: str = "written") -> None:
    body = {"handover_id": handover, "outcome": outcome}
    answer = desk.client(executor).post(f"{HANDOVERS}/confirm", json=body)
    assert answer.status_code == 200, answer.text


def stored(desk: Desk) -> list[tuple[Any, ...]]:
    return list(
        desk.world.rows(
            "SELECT device_id::text, executor_id::text, base_version, coalesce(confirmed_by::text, ''),"
            " coalesce(outcome, '')"
            " FROM hub.renewal_handover ORDER BY created_at, id"
        )
    )


# -- the flag and the election ---------------------------------------------------------------------------------------


def test_the_flag_names_the_measurement(desk: Desk, pair: tuple[Actor, Actor]) -> None:
    runner, executor = pair
    assert central_state(desk, runner)["functions"] == []
    name(desk, executor)
    for device in (runner, executor):
        seen = central_state(desk, device)
        assert (seen["api"], seen["functions"], seen["renewals"]) == (device_state.API, ["measurement"], [])
    assert central_state(desk, executor)["executor"] is True
    # a device of an organization is the recorded exception until D-538-1
    assert central_state(desk, desk.scene.device)["functions"] == []
    with desk.hub.pool.connection() as connection:
        assert store.measuring(connection, root_public()) == [UUID(executor.id)]
        assert store.measuring(connection, None) == []  # no root key bound yet: nobody is judged


def test_the_election_runs_among_central_executors_only(desk: Desk, pair: tuple[Actor, Actor]) -> None:
    runner, executor = pair
    writer = desk.scene.writer
    further(desk, writer)
    # without a central executor that takes the measurement nothing changes: the smallest online device polls
    assert (polls(desk, runner), polls(desk, executor)) == ([writer.id], [])
    post(desk, certificate(desk, executor))
    assert (polls(desk, runner), polls(desk, executor)) == ([writer.id], [])  # named, but its runner takes nothing
    features(desk, executor, MEASUREMENT)
    assert (polls(desk, runner), polls(desk, executor)) == ([], [writer.id])
    # while the executor is offline no runner device of the platform takes the duty back
    online(desk, executor, ago=WINDOW)
    assert (polls(desk, runner), polls(desk, executor)) == ([], [])
    online(desk, executor)
    # a second executor: the smaller ID among the executors
    third, _ = desk.fleet.platform_device()
    join(desk, third)
    assert post(desk, certificate(desk, third)).json() == {"stored": True}
    features(desk, third, MEASUREMENT)
    first, second = sorted((executor, third), key=lambda actor: actor.id)
    assert (polls(desk, first), polls(desk, second), polls(desk, runner)) == ([writer.id], [], [])
    online(desk, first, ago=WINDOW)
    assert (polls(desk, first), polls(desk, second), polls(desk, runner)) == ([], [writer.id], [])
    # decertified executors lose the role, and the runner device measures again
    for gone in (first, second):
        desk.fleet.platform.post({"type": "device_decertify", "device": gone.id})
    assert polls(desk, runner) == [writer.id]


def test_a_device_of_an_organization_yields_to_the_central_executor(desk: Desk, pair: tuple[Actor, Actor]) -> None:
    """Once a central executor is eligible for the owner, only central executors are candidates: an online device of
    an organization is none (the owner's order of 2026-12-21, ADR-1892 section 6 as amended)."""
    runner, executor = pair
    writer, own = desk.scene.writer, desk.scene.device
    further(desk, writer)
    name(desk, executor)
    online(desk, own)
    now = desk.hub.clock()
    with desk.hub.pool.connection() as connection:
        central = store.measuring(connection, root_public())
        found = {
            device.id: polling.polls_for(connection, device.id, writer.id, now, WINDOW, central=central)
            for device in (own, runner, executor)
        }
        assert polling.central_for(connection, writer.id, now, WINDOW, central)
    assert found == {own.id: False, runner.id: False, executor.id: True}
    assert polls(desk, own) == []


def test_an_owner_no_executor_is_eligible_for_keeps_the_election(desk: Desk) -> None:
    """The executor has not joined the owner's organization: the runner device goes on measuring that owner."""
    runner, _ = desk.fleet.platform_device()
    executor, _ = desk.fleet.platform_device()
    join(desk, runner)
    writer = desk.scene.writer
    further(desk, writer)
    name(desk, executor)
    online(desk, executor)
    assert polls(desk, runner) == [writer.id]
    assert polls(desk, executor) == []
    now = desk.hub.clock()
    with desk.hub.pool.connection() as connection:
        central = store.measuring(connection, root_public())
        assert central == [UUID(executor.id)]
        assert not polling.central_for(connection, writer.id, now, WINDOW, central)
        assert not polling.central_for(connection, writer.id, now, WINDOW, [])


# -- the renewal is written by the measuring device only -------------------------------------------------------------


def test_only_the_measuring_device_writes_a_renewal_once_it_is_central(desk: Desk, pair: tuple[Actor, Actor]) -> None:
    runner, executor = pair
    writer = desk.scene.writer
    record = further(desk, writer)
    record_id = record["header"]["id"]
    # before: the runner device measures and renews
    renewed = desk.record(writer, KIND, record_id=record_id, version=2, author=runner)
    assert device_put(desk, runner, writer, renewed, 1).json() == {"version": 2}
    name(desk, executor)
    # the runner device wrote the stored version, but the measurement is central now: it hands its renewal over
    late = desk.record(writer, KIND, record_id=record_id, version=3, author=runner)
    assert device_put(desk, runner, writer, late, 2).status_code == 403
    by_executor = desk.record(writer, KIND, record_id=record_id, version=3, author=executor)
    assert device_put(desk, executor, writer, by_executor, 2).json() == {"version": 3}
    # nobody measures while the executor is offline: the runner device still writes nothing, but a central executor
    # that takes the measurement finishes a renewal (its own, or one handed to it); a stale one is a version conflict
    online(desk, executor, ago=WINDOW)
    assert (
        device_put(desk, runner, writer, desk.record(writer, KIND, record_id=record_id, version=4), 3).status_code
        == 403
    )
    stale = desk.record(writer, KIND, record_id=record_id, version=3, author=executor)
    assert device_put(desk, executor, writer, stale, 2).json()["error"] == "version_conflict"
    again = desk.record(writer, KIND, record_id=record_id, version=4, author=executor)
    assert device_put(desk, executor, writer, again, 3).json() == {"version": 4}


PROGRAM_KIND = "openai_subscription"
PROGRAM_LOGIN = {"token": "t", "refresh_token": "r", "account_id": "acc-1", "kind": "oauth_login"}
"""The second agent program's subscription login, renewed without a request (`renewal: true`, `subscriptions.api` 7)
by the device the real election names - the owner decision of 2026-12-14 (`agent_hub.credentials.renewal`)."""


def program_login(desk: Desk, owner: Actor) -> Json:
    """The owner's stored login of the second program, written by the owner under the current epoch."""
    record = desk.record(owner, PROGRAM_KIND, body=PROGRAM_LOGIN)
    assert desk.put(owner, record, 0).json() == {"version": 1}
    return record


def program_renewal(desk: Desk, device: Actor, owner: Actor, stored: Json, version: int) -> Any:
    """The device's renewal of the owner's stored login as `version` (`PUT /v1/device/credentials/{owner}/{kind}` with
    `renewal: true`), authored by the device."""
    record = desk.record(
        owner, PROGRAM_KIND, author=device, version=version, record_id=stored["header"]["id"], body=PROGRAM_LOGIN
    )
    body = {"record": record, "expected_version": version - 1, "renewal": True}
    return desk.client(device).put(f"/v1/device/credentials/{owner.id}/{PROGRAM_KIND}", json=body)


def test_the_second_programs_login_is_renewed_by_the_measuring_central_executor_only(
    desk: Desk, pair: tuple[Actor, Actor]
) -> None:
    """With a central executor that takes the measurement, the real election names it: its renewal is stored, and an
    eligible runner device of the platform - the one that measured before and wrote the stored version - is refused."""
    runner, executor = pair
    writer = desk.scene.writer
    stored = program_login(desk, writer)
    assert program_renewal(desk, runner, writer, stored, 2).json() == {"version": 2}
    name(desk, executor)
    assert (polls(desk, executor), polls(desk, runner)) == ([writer.id], [])
    # the runner device reads the record (it is eligible for the owner's `CK`), but it does not measure the owner
    assert desk.client(runner).get(f"/v1/device/credentials/{writer.id}/{PROGRAM_KIND}").status_code == 200
    assert program_renewal(desk, runner, writer, stored, 3).json() == {"error": "forbidden"}
    assert program_renewal(desk, executor, writer, stored, 3).json() == {"version": 3}


def test_without_a_central_executor_the_lower_online_device_renews_the_second_programs_login(
    desk: Desk, pair: tuple[Actor, Actor]
) -> None:
    """Without a central executor that takes the measurement the online device with the newest runner, among equals (as
    here) the one with the smallest ID, measures and renews the owner's login; the other eligible device, which did not
    write the stored version, is refused."""
    lower, higher = pair  # sorted by ID, both online, neither named
    writer = desk.scene.writer
    stored = program_login(desk, writer)
    assert (polls(desk, lower), polls(desk, higher)) == ([writer.id], [])
    assert desk.client(higher).get(f"/v1/device/credentials/{writer.id}/{PROGRAM_KIND}").status_code == 200
    assert program_renewal(desk, higher, writer, stored, 2).json() == {"error": "forbidden"}
    assert program_renewal(desk, lower, writer, stored, 2).json() == {"version": 2}


def test_the_measuring_device_renews_no_second_programs_login_the_owner_does_not_hold(
    desk: Desk, pair: tuple[Actor, Actor]
) -> None:
    """The owner holds only the first program's subscription: the real election names the central executor for the
    owner, but there is no stored login of the second program to renew - `404 not_found`, nothing is stored (a new
    login comes with its request)."""
    _runner, executor = pair
    writer = desk.scene.writer
    further(desk, writer)
    name(desk, executor)
    assert polls(desk, executor) == [writer.id]
    absent = desk.record(writer, PROGRAM_KIND, body=PROGRAM_LOGIN)
    for version in (1, 2):
        answer = program_renewal(desk, executor, writer, absent, version)
        assert (answer.status_code, answer.json()) == (404, {"error": "not_found"}), answer.text
    assert desk.client(executor).get(f"/v1/device/credentials/{writer.id}/{PROGRAM_KIND}").status_code == 404


def test_a_device_that_wrote_the_stored_login_but_no_longer_measures_is_refused(
    desk: Desk, pair: tuple[Actor, Actor]
) -> None:
    """The author of the stored version finishes its renewal after the election moved, for the logins of both programs
    (`renewal.may_renew`), but not on a platform device once a central executor measures the owner: the device that
    renewed the login before is refused then, and the executor the real election names renews it."""
    lower, executor = pair  # sorted by ID, both online: the lower one measures until the executor is named
    writer = desk.scene.writer
    stored = program_login(desk, writer)
    assert program_renewal(desk, lower, writer, stored, 2).json() == {"version": 2}  # `lower` authored version 2
    name(desk, executor)
    assert (polls(desk, executor), polls(desk, lower)) == ([writer.id], [])
    answer = program_renewal(desk, lower, writer, stored, 3)
    assert (answer.status_code, answer.json()) == (403, {"error": "forbidden"}), answer.text
    assert program_renewal(desk, executor, writer, stored, 3).json() == {"version": 3}


def test_a_second_central_executor_writes_the_renewal_handed_to_it(desk: Desk, pair: tuple[Actor, Actor]) -> None:
    """Two central executors: the one that does not measure the owner took a hand-over and writes it; a runner device
    of the platform does not, and neither does an executor that does not take the measurement."""
    runner, executor = pair
    writer = desk.scene.writer
    record = further(desk, writer)
    record_id = record["header"]["id"]
    second, _ = desk.fleet.platform_device()
    join(desk, second)
    online(desk, second)
    name(desk, executor)
    assert post(desk, certificate(desk, second)).json() == {"stored": True}  # named, measurement not announced yet
    late = desk.record(writer, KIND, record_id=record_id, version=2, author=second)
    assert device_put(desk, second, writer, late, 1).status_code == 403
    features(desk, second, MEASUREMENT)
    measuring, other = sorted((executor, second), key=lambda actor: actor.id)
    assert (polls(desk, measuring), polls(desk, other)) == ([writer.id], [])
    taken = desk.record(writer, KIND, record_id=record_id, version=2, author=other)
    assert device_put(desk, other, writer, taken, 1).json() == {"version": 2}
    by_runner = desk.record(writer, KIND, record_id=record_id, version=3, author=runner)
    assert device_put(desk, runner, writer, by_runner, 2).status_code == 403


def test_a_device_of_an_organization_finishes_its_renewal_as_before(desk: Desk, pair: tuple[Actor, Actor]) -> None:
    _runner, executor = pair
    writer, own = desk.scene.writer, desk.scene.device
    record = further(desk, writer)
    record_id = record["header"]["id"]
    online(desk, own)
    first = desk.record(writer, KIND, record_id=record_id, version=2, author=own)
    assert device_put(desk, own, writer, first, 1).json() == {"version": 2}
    name(desk, executor)
    online(desk, own, ago=WINDOW)  # it no longer measures, but it wrote the stored version
    second = desk.record(writer, KIND, record_id=record_id, version=3, author=own)
    assert device_put(desk, own, writer, second, 2).json() == {"version": 3}


# -- the hand-over -----------------------------------------------------------------------------------------------------


EVERY_KIND = pytest.mark.parametrize("kind", [KIND, PROGRAM_KIND], ids=["first", "second"])


@EVERY_KIND
def test_a_runner_device_hands_its_renewal_to_the_central_executor(
    desk: Desk, pair: tuple[Actor, Actor], kind: str, published: Any
) -> None:
    runner, executor = pair
    writer = desk.scene.writer
    record = further(desk, writer, kind)
    item = sealed(desk, runner, executor, record)
    # the measurement is not central yet: nothing is stored, the device writes the renewal itself
    answer = hand(desk, runner, record, [item])
    assert answer.json() == {"handed": False, "confirmed": False, "outcome": None}, answer.text
    assert stored(desk) == []
    name(desk, executor)
    published.clear()
    answer = hand(desk, runner, record, [item])
    assert answer.json() == {"handed": True, "confirmed": False, "outcome": None}, answer.text
    contracts_registry().validate("api/device-renewal-handovers-post.response.json", answer.json())
    assert stored(desk) == [(runner.id, executor.id, 1, "", "")]
    assert {str(found.audience.id) for found in published.items() if found.frame == "reconcile"} == {executor.id}
    put = {"subscription": record["header"]["id"], "base_version": 1, "executors": 1}
    assert [(str(row[1]), row[5]) for row in desk.audit("renewal_handover.put")] == [(runner.id, put)]
    # the same again, also sealed anew, changes nothing
    assert hand(desk, runner, record, [sealed(desk, runner, executor, record)]).json()["handed"] is True
    assert len(stored(desk)) == 1
    assert len(desk.audit("renewal_handover.put")) == 1
    # the executor reads it in its desired state and opens it with its device key
    listed = central_state(desk, executor)["renewals"]
    assert [
        (found["device_id"], found["subscription_id"], found["owner_id"], found["base_version"]) for found in listed
    ] == [(runner.id, record["header"]["id"], writer.id, 1)]
    assert {name: listed[0][name] for name in ("sealed", "sig", "generation_sig")} == {
        name: item[name] for name in ("sealed", "sig", "generation_sig")
    }
    assert listed[0]["generation"] == crypto.renewal_generation(record)
    fields = crypto.renewal_fields(
        sender=runner.id, recipient=executor.id, subscription=record["header"]["id"], owner=writer.id, base_version=1
    )
    crypto.verify_renewal(runner.identity.sig_public(), fields, sealed=listed[0]["sealed"], sig=listed[0]["sig"])
    assert crypto.open_renewal(executor.identity.kem, fields, sealed=listed[0]["sealed"]) == {
        "base_record": record,
        "record": {"next": True},
    }
    assert central_state(desk, runner)["renewals"] == []  # only the executor it is addressed to
    # the executor confirms: the sender learns it with its next request and is told to reconcile
    published.clear()
    confirm = desk.client(executor).post(
        f"{HANDOVERS}/confirm", json={"handover_id": listed[0]["handover_id"], "outcome": "written"}
    )
    assert (confirm.status_code, confirm.json()) == (200, {}), confirm.text
    assert {str(found.audience.id) for found in published.items() if found.frame == "reconcile"} == {runner.id}
    assert stored(desk) == [(runner.id, executor.id, 1, executor.id, "written")]
    confirmed = {"subscription": record["header"]["id"], "base_version": 1, "sender": runner.id, "outcome": "written"}
    assert [(str(row[1]), row[5]) for row in desk.audit("renewal_handover.confirm")] == [(executor.id, confirmed)]
    assert central_state(desk, executor)["renewals"] == []
    published.clear()
    assert hand(desk, runner, record, [item]).json() == {"handed": True, "confirmed": True, "outcome": "written"}
    assert [found for found in published.items() if found.frame == "reconcile"] == []


@EVERY_KIND
def test_every_executor_of_the_owner_gets_its_copy_and_one_confirmation_ends_all(
    desk: Desk, pair: tuple[Actor, Actor], kind: str
) -> None:
    runner, executor = pair
    writer = desk.scene.writer
    record = further(desk, writer, kind)
    second, _ = desk.fleet.platform_device()
    join(desk, second)
    outside, _ = desk.fleet.platform_device()  # an executor that has not joined the owner's organization
    for device in (executor, second, outside):
        name(desk, device)
    items = [sealed(desk, runner, device, record) for device in (executor, second, outside)]
    assert hand(desk, runner, record, items).json() == {"handed": True, "confirmed": False, "outcome": None}
    assert sorted(row[1] for row in stored(desk)) == sorted([executor.id, second.id])
    for device in (executor, second):
        assert len(central_state(desk, device)["renewals"]) == 1
    # a renewal of another version of the record is a hand-over of its own
    assert hand(desk, runner, record, [sealed(desk, runner, executor, record, 2)], 2).json()["handed"] is True
    mine = central_state(desk, second)["renewals"][0]["handover_id"]
    body = {"handover_id": mine, "outcome": "superseded"}
    assert desk.client(executor).post(f"{HANDOVERS}/confirm", json=body).status_code == 404  # addressed to `second`
    assert desk.client(second).post(f"{HANDOVERS}/confirm", json=body).status_code == 200
    assert sorted((row[1], row[2], row[3], row[4]) for row in stored(desk)) == sorted(
        [(executor.id, 1, second.id, "superseded"), (second.id, 1, second.id, "superseded"), (executor.id, 2, "", "")]
    )
    assert [found["base_version"] for found in central_state(desk, executor)["renewals"]] == [2]
    # a confirmation again changes nothing (the first one stays)
    again = {"handover_id": mine, "outcome": "gone"}
    assert desk.client(second).post(f"{HANDOVERS}/confirm", json=again).status_code == 200
    assert sorted(row[4] for row in stored(desk)) == ["", "superseded", "superseded"]
    assert len(desk.audit("renewal_handover.confirm")) == 1
    # an executor refuses a hand-over that does not open: the sender is told the outcome
    other = central_state(desk, executor)["renewals"][0]["handover_id"]
    refused = {"handover_id": other, "outcome": "refused"}
    assert desk.client(executor).post(f"{HANDOVERS}/confirm", json=refused).status_code == 200
    items = [sealed(desk, runner, device, record, 2) for device in (executor, second)]
    assert hand(desk, runner, record, items[:1], 2).json() == WAITING  # `second` has no copy of it yet
    assert hand(desk, runner, record, items, 2).json() == WAITING
    confirmed_by(desk, second, central_state(desk, second)["renewals"][0]["handover_id"], "refused")
    answer = hand(desk, runner, record, items, 2).json()
    assert answer == {"handed": True, "confirmed": True, "outcome": "refused"}


@EVERY_KIND
def test_a_refusal_closes_only_the_refusing_executors_copy(desk: Desk, pair: tuple[Actor, Actor], kind: str) -> None:
    """Review 1 of PR 1028: one executor whose copy does not open (its platform log behind, a broken seal) must not
    close the copy another executor can still write, and the sender keeps its row - the only copy of the provider's new
    refresh token - while one is open. Only once the newest copy of every executor is refused is the sender told
    `refused`."""
    runner, executor = pair
    writer = desk.scene.writer
    record = further(desk, writer, kind)
    second, _ = desk.fleet.platform_device()
    join(desk, second)
    for device in (executor, second):
        name(desk, device)
    items = [sealed(desk, runner, device, record) for device in (executor, second)]
    waiting = {"handed": True, "confirmed": False, "outcome": None}
    assert hand(desk, runner, record, items).json() == waiting
    mine = central_state(desk, executor)["renewals"][0]["handover_id"]
    body = {"handover_id": mine, "outcome": "refused"}
    assert desk.client(executor).post(f"{HANDOVERS}/confirm", json=body).status_code == 200
    assert sorted((row[1], row[3], row[4]) for row in stored(desk)) == sorted(
        [(executor.id, executor.id, "refused"), (second.id, "", "")]
    )
    assert hand(desk, runner, record, items).json() == waiting  # the row stays with the sender
    assert central_state(desk, executor)["renewals"] == []
    [open_copy] = central_state(desk, second)["renewals"]
    audit = [row[5]["outcome"] for row in desk.audit("renewal_handover.confirm")]
    assert audit == ["refused"]
    # the other executor writes it: that ends the renewal for the sender, the refusal stays recorded
    written = {"handover_id": open_copy["handover_id"], "outcome": "written"}
    assert desk.client(second).post(f"{HANDOVERS}/confirm", json=written).status_code == 200
    assert sorted(row[4] for row in stored(desk)) == ["refused", "written"]
    assert hand(desk, runner, record, items).json() == {"handed": True, "confirmed": True, "outcome": "written"}
    # every copy refused: the sender is told so
    items = [sealed(desk, runner, device, record, 2) for device in (executor, second)]
    assert hand(desk, runner, record, items, 2).json() == waiting
    for device in (executor, second):
        found = central_state(desk, device)["renewals"][0]["handover_id"]
        refusal = {"handover_id": found, "outcome": "refused"}
        assert desk.client(device).post(f"{HANDOVERS}/confirm", json=refusal).status_code == 200
        assert hand(desk, runner, record, items, 2).json() == (
            waiting if device is executor else {"handed": True, "confirmed": True, "outcome": "refused"}
        )


@EVERY_KIND
def test_an_executor_certified_again_gets_a_new_copy(
    desk: Desk, pair: tuple[Actor, Actor], kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of PR 1028: an executor certified again under the same device ID with new keys can only refuse the copy
    sealed to its old keys. The sender's copy for its new certification is stored next to it (one per certification,
    `executor_seq`), the old copy is no longer listed or confirmable there, and the sender is told `refused` only once
    the newest copy of every executor is refused - with one executor it keeps its only copy of the new refresh
    token."""
    runner, executor = pair
    record = further(desk, desk.scene.writer, kind)
    name(desk, executor)
    first = certification(desk, executor)
    old = sealed(desk, runner, executor, record)
    waiting = {"handed": True, "confirmed": False, "outcome": None}
    assert hand(desk, runner, record, [old]).json() == waiting
    [copy] = central_state(desk, executor)["renewals"]
    # the executor is certified again: the hub judges its valid certification at a later `seq`
    later = first + 5

    def certified(connection: Any, device: UUID, root: bytes) -> int | None:
        return later if str(device) == executor.id else join_store.certified_seq(connection, device, root)

    monkeypatch.setattr(renewals, "certified_seq", certified)
    # its old copy no longer shows up there and it cannot confirm it any more (it does not hold that copy)
    assert central_state(desk, executor)["renewals"] == []
    body = {"handover_id": copy["handover_id"], "outcome": "refused"}
    assert desk.client(executor).post(f"{HANDOVERS}/confirm", json=body).status_code == 404
    # an item sealed to the old certification is passed over: nothing new for it
    answer = hand(desk, runner, record, [sealed(desk, runner, executor, record, seq=first)])
    assert (answer.status_code, answer.json()["error"]) == (400, "params_invalid")
    # the copy for the new certification is stored next to the old one, and listed there
    assert hand(desk, runner, record, [sealed(desk, runner, executor, record, seq=later)]).json() == waiting
    rows = desk.world.rows("SELECT executor_seq, coalesce(outcome, '') FROM hub.renewal_handover ORDER BY executor_seq")
    assert [(int(row[0]), row[1]) for row in rows] == [(first, ""), (later, "")]
    assert hand(desk, runner, record, [sealed(desk, runner, executor, record, seq=later)]).json() == waiting
    assert len(desk.world.rows("SELECT id FROM hub.renewal_handover")) == 2  # the same again changes nothing
    [new] = central_state(desk, executor)["renewals"]
    assert new["handover_id"] != copy["handover_id"]
    # the old copy refused (as the executor's former certification would): the newest copy is open, nothing ends
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "UPDATE hub.renewal_handover SET confirmed_at = %s, confirmed_by = %s, outcome = 'refused',"
            " confirmed_generation = generation WHERE id = %s",
            (desk.hub.clock(), executor.id, copy["handover_id"]),
        )
    assert hand(desk, runner, record, [sealed(desk, runner, executor, record, seq=later)]).json() == waiting
    # the new copy refused as well: now every newest copy is refused
    refusal = {"handover_id": new["handover_id"], "outcome": "refused"}
    assert desk.client(executor).post(f"{HANDOVERS}/confirm", json=refusal).status_code == 200
    final = hand(desk, runner, record, [sealed(desk, runner, executor, record, seq=later)]).json()
    assert final == {"handed": True, "confirmed": True, "outcome": "refused"}


@EVERY_KIND
def test_the_newest_copy_of_an_executor_decides_its_refusal(desk: Desk, pair: tuple[Actor, Actor], kind: str) -> None:
    """`_settled` on rows: an older refused copy and a newer open one of the same executor are no refusal; an older
    open copy and a newer refused one are (the older one can no longer be opened there)."""
    runner, executor = pair
    record = further(desk, desk.scene.writer, kind)
    subscription = record["header"]["id"]

    def row(seq: int, outcome: str | None) -> None:
        with desk.hub.pool.connection() as connection, connection.transaction():
            connection.execute(
                "INSERT INTO hub.renewal_handover (id, device_id, executor_id, executor_seq, subscription_id, owner_id,"
                " base_version, sealed, sig, created_at, confirmed_at, confirmed_by, outcome)"
                " VALUES (%s, %s, %s, %s, %s, %s, 4, %s, %s, %s, %s, %s, %s)",
                (
                    uuid7(),
                    runner.id,
                    executor.id,
                    seq,
                    subscription,
                    desk.scene.writer.id,
                    b"\x00" * 64,
                    b"\x00" * 64,
                    desk.hub.clock(),
                    None if outcome is None else desk.hub.clock(),
                    None if outcome is None else executor.id,
                    outcome,
                ),
            )

    def settled() -> dict[str, bool | str | None]:
        with desk.hub.pool.connection() as connection:
            return renewals._settled(connection, UUID(runner.id), UUID(subscription), 4, None)

    row(3, "refused")
    row(7, None)
    assert settled() == {"confirmed": False, "outcome": None}
    row(9, "refused")
    assert settled() == {"confirmed": True, "outcome": "refused"}


def test_the_executor_learns_the_hubs_platform_log_head(desk: Desk, pair: tuple[Actor, Actor]) -> None:
    """`central.platform_head`: the `seq` of the hub's stored platform-log head, for a central executor only - up to
    it the executor verifies its copy before it refuses a hand-over on the log."""
    runner, executor = pair
    name(desk, executor)
    with desk.hub.pool.connection() as connection:
        head = platform_log.stored_head(connection)
    assert head is not None
    assert central_state(desk, executor)["platform_head"] == head.seq
    assert "platform_head" not in central_state(desk, runner)
    desk.fleet.platform.post({"type": "device_decertify", "device": runner.id})
    with desk.hub.pool.connection() as connection:
        later = platform_log.stored_head(connection)
    assert later is not None
    assert later.seq > head.seq
    assert central_state(desk, executor)["platform_head"] == later.seq


@EVERY_KIND
def test_a_hand_over_is_refused(desk: Desk, pair: tuple[Actor, Actor], kind: str) -> None:
    runner, executor = pair
    writer = desk.scene.writer
    record = further(desk, writer, kind)
    name(desk, executor)
    good = sealed(desk, runner, executor, record)
    # a device of an organization hands nothing over (nothing is central for it), nor does a device that may not
    # read the owner's records
    assert hand(desk, desk.scene.device, record, [sealed(desk, desk.scene.device, executor, record)]).status_code == 403
    stranger, _ = desk.fleet.platform_device()
    assert hand(desk, stranger, record, [sealed(desk, stranger, executor, record)]).status_code == 403
    # no item for a central executor of the owner: the sender reads the certificates again
    other, _ = desk.fleet.platform_device()
    answer = hand(desk, runner, record, [sealed(desk, runner, other, record), sealed(desk, runner, runner, record)])
    assert (answer.status_code, answer.json()["error"]) == (400, "params_invalid")
    # a signature of another key, and a signature over other fields
    forged = sealed(desk, runner, executor, record, signer=Ed25519PrivateKey.generate())
    assert hand(desk, runner, record, [forged]).json()["error"] == "signature_invalid"
    assert hand(desk, runner, record, [good], 2).json()["error"] == "signature_invalid"
    assert stored(desk) == []
    # malformed requests
    malformed: tuple[Json, ...] = (
        {"items": []},
        {"items": [{**good, "sealed": "short"}]},
        {"items": [{**good, "device": "no-device"}]},
        {"items": [good] * (renewals.MAX_ITEMS + 1)},
        {"base_version": -1},
        {"extra": True},
    )
    good_sig = good["generation_sig"]
    unnamed = {name: value for name, value in good.items() if name != "generation_sig"}
    malformed += (
        {"generation": "A" * 64},
        {"generation": "0" * 63},
        {"generation": None},
        {"items": [unnamed]},
        {"items": [{**good, "generation_sig": good_sig[:-1]}]},
    )
    for broken in malformed:
        body = {
            "subscription_id": record["header"]["id"],
            "owner_id": writer.id,
            "base_version": 1,
            "generation": crypto.renewal_generation(record),
            "items": [good],
        }
        answer = desk.client(runner).post(HANDOVERS, json={**body, **broken}, extensions=UNCHECKED)
        assert answer.status_code == 400, broken
    for broken_confirm in ({"handover_id": uuid7(), "outcome": "done"}, {"handover_id": uuid7()}):
        answer = desk.client(executor).post(f"{HANDOVERS}/confirm", json=broken_confirm, extensions=UNCHECKED)
        assert answer.status_code == 400, broken_confirm
    unknown = {"handover_id": uuid7(), "outcome": "written"}
    assert desk.client(executor).post(f"{HANDOVERS}/confirm", json=unknown).status_code == 404


@EVERY_KIND
def test_a_record_that_cannot_be_renewed_is_not_handed_over(desk: Desk, pair: tuple[Actor, Actor], kind: str) -> None:
    """A gone record, the primary record and another owner's record: the device's own write ends the row."""
    runner, executor = pair
    writer, reader = desk.scene.writer, desk.scene.reader
    name(desk, executor)
    record = further(desk, writer, kind)
    primary = desk.record(writer, kind)
    assert desk.put(writer, primary, 0).status_code == 200
    gone = desk.record(writer, kind, record_id=uuid7())
    not_central = {"handed": False, "confirmed": False, "outcome": None}
    assert hand(desk, runner, primary, [sealed(desk, runner, executor, primary)]).json() == not_central
    assert hand(desk, runner, gone, [sealed(desk, runner, executor, gone)]).json() == not_central
    foreign = {**record, "header": {**record["header"], "owner": reader.id}}
    assert hand(desk, runner, foreign, [sealed(desk, runner, executor, foreign)]).json() == not_central
    assert stored(desk) == []


@EVERY_KIND
def test_the_executor_reads_at_most_a_page_oldest_first(desk: Desk, pair: tuple[Actor, Actor], kind: str) -> None:
    runner, executor = pair
    writer = desk.scene.writer
    record = further(desk, writer, kind)
    name(desk, executor)
    for version in range(1, renewals.PAGE + 3):
        desk.hub.clock.advance(1)
        assert hand(desk, runner, record, [sealed(desk, runner, executor, record, version)], version).json()["handed"]
    listed = central_state(desk, executor)["renewals"]
    assert [found["base_version"] for found in listed] == list(range(1, renewals.PAGE + 1))


@EVERY_KIND
def test_nothing_of_a_hand_over_is_changed_or_deleted(desk: Desk, pair: tuple[Actor, Actor], kind: str) -> None:
    """E-66: the writer cannot delete a hand-over, and a confirmation is complete or absent."""
    runner, executor = pair
    record = further(desk, desk.scene.writer, kind)
    name(desk, executor)
    assert hand(desk, runner, record, [sealed(desk, runner, executor, record)]).json()["handed"] is True
    with desk.hub.pool.connection() as connection:
        with pytest.raises(psycopg.errors.InsufficientPrivilege), connection.transaction():
            connection.execute("DELETE FROM hub.renewal_handover")
        # a confirmation is complete or absent
        with pytest.raises(psycopg.errors.CheckViolation), connection.transaction():
            connection.execute("UPDATE hub.renewal_handover SET outcome = 'written'")
        with connection.transaction(), pytest.raises(HubError, match="not_found"):
            renewals.confirm(
                connection,
                executor=UUID(runner.id),
                root_key=root_public(),
                handover=UUID(uuid7()),
                outcome="written",
                now=desk.hub.clock(),
            )


def test_a_renewal_of_the_second_kind_goes_only_to_an_executor_that_takes_it(
    desk: Desk, pair: tuple[Actor, Actor]
) -> None:
    """An executor of an older release takes only the first kind (`features.PROGRAM_RENEWAL`): it gets no copy of the
    second one, and without another executor the runner device writes that renewal itself."""
    runner, executor = pair
    writer = desk.scene.writer
    record = further(desk, writer, PROGRAM_KIND)
    name(desk, executor)
    features(desk, executor, MEASUREMENT)
    item = sealed(desk, runner, executor, record)
    assert hand(desk, runner, record, [item]).json() == {"handed": False, "confirmed": False, "outcome": None}
    assert stored(desk) == []
    first = further(desk, writer)
    assert hand(desk, runner, first, [sealed(desk, runner, executor, first)]).json()["handed"] is True
    assert [row[1] for row in stored(desk)] == [executor.id]
    newer, _ = desk.fleet.platform_device()
    join(desk, newer)
    name(desk, newer)
    items = [item, sealed(desk, runner, newer, record)]
    assert hand(desk, runner, record, items).json() == {"handed": True, "confirmed": False, "outcome": None}

    def listed(device: Actor) -> list[str]:
        return [found["subscription_id"] for found in central_state(desk, device)["renewals"]]

    assert (listed(executor), listed(newer)) == ([first["header"]["id"]], [record["header"]["id"]])
    # the executor goes back to an older release: the copy waits until it, or a newer one, takes the kind again
    features(desk, newer, MEASUREMENT)
    assert listed(newer) == []
    features(desk, newer, MEASUREMENT, PROGRAM_RENEWAL)
    assert listed(newer) == [record["header"]["id"]]
    # what becomes of the record changes nothing of its copy: it is gone, then its ID is one of the first kind
    features(desk, newer, MEASUREMENT)
    removed(desk, writer, record)
    assert listed(newer) == []
    again = further(desk, writer, KIND, record["header"]["id"])
    assert listed(newer) == []
    # its generation says that a renewal handed over now is of the login that is there, which every executor takes
    assert hand(desk, runner, again, [sealed(desk, runner, newer, again)]).json()["handed"] is True
    assert listed(newer) == [record["header"]["id"]]
    features(desk, newer, MEASUREMENT, PROGRAM_RENEWAL)
    assert listed(newer) == [record["header"]["id"]] * 2
    kinds = desk.world.rows("SELECT kind FROM hub.renewal_handover ORDER BY created_at, id")
    assert kinds == [(KIND,), (PROGRAM_KIND,), (KIND,)]


def test_a_renewal_of_the_first_kind_is_listed_to_every_executor_after_its_record_is_gone(
    desk: Desk, pair: tuple[Actor, Actor]
) -> None:
    runner, executor = pair
    writer = desk.scene.writer
    record = further(desk, writer)
    name(desk, executor)
    features(desk, executor, MEASUREMENT)
    assert hand(desk, runner, record, [sealed(desk, runner, executor, record)]).json()["handed"] is True
    removed(desk, writer, record)
    assert len(central_state(desk, executor)["renewals"]) == 1
    again = further(desk, writer, KIND, record["header"]["id"])
    assert hand(desk, runner, again, [sealed(desk, runner, executor, again)]).json()["handed"] is True
    assert len(central_state(desk, executor)["renewals"]) == 2


# -- the generation of a renewal ---------------------------------------------------------------------------------------


@EVERY_KIND
def test_a_login_stored_again_under_its_id_is_never_told_the_end_of_the_former_one(
    desk: Desk, pair: tuple[Actor, Actor], kind: str
) -> None:
    """The record is deleted and created again under its ID and reaches the version a renewal was handed over for
    before: the new renewal is stored and waits for its own confirmation, else the sender deletes its only copy."""
    runner, executor = pair
    writer = desk.scene.writer
    name(desk, executor)
    waiting = {"handed": True, "confirmed": False, "outcome": None}
    former = further(desk, writer, kind)
    assert hand(desk, runner, former, [sealed(desk, runner, executor, former)]).json() == waiting
    confirmed_by(desk, executor, central_state(desk, executor)["renewals"][0]["handover_id"])
    assert hand(desk, runner, former, [sealed(desk, runner, executor, former)]).json()["confirmed"] is True
    removed(desk, writer, former)
    present = further(desk, writer, kind, former["header"]["id"])
    assert crypto.renewal_generation(present) != crypto.renewal_generation(former)
    items = [sealed(desk, runner, executor, present)]
    assert hand(desk, runner, present, items).json() == waiting
    [listed] = central_state(desk, executor)["renewals"]
    assert (listed["generation"], listed["sealed"]) == (crypto.renewal_generation(present), items[0]["sealed"])
    confirmed_by(desk, executor, listed["handover_id"], "superseded")
    assert hand(desk, runner, present, items).json() == {**waiting, "confirmed": True, "outcome": "superseded"}
    assert [row[4] for row in stored(desk)] == ["written", "superseded"]


@EVERY_KIND
def test_a_late_confirmation_of_the_former_login_ends_only_its_own_renewal(
    desk: Desk, pair: tuple[Actor, Actor], kind: str
) -> None:
    runner, executor = pair
    writer = desk.scene.writer
    name(desk, executor)
    waiting = {"handed": True, "confirmed": False, "outcome": None}
    former = further(desk, writer, kind)
    assert hand(desk, runner, former, [sealed(desk, runner, executor, former)]).json() == waiting
    removed(desk, writer, former)
    present = further(desk, writer, kind, former["header"]["id"])
    items = [sealed(desk, runner, executor, present)]
    assert hand(desk, runner, present, items).json() == waiting
    listed = {found["generation"]: found["handover_id"] for found in central_state(desk, executor)["renewals"]}
    # the executor confirms the former login only now
    confirmed_by(desk, executor, listed[crypto.renewal_generation(former)], "gone")
    assert hand(desk, runner, present, items).json() == waiting
    assert hand(desk, runner, former, [sealed(desk, runner, executor, former)]).json() == {
        "handed": True,
        "confirmed": True,
        "outcome": "gone",
    }
    [still] = central_state(desk, executor)["renewals"]
    assert still["handover_id"] == listed[crypto.renewal_generation(present)]
    # and the other way round: the end of the present one says nothing about another generation
    confirmed_by(desk, executor, still["handover_id"])
    assert hand(desk, runner, present, items).json()["outcome"] == "written"
    assert sorted(row[4] for row in stored(desk)) == ["gone", "written"]


@EVERY_KIND
def test_an_older_runner_is_told_the_end_only_while_no_login_of_the_id_was_deleted(
    desk: Desk, pair: tuple[Actor, Actor], kind: str
) -> None:
    """A request without a generation: it is handed over and confirmed as before, but once a record of the ID was
    deleted nobody can tell which login it means, and the runner keeps its row until it names the generation."""
    runner, executor = pair
    writer = desk.scene.writer
    name(desk, executor)
    waiting = {"handed": True, "confirmed": False, "outcome": None}
    record = further(desk, writer, kind)
    item = sealed(desk, runner, executor, record, legacy=True)
    assert hand(desk, runner, record, [item]).json() == waiting
    [listed] = central_state(desk, executor)["renewals"]
    assert not {"generation", "generation_sig"} & set(listed)  # an older executor gets the entry it knows
    # the updated runner hands the same row over once more, with its generation
    named = sealed(desk, runner, executor, record)
    assert hand(desk, runner, record, [named]).json() == waiting
    confirmed_by(desk, executor, listed["handover_id"])
    assert hand(desk, runner, record, [item]).json() == {**waiting, "confirmed": True, "outcome": "written"}
    assert hand(desk, runner, record, [named]).json() == waiting
    removed(desk, writer, record)
    present = further(desk, writer, kind, record["header"]["id"])
    late = sealed(desk, runner, executor, present, legacy=True)
    assert hand(desk, runner, present, [late]).json() == waiting
    assert len(stored(desk)) == 2  # the ended copy is there already
    assert hand(desk, runner, present, [sealed(desk, runner, executor, present)]).json() == waiting
    assert len(stored(desk)) == 3
    for found in central_state(desk, executor)["renewals"]:
        confirmed_by(desk, executor, found["handover_id"])
    assert hand(desk, runner, present, [late]).json() == waiting
    assert hand(desk, runner, present, [sealed(desk, runner, executor, present)]).json()["outcome"] == "written"


@EVERY_KIND
def test_a_generation_the_sender_did_not_sign_is_refused(desk: Desk, pair: tuple[Actor, Actor], kind: str) -> None:
    runner, executor = pair
    writer = desk.scene.writer
    record, other = further(desk, writer, kind), further(desk, writer, kind)
    name(desk, executor)
    good = sealed(desk, runner, executor, record)
    legacy = sealed(desk, runner, executor, record, legacy=True)
    body = {"subscription_id": record["header"]["id"], "owner_id": writer.id, "base_version": 1}
    generation = crypto.renewal_generation(record)
    forged = {**good, "generation_sig": good["sig"]}
    refused: tuple[tuple[Json, str], ...] = (
        ({"items": [good]}, "params_invalid"),
        ({"items": [legacy], "generation": generation}, "params_invalid"),
        ({"items": [good, legacy], "generation": generation}, "params_invalid"),
        ({"items": [forged], "generation": generation}, "signature_invalid"),
        ({"items": [good], "generation": crypto.renewal_generation(other)}, "signature_invalid"),
    )
    for sent, error in refused:
        assert desk.client(runner).post(HANDOVERS, json={**body, **sent}).json()["error"] == error
    assert stored(desk) == []


MIGRATION = (
    Path(__file__).resolve().parents[4] / "src/agent_hub/db/migrations/20261229075000_renewal_generation.sql"
).read_text(encoding="utf-8")


def test_the_migration_fills_the_kind_of_the_rows_there_are(
    desk: Desk, pair: tuple[Actor, Actor], owner: psycopg.Connection[Any]
) -> None:
    """Rows of the store before the migration, whose constraint had no name: each gets the kind of the record that
    existed when it was handed over, and none where that is not known. Run as the schema's owner."""
    runner, executor = pair
    writer = desk.scene.writer

    def gone(kind: str) -> str:
        record = further(desk, writer, kind)
        removed(desk, writer, record)
        return str(record["header"]["id"])

    def deleted_at(record_id: str) -> Any:
        rows = desk.world.rows(
            "SELECT changed_at FROM hub.row_history WHERE table_name = 'credential' AND op = 'delete'"
            " AND row_key ->> 'id' = %s",
            record_id,
        )
        return rows[0][0]

    second, hour = timedelta(seconds=1), timedelta(hours=1)
    later = max(desk.hub.clock(), desk.world.rows("SELECT clock_timestamp()")[0][0]) + hour
    rows: list[tuple[str, Any, str | None]] = [
        (further(desk, writer, kind)["header"]["id"], later, kind) for kind in (KIND, PROGRAM_KIND)
    ]
    for kind in (KIND, PROGRAM_KIND):
        record_id = gone(kind)
        rows.append((record_id, deleted_at(record_id) - second, kind))
    rows.append((uuid7(), later, None))  # an ID the hub knows nothing of
    reused = gone(PROGRAM_KIND)
    further(desk, writer, KIND, reused)
    # its first row is of the login of then; the second one may be of either
    rows += [(reused, deleted_at(reused) - second, PROGRAM_KIND), (reused, deleted_at(reused) + hour, None)]
    with owner.transaction():
        owner.execute("UPDATE hub.credential SET created_at = %s WHERE id = %s", (deleted_at(reused) + second, reused))
        without_the_mark(owner)
        owner.execute(
            "ALTER TABLE hub.renewal_handover DROP CONSTRAINT renewal_handover_once,"
            " DROP COLUMN generation, DROP COLUMN generation_sig, DROP COLUMN kind,"
            " ADD UNIQUE (device_id, subscription_id, base_version, executor_id, executor_seq)"
        )
        for number, (subscription, at, _kind) in enumerate(rows):
            owner.execute(
                "INSERT INTO hub.renewal_handover (id, device_id, executor_id, executor_seq, subscription_id, owner_id,"
                " base_version, sealed, sig, created_at) VALUES (%s, %s, %s, 1, %s, %s, %s, %s, %s, %s)",
                (uuid7(), runner.id, executor.id, subscription, writer.id, number, b"\x00" * 64, b"\x00" * 64, at),
            )
        owner.execute(MIGRATION)
    found = desk.world.rows("SELECT kind, generation FROM hub.renewal_handover ORDER BY base_version")
    assert found == [(kind, None) for _subscription, _at, kind in rows]
    uniques = desk.world.rows(
        "SELECT conname FROM pg_constraint WHERE conrelid = 'hub.renewal_handover'::regclass AND contype = 'u'"
    )
    assert uniques == [("renewal_handover_once",)]


# -- the kind is known before anything is stored -----------------------------------------------------------------------

KIND_CHANGE = pytest.mark.parametrize(
    ("before", "now"), [(KIND, PROGRAM_KIND), (PROGRAM_KIND, KIND)], ids=["first-to-second", "second-to-first"]
)
TAKES_BOTH = pytest.mark.parametrize("both", [True, False], ids=["takes-both", "takes-the-first"])
NOT_HANDED = {"handed": False, "confirmed": False, "outcome": None}
WAITING = {"handed": True, "confirmed": False, "outcome": None}


def announce(desk: Desk, executor: Actor, *, both: bool) -> None:
    features(desk, executor, MEASUREMENT, *([PROGRAM_RENEWAL] if both else []))


def kinds_stored(desk: Desk) -> list[str | None]:
    return [row[0] for row in desk.world.rows("SELECT kind FROM hub.renewal_handover ORDER BY created_at, id")]


def handed_and_listed(desk: Desk, runner: Actor, executor: Actor, record: Json, *, legacy: bool = False) -> bool:
    """Hand the renewal over; `handed` says exactly whether the executor is listed a copy of this record."""
    answer = hand(desk, runner, record, [sealed(desk, runner, executor, record, legacy=legacy)]).json()
    listed = [found["subscription_id"] for found in central_state(desk, executor)["renewals"]]
    assert answer == (WAITING if answer["handed"] else NOT_HANDED)
    assert (record["header"]["id"] in listed) is answer["handed"]
    return bool(answer["handed"])


@KIND_CHANGE
@TAKES_BOTH
@pytest.mark.parametrize("legacy", [False, True], ids=["generation", "no-generation"])
def test_a_renewal_of_an_id_both_programs_used_is_handed_only_to_an_executor_that_is_listed_it(  # noqa: PLR0917
    desk: Desk, pair: tuple[Actor, Actor], before: str, now: str, both: bool, legacy: bool
) -> None:
    """The ID held a login of the other program before. The generation of the present record names its kind; without
    one the renewal may be of either, so an executor of the first kind alone gets nothing and the device writes it."""
    runner, executor = pair
    writer = desk.scene.writer
    name(desk, executor)
    announce(desk, executor, both=both)
    former = further(desk, writer, before)
    removed(desk, writer, former)
    present = further(desk, writer, now, former["header"]["id"])
    expected = both or (now == KIND and not legacy)
    assert handed_and_listed(desk, runner, executor, present, legacy=legacy) is expected
    assert kinds_stored(desk) == ([None if legacy else now] if expected else [])
    # a renewal of the login that is gone, never handed over before: it may be of either kind
    late = handed_and_listed(desk, runner, executor, former) if both or not expected else None
    assert late in {both, None}
    if both:
        assert kinds_stored(desk) == [None if legacy else now, None]


@KIND_CHANGE
@TAKES_BOTH
def test_a_copy_stored_without_a_kind_gets_it_with_the_next_hand_over(
    desk: Desk, pair: tuple[Actor, Actor], before: str, now: str, both: bool
) -> None:
    """A row of the hub code of before, which stored none although the generation is the present record's: it was
    listed to no executor of the first kind alone while the device was told `handed`."""
    runner, executor = pair
    writer = desk.scene.writer
    name(desk, executor)
    former = further(desk, writer, before)
    removed(desk, writer, former)
    present = further(desk, writer, now, former["header"]["id"])
    assert handed_and_listed(desk, runner, executor, present)
    desk.world.rows("UPDATE hub.renewal_handover SET kind = NULL RETURNING id")
    announce(desk, executor, both=both)
    expected = both or now == KIND
    assert handed_and_listed(desk, runner, executor, present) is expected
    assert kinds_stored(desk) == [now if expected else None]
    assert len(desk.audit("renewal_handover.put")) == (2 if expected else 1)
    assert handed_and_listed(desk, runner, executor, present) is expected
    assert len(desk.audit("renewal_handover.put")) == (2 if expected else 1)  # the same again changes nothing


@EVERY_KIND
@pytest.mark.parametrize("lower_first", [True, False], ids=["lower-id-first", "higher-id-first"])
def test_a_hand_over_and_a_confirmation_lock_the_copies_in_one_order(
    desk: Desk, pair: tuple[Actor, Actor], monkeypatch: pytest.MonkeyPatch, kind: str, lower_first: bool
) -> None:
    """Two executors hold a copy without a kind, stored in either order of their IDs. While another transaction holds
    the lower one, a hand-over that names their kind leaves it out and waits for nothing, because it holds the lock a
    confirmation takes after its rows; a confirmation waits for it without holding the higher one. So neither can wait
    for the other in a circle."""
    runner, executor = pair
    pool = desk.hub.pool
    record = further(desk, desk.scene.writer, kind)
    second, _ = desk.fleet.platform_device()
    join(desk, second)
    for device in (executor, second):
        name(desk, device)
    lower, higher = sorted((uuid7(), uuid7()), key=str)
    given = iter((lower, higher) if lower_first else (higher, lower))
    items = [sealed(desk, runner, device, record) for device in (second, executor)]
    with monkeypatch.context() as patch:
        patch.setattr(renewals, "uuid7", lambda: next(given))
        assert hand(desk, runner, record, items).json() == WAITING
    desk.world.rows("UPDATE hub.renewal_handover SET kind = NULL RETURNING id")
    of_executor = "SELECT id::text FROM hub.renewal_handover WHERE executor_id = %s"
    [(mine,)] = desk.world.rows(of_executor, executor.id)
    confirmation = {"handover_id": mine, "outcome": "written"}
    kinds = "SELECT id::text, kind FROM hub.renewal_handover"
    with ThreadPoolExecutor(1) as threads:
        with pool.connection() as holder, holder.transaction():
            holder.execute("SELECT 1 FROM hub.renewal_handover WHERE id = %s FOR UPDATE", (lower,))
            assert threads.submit(hand, desk, runner, record, items).result(timeout=30).json() == WAITING
            assert dict(desk.world.rows(kinds)) == {str(lower): None, str(higher): kind}
            confirmed = threads.submit(desk.client(executor).post, f"{HANDOVERS}/confirm", json=confirmation)
            until_waiting(pool, what="the confirmation")
            with pool.connection() as probe:
                free = "SELECT 1 FROM hub.renewal_handover WHERE id = %s FOR UPDATE SKIP LOCKED"
                assert probe.execute(free, (higher,)).fetchone() == (1,)
        assert confirmed.result(timeout=30).status_code == 200
    assert [row[4] for row in stored(desk)] == ["written", "written"]
    puts = desk.world.rows(
        "SELECT detail ->> 'executors' FROM hub.audit WHERE action = 'renewal_handover.put' ORDER BY seq"
    )
    assert puts == [("2",), ("1",)]  # the copies stored, then the copy that got its kind
    assert len(desk.audit("renewal_handover.confirm")) == 1


@KIND_CHANGE
@TAKES_BOTH
def test_a_copy_keeps_its_kind_after_the_other_program_took_the_id(
    desk: Desk, pair: tuple[Actor, Actor], before: str, now: str, both: bool
) -> None:
    runner, executor = pair
    writer = desk.scene.writer
    name(desk, executor)
    former = further(desk, writer, before)
    assert handed_and_listed(desk, runner, executor, former)
    removed(desk, writer, former)
    further(desk, writer, now, former["header"]["id"])
    announce(desk, executor, both=both)
    assert handed_and_listed(desk, runner, executor, former) is (both or before == KIND)
    assert kinds_stored(desk) == [before]


@EVERY_KIND
@pytest.mark.parametrize("central", [True, False], ids=["recipient", "no-recipient"])
def test_the_two_fields_of_a_generation_come_together_whoever_the_renewal_is_for(
    desk: Desk, pair: tuple[Actor, Actor], kind: str, central: bool
) -> None:
    """contracts/changes/PR-4294.md: all of them or none, else `400 params_invalid` at `/generation`; null is no value
    of either. Both are judged before the hub asks whether anybody takes the renewal."""
    runner, executor = pair
    record = further(desk, desk.scene.writer, kind)
    if central:
        name(desk, executor)
    signed = sealed(desk, runner, executor, record)
    unsigned = {key: value for key, value in signed.items() if key != "generation_sig"}
    null = {**signed, "generation_sig": None}
    named = {"generation": crypto.renewal_generation(record)}
    at_generation = ("params_invalid", ["/generation"])
    refused: tuple[tuple[Json, tuple[str, list[str]]], ...] = (
        ({"items": [signed]}, at_generation),
        ({"items": [unsigned, signed]}, at_generation),
        ({**named, "items": [unsigned]}, at_generation),
        ({**named, "items": [signed, unsigned]}, at_generation),
        ({"generation": None, "items": [signed]}, ("request_invalid", ["/generation"])),
        ({"generation": None, "items": [unsigned]}, ("request_invalid", ["/generation"])),
        ({**named, "items": [null]}, ("request_invalid", ["/items/0/generation_sig"])),
        ({"items": [null]}, ("request_invalid", ["/items/0/generation_sig"])),
    )
    body = {"subscription_id": record["header"]["id"], "owner_id": desk.scene.writer.id, "base_version": 1}
    for sent, (error, pointers) in refused:
        answer = desk.client(runner).post(HANDOVERS, json={**body, **sent}, extensions=UNCHECKED)
        assert (answer.status_code, answer.json()) == (400, {"error": error, "detail": {"pointers": pointers}}), sent
    assert stored(desk) == []
    for taken in ({**named, "items": [signed]}, {"items": [unsigned]}):
        answer = desk.client(runner).post(HANDOVERS, json={**body, **taken})
        assert answer.json() == (WAITING if central else NOT_HANDED), answer.text


# -- a confirmation names its generation -------------------------------------------------------------------------------

FORMER_CONFIRM = (
    "UPDATE hub.renewal_handover SET confirmed_at = %s, confirmed_by = %s, outcome = %s"
    " WHERE device_id = %s AND subscription_id = %s AND base_version = %s AND confirmed_at IS NULL"
)
FORMER_REFUSE = (
    "UPDATE hub.renewal_handover SET confirmed_at = %s, confirmed_by = %s, outcome = %s"
    " WHERE id = %s AND confirmed_at IS NULL"
)
"""The two confirmations of the hub code from before the generations (`renewals.confirm` before pull request #4294),
word for word: it runs on the migrated schema during a deployment and after a rollback."""


def former_code(desk: Desk, executor: Actor, handover: str, outcome: str) -> int:
    """`renewals.confirm` of the hub code from before the generations; the rows it changed."""
    found = "SELECT device_id, subscription_id, base_version FROM hub.renewal_handover WHERE id = %s"
    now = desk.hub.clock()
    with desk.hub.pool.connection() as connection, connection.transaction():
        row = connection.execute(found, (handover,)).fetchone()
        assert row is not None
        if outcome == renewals.REFUSED:
            return connection.execute(FORMER_REFUSE, (now, executor.id, outcome, handover)).rowcount
        return connection.execute(FORMER_CONFIRM, (now, executor.id, outcome, *row)).rowcount


def handover_of(desk: Desk, executor: Actor, record: Json) -> str:
    generation = crypto.renewal_generation(record)
    listed = central_state(desk, executor)["renewals"]
    return str(next(found["handover_id"] for found in listed if found.get("generation") == generation))


@EVERY_KIND
@pytest.mark.parametrize("outcome", renewals.OUTCOMES)
def test_the_hub_code_of_before_ends_no_renewal_of_a_named_login(
    desk: Desk, pair: tuple[Actor, Actor], kind: str, outcome: str
) -> None:
    """Its late confirmation of login A would close the open row of login B under the same ID and version, and the
    device would delete the only copy of B's rotated refresh token."""
    runner, executor = pair
    writer = desk.scene.writer
    name(desk, executor)
    former = further(desk, writer, kind)
    assert hand(desk, runner, former, [sealed(desk, runner, executor, former)]).json() == WAITING
    removed(desk, writer, former)
    present = further(desk, writer, kind, former["header"]["id"])
    items = [sealed(desk, runner, executor, present)]
    assert hand(desk, runner, present, items).json() == WAITING
    first, second = handover_of(desk, executor, former), handover_of(desk, executor, present)
    assert former_code(desk, executor, first, outcome) == 0
    assert former_code(desk, executor, second, outcome) == 0
    # back on this code: both are open and listed, and each is ended by its own confirmation alone
    assert hand(desk, runner, present, items).json() == WAITING
    confirmed_by(desk, executor, first, outcome)
    assert hand(desk, runner, present, items).json() == WAITING
    assert handover_of(desk, executor, present) == second
    confirmed_by(desk, executor, second, outcome)
    assert hand(desk, runner, present, items).json() == {"handed": True, "confirmed": True, "outcome": outcome}
    rows = desk.world.rows("SELECT generation = confirmed_generation FROM hub.renewal_handover")
    assert rows == [(True,), (True,)]


@EVERY_KIND
@pytest.mark.parametrize("outcome", renewals.OUTCOMES)
def test_the_hub_code_of_before_ends_a_renewal_without_a_generation_as_before(
    desk: Desk, pair: tuple[Actor, Actor], kind: str, outcome: str
) -> None:
    """A renewal of an older runner, which names none: confirmed as before, and the named copy beside it stays open."""
    runner, executor = pair
    record = further(desk, desk.scene.writer, kind)
    name(desk, executor)
    legacy = [sealed(desk, runner, executor, record, legacy=True)]
    assert hand(desk, runner, record, legacy).json() == WAITING
    [unnamed] = central_state(desk, executor)["renewals"]
    named = [sealed(desk, runner, executor, record)]
    assert hand(desk, runner, record, named).json() == WAITING
    assert former_code(desk, executor, unnamed["handover_id"], outcome) == 1
    assert hand(desk, runner, record, legacy).json() == {"handed": True, "confirmed": True, "outcome": outcome}
    assert hand(desk, runner, record, named).json() == WAITING


PROOF = (
    Path(__file__).resolve().parents[4] / "src/agent_hub/db/migrations/20261229090300_renewal_proof.sql"
).read_text(encoding="utf-8")


def without_the_settlement(owner: psycopg.Connection[Any]) -> None:
    """Without the trigger of `20261229170000_renewal_settled`, inside the caller's transaction."""
    owner.execute("DROP TRIGGER IF EXISTS renewal_handover_settled ON hub.renewal_handover")
    owner.execute("DROP FUNCTION IF EXISTS hub.renewal_handover_settled()")


def without_the_proof(owner: psycopg.Connection[Any]) -> None:
    """The schema before `20261229090300_renewal_proof`."""
    with owner.transaction():
        without_the_settlement(owner)
        owner.execute("DROP TRIGGER renewal_handover_proof ON hub.renewal_handover")
        owner.execute("DROP FUNCTION hub.renewal_handover_proof()")
        owner.execute("ALTER TABLE hub.renewal_handover DROP COLUMN confirmed_generation")


def newly_handed(desk: Desk, runner: Actor, executor: Actor, record: Json, *, legacy: bool = False) -> str:
    """Hand the renewal of `record` over; the ID of its new copy."""
    desk.hub.clock.advance(1)
    seen = set(rows_listed(desk, executor))
    items = [sealed(desk, runner, executor, record, legacy=legacy)]
    assert hand(desk, runner, record, items).json()["handed"] is True
    [new] = set(rows_listed(desk, executor)) - seen
    return new


@EVERY_KIND
def test_the_migration_opens_the_confirmations_nobody_can_assign_once(
    desk: Desk, pair: tuple[Actor, Actor], owner: psycopg.Connection[Any], kind: str
) -> None:
    """Rows the hub code of before confirmed on the schema without the proof: two logins one confirmation closed are
    open again, everything only one login can be meant by stays, and the next confirmation is the last."""
    runner, executor = pair
    writer = desk.scene.writer
    name(desk, executor)
    without_the_proof(owner)

    def handed(record: Json, *, legacy: bool = False) -> str:
        return newly_handed(desk, runner, executor, record, legacy=legacy)

    def again(record: Json) -> Json:
        removed(desk, writer, record)
        return further(desk, writer, kind, record["header"]["id"])

    # one login alone, and a refusal beside another login
    alone, refusing = further(desk, writer, kind), further(desk, writer, kind)
    stays = [handed(alone), handed(refusing)]
    assert former_code(desk, executor, stays[0], "written") == 1
    refused_beside = again(refusing)
    beside = handed(refused_beside)
    assert former_code(desk, executor, stays[1], "refused") == 1
    # two logins one confirmation closed, the first of them handed over without a name as well
    first = further(desk, writer, kind)
    unnamed, named = handed(first, legacy=True), handed(first)
    present = again(first)
    second = handed(present)
    assert former_code(desk, executor, named, "gone") == 3
    # a login that came after the confirmation of the one before it
    earlier = further(desk, writer, kind)
    stays += [unnamed, handed(earlier)]
    assert former_code(desk, executor, stays[-1], "superseded") == 1
    later = handed(again(earlier))

    with owner.transaction():
        owner.execute(PROOF)
    rows = desk.world.rows("SELECT id::text, outcome FROM hub.renewal_handover WHERE confirmed_at IS NOT NULL")
    assert dict(rows) == dict(zip(stays, ["written", "refused", "gone", "superseded"], strict=True))
    kept = desk.world.rows(
        "SELECT row_key ->> 'id', old_values ->> 'outcome', old_values ->> 'confirmed_by', op, sel_kind"
        " FROM hub.row_history WHERE table_name = 'renewal_handover'"
    )
    assert sorted(kept) == sorted((row, "gone", executor.id, "update", "hub") for row in (named, second))
    listed = [found["handover_id"] for found in central_state(desk, executor)["renewals"]]
    assert sorted(listed) == sorted([beside, named, second, later])
    # the device is not told the end of the other login, and the executor ends each once
    items = [sealed(desk, runner, executor, present)]
    assert hand(desk, runner, present, items).json() == WAITING
    confirmed_by(desk, executor, named, "gone")
    assert hand(desk, runner, present, items).json() == WAITING
    confirmed_by(desk, executor, second)
    assert hand(desk, runner, present, items).json() == {"handed": True, "confirmed": True, "outcome": "written"}
    left = {found["handover_id"] for found in central_state(desk, executor)["renewals"]}
    assert left == {beside, later}


REOPENED_ENDED = (
    Path(__file__).resolve().parents[4] / "src/agent_hub/db/migrations/20261229104700_renewal_reopened_ended.sql"
).read_text(encoding="utf-8")
CONFIRM_4294 = (
    "UPDATE hub.renewal_handover SET confirmed_at = %s, confirmed_by = %s, outcome = %s"
    " WHERE (device_id, subscription_id, base_version, generation) ="
    " (SELECT device_id, subscription_id, base_version, generation FROM hub.renewal_handover WHERE id = %s)"
    " AND confirmed_at IS NULL RETURNING id::text"
)
"""What the confirmation of the hub code of pull request #4294 changes: the rows of one generation, without its name."""


def two_logins(
    desk: Desk, pair: tuple[Actor, Actor], kind: str, outcome: str, *, edited: bool = False
) -> tuple[Json, str, str]:
    """Two logins of one ID with a copy each, both confirmed: the second record and the two copies. `edited`: the first
    record was written once more before it was removed."""
    runner, executor = pair
    writer = desk.scene.writer
    first = further(desk, writer, kind)
    former = newly_handed(desk, runner, executor, first)
    if edited:
        by_the_owner(desk, writer, first, 2, primary=False)
    removed(desk, writer, first)
    second = further(desk, writer, kind, first["header"]["id"])
    latter = newly_handed(desk, runner, executor, second)
    for row in (former, latter):
        desk.hub.clock.advance(1)
        assert desk.world.rows(CONFIRM_4294, desk.hub.clock(), executor.id, outcome, row) == [(row,)]
    return second, former, latter


def mark_relogin(desk: Desk, device: Actor, owner: Actor, record: Json) -> None:
    """The mark of a device that lost the race, in place of version 1 of the record."""
    online(desk, device)
    assert claim(desk, device, owner, record)
    header, body = record["header"], {"email": "login@example.invalid", "relogin": "renewal_refused"}
    mark = desk.record(owner, header["kind"], record_id=header["id"], version=2, author=device, body=body)
    assert device_put(desk, device, owner, mark, 1).json() == {"version": 2}


def confirmations(desk: Desk) -> dict[str, tuple[Any, ...]]:
    """`confirmed_at`, `confirmed_by` and `outcome` of every copy."""
    rows = desk.world.rows("SELECT id::text, confirmed_at, confirmed_by::text, outcome FROM hub.renewal_handover")
    return {row[0]: tuple(row[1:]) for row in rows}


def record_of(desk: Desk, record: Json) -> list[tuple[Any, ...]]:
    """What the hub stores of the record."""
    query = "SELECT version, header_text, ct, sig, updated_at FROM hub.credential WHERE id = %s"
    return list(desk.world.rows(query, record["header"]["id"]))


@EVERY_KIND
@pytest.mark.parametrize("apart", [True, False], ids=["a-hub-in-between", "in-one-go"])
def test_a_renewal_opened_again_is_ended_again_once_its_record_moved_on(
    desk: Desk, pair: tuple[Actor, Actor], owner: psycopg.Connection[Any], kind: str, apart: bool
) -> None:
    """A rightly confirmed renewal that `20261229090300_renewal_proof` opened, and whose record holds a later renewal
    with the same refresh token: an executor without `renewal.outdated` would write the older access token over it."""
    runner, executor = pair
    writer = desk.scene.writer
    name(desk, executor)
    without_the_proof(owner)

    # the finding: the renewal was written as version 2, and a later one of the same refresh token as version 3
    moved, moved_former, moved_on = two_logins(desk, pair, kind, "written")
    for version in (2, 3):
        by_the_owner(desk, writer, moved, version, primary=False)
    # nothing was written over the base of this one
    _, unchanged_former, unchanged = two_logins(desk, pair, kind, "superseded")
    gone, gone_former, gone_latter = two_logins(desk, pair, kind, "gone")
    removed(desk, writer, gone)
    since, since_former, since_latter = two_logins(desk, pair, kind, "written")
    for version in (2, 3):
        by_the_owner(desk, writer, since, version, primary=False)
    # open because nobody confirmed it yet, although its record moved on
    waiting = further(desk, writer, kind)
    never = newly_handed(desk, runner, executor, waiting)
    by_the_owner(desk, writer, waiting, 2, primary=False)
    before, present = confirmations(desk), record_of(desk, moved)
    assert present[0][0] == 3

    if apart:
        with owner.transaction():
            owner.execute(PROOF)
        assert {row for row, found in confirmations(desk).items() if found[0] is None} == set(before)
        desk.hub.clock.advance(1)
        confirmed_by(desk, executor, since_latter, "superseded")
        before[since_latter] = confirmations(desk)[since_latter]
        assert before[since_latter][2] == "superseded"
        with owner.transaction():
            owner.execute(REOPENED_ENDED)
    else:
        with owner.transaction():
            owner.execute(PROOF)
            owner.execute(REOPENED_ENDED)

    # every confirmation is back as it was; open are only the renewal of a present record and the one never confirmed
    opened = (None, None, None)
    assert confirmations(desk) == {**before, unchanged: opened, never: opened}
    assert [found["handover_id"] for found in central_state(desk, executor)["renewals"]] == [unchanged, never]
    assert record_of(desk, moved) == present
    named = desk.world.rows(
        "SELECT id::text FROM hub.renewal_handover WHERE confirmed_at IS NOT NULL"
        " AND confirmed_generation IS DISTINCT FROM generation"
    )
    assert named == []
    ended = {moved_former, moved_on, unchanged_former, gone_former, gone_latter, since_former}
    if not apart:
        ended.add(since_latter)
    kept = desk.world.rows(
        "SELECT row_key ->> 'id', old_values, op, sel_kind FROM hub.row_history"
        " WHERE table_name = 'renewal_handover' AND old_values ->> 'confirmed_at' IS NULL"
    )
    empty = dict.fromkeys(("confirmed_at", "confirmed_by", "outcome", "confirmed_generation"))
    assert sorted(kept, key=lambda row: str(row[0])) == [(row, empty, "update", "hub") for row in sorted(ended)]
    # the one that stayed open ends as any other
    confirmed_by(desk, executor, unchanged)
    assert confirmations(desk)[unchanged][2] == "written"


@EVERY_KIND
def test_a_renewal_opened_again_stays_open_while_its_record_was_written_over_once(
    desk: Desk, pair: tuple[Actor, Actor], owner: psycopg.Connection[Any], kind: str
) -> None:
    """The row may hold the only copy of a rotated refresh token: an executor merges it into the mark `relogin` or into
    an owner's edit that directly replaced its base (`renewal.follows`). Two writes later, or for another login under
    the same ID and version, the row is ended."""
    _runner, executor = pair
    writer = desk.scene.writer
    name(desk, executor)
    without_the_proof(owner)

    marked, _, stays_marked = two_logins(desk, pair, kind, "gone")
    mark_relogin(desk, executor, writer, marked)
    # the login before had a version 1 that was written over as well, and the present record is at version 2 too
    renamed, former_login, stays_renamed = two_logins(desk, pair, kind, "gone", edited=True)
    by_the_owner(desk, writer, renamed, 2, primary=False)
    twice, _, written_twice = two_logins(desk, pair, kind, "gone")
    for version in (2, 3):
        by_the_owner(desk, writer, twice, version, primary=False)
    before = confirmations(desk)

    with owner.transaction():
        owner.execute(PROOF)
        owner.execute(REOPENED_ENDED)
    opened = (None, None, None)
    after = confirmations(desk)
    assert after == {**before, stays_marked: opened, stays_renamed: opened}
    assert (after[former_login][2], after[written_twice][2]) == ("gone", "gone")
    listed = [found["handover_id"] for found in central_state(desk, executor)["renewals"]]
    assert listed == [stays_marked, stays_renamed]


REOPENED = (
    Path(__file__).resolve().parents[4] / "src/agent_hub/db/migrations/20261229123000_renewal_reopened.sql"
).read_text(encoding="utf-8")
REOPENED_AT = (
    Path(__file__).resolve().parents[4] / "src/agent_hub/db/migrations/20261229133000_renewal_reopened_at.sql"
).read_text(encoding="utf-8")
SETTLED = (
    Path(__file__).resolve().parents[4] / "src/agent_hub/db/migrations/20261229170000_renewal_settled.sql"
).read_text(encoding="utf-8")
FORMER_OPEN = (
    "SELECT h.id::text FROM hub.renewal_handover h WHERE h.executor_id = %s AND h.confirmed_at IS NULL"
    " ORDER BY h.created_at, h.id"
)
"""The rows the hub code from before `20261229123000_renewal_reopened` takes for open."""


def without_the_mark(owner: psycopg.Connection[Any]) -> None:
    """The schema before `20261229123000_renewal_reopened`, inside the caller's transaction."""
    without_the_settlement(owner)
    owner.execute("DROP TRIGGER IF EXISTS renewal_handover_reopened ON hub.renewal_handover")
    owner.execute("DROP FUNCTION IF EXISTS hub.renewal_handover_reopened()")
    owner.execute("ALTER TABLE hub.renewal_handover DROP COLUMN IF EXISTS reopened, DROP COLUMN IF EXISTS reopened_at")


def the_mark(owner: psycopg.Connection[Any]) -> None:
    """The mark and its origin, given by their migrations to the rows there are."""
    with owner.transaction():
        without_the_mark(owner)
        for migration in (REOPENED, REOPENED_AT, SETTLED):
            owner.execute(migration)


def every_migration(owner: psycopg.Connection[Any]) -> None:
    """The five migrations from the proof to the settlement, in one go."""
    with owner.transaction():
        without_the_mark(owner)
        for migration in (PROOF, REOPENED_ENDED, REOPENED, REOPENED_AT, SETTLED):
            owner.execute(migration)


def rows_listed(desk: Desk, executor: Actor, headers: dict[str, str] | None = None) -> list[str]:
    asks = named(desk, executor) if headers is None else headers
    return [str(found["handover_id"]) for found in central_state(desk, executor, asks)["renewals"]]


@EVERY_KIND
@pytest.mark.parametrize("apart", [True, False], ids=["a-hub-in-between", "in-one-go"])
def test_a_renewal_opened_again_stays_recoverable_whatever_was_written_since(
    desk: Desk, pair: tuple[Actor, Actor], owner: psycopg.Connection[Any], kind: str, apart: bool
) -> None:
    """The number of writes since says nothing: two edits of the owner keep the refresh token, by which an executor
    recognises the login, and one write may be a competing renewal. So every row opened again waits for an executor
    that compares, but for a record that is gone and an ID that was removed since."""
    _runner, executor = pair
    writer = desk.scene.writer
    name(desk, executor)
    without_the_proof(owner)

    _, _, unchanged = two_logins(desk, pair, kind, "superseded")
    once, _, competing = two_logins(desk, pair, kind, "gone")
    by_the_owner(desk, writer, once, 2, primary=False)
    marked, _, relogin = two_logins(desk, pair, kind, "gone")
    mark_relogin(desk, executor, writer, marked)
    twice, _, edited = two_logins(desk, pair, kind, "written")
    settled, _, since = two_logins(desk, pair, kind, "written")
    again, _, reused = two_logins(desk, pair, kind, "gone")
    for record in (twice, settled):
        for version in (2, 3):
            by_the_owner(desk, writer, record, version, primary=False)
    # removed since: once for good, once with another login under the ID
    gone, _, removed_since = two_logins(desk, pair, kind, "gone")
    for record in (gone, again):
        by_the_owner(desk, writer, record, 2, primary=False)
        removed(desk, writer, record)
    further(desk, writer, kind, again["header"]["id"])
    never = newly_handed(desk, pair[0], executor, further(desk, writer, kind))
    before = confirmations(desk)

    if apart:
        with owner.transaction():
            owner.execute(PROOF)
        desk.hub.clock.advance(1)
        confirmed_by(desk, executor, since, "superseded")
        before[since] = confirmations(desk)[since]
        with owner.transaction():
            owner.execute(REOPENED_ENDED)
        assert confirmations(desk)[edited] == before[edited]  # the finding: ended, with the only copy of its token
        the_mark(owner)
    else:
        every_migration(owner)

    kept = [unchanged, competing, relogin, edited] + ([] if apart else [since])
    features(desk, executor, MEASUREMENT, PROGRAM_RENEWAL, RENEWAL_FRESHNESS)
    assert rows_listed(desk, executor) == [*kept, never]
    assert {removed_since, reused}.isdisjoint(rows_listed(desk, executor))
    # an executor that does not compare is given the renewal nobody opened again, and nothing else
    features(desk, executor, MEASUREMENT, PROGRAM_RENEWAL)
    assert rows_listed(desk, executor) == [never]
    # and so is every executor by the hub code of before, which cannot end the others either
    assert [row[0] for row in desk.world.rows(FORMER_OPEN, executor.id)] == [never]
    assert desk.world.rows(CONFIRM_4294, desk.hub.clock(), executor.id, "gone", edited) == []
    assert confirmations(desk) == before
    rows = desk.world.rows(
        "SELECT id::text, confirmed_generation = generation FROM hub.renewal_handover WHERE reopened"
    )
    assert sorted(rows) == sorted((row, True) for row in kept)
    # what the rows held is kept
    noted = desk.world.rows(
        "SELECT row_key ->> 'id', old_values FROM hub.row_history"
        " WHERE table_name = 'renewal_handover' AND old_values -> 'reopened' = 'false'::jsonb"
    )
    opened = dict.fromkeys(("confirmed_at", "confirmed_by", "outcome", "confirmed_generation"))
    still = {unchanged, competing, relogin}  # `20261229104700_renewal_reopened_ended` had left them open
    assert dict(noted) == {row: {"reopened": False, **(opened if row in still else {})} for row in kept}


@EVERY_KIND
def test_a_renewal_opened_again_is_handed_only_to_an_executor_that_compares(
    desk: Desk, pair: tuple[Actor, Actor], owner: psycopg.Connection[Any], kind: str
) -> None:
    """A copy for a further executor of a renewal opened again is one opened again as well, whichever hub code stores
    it, and the sender keeps its row until an executor that compares ended it."""
    runner, executor = pair
    name(desk, executor)
    without_the_proof(owner)
    present, _, latter = two_logins(desk, pair, kind, "gone")
    every_migration(owner)
    second, _ = desk.fleet.platform_device()
    join(desk, second)
    name(desk, second)
    items = [sealed(desk, runner, device, present) for device in (executor, second)]

    # no executor compares: it waits, nothing is stored and the device neither deletes nor writes it
    before = stored(desk)
    assert hand(desk, runner, present, items).json() == WAITING
    assert stored(desk) == before
    assert (rows_listed(desk, executor), rows_listed(desk, second)) == ([], [])
    # any other renewal reaches both of them meanwhile
    other = further(desk, desk.scene.writer, kind)
    assert hand(desk, runner, other, [sealed(desk, runner, device, other) for device in pair[1:]]).json() == WAITING
    [normal] = rows_listed(desk, executor)
    confirmed_by(desk, executor, normal)

    # one of them compares: it alone gets a copy, also after it went back to an older release and came again
    features(desk, second, MEASUREMENT, PROGRAM_RENEWAL, RENEWAL_FRESHNESS)
    assert hand(desk, runner, present, items).json() == WAITING
    [copy] = rows_listed(desk, second)
    assert rows_listed(desk, executor) == []
    features(desk, second, MEASUREMENT, PROGRAM_RENEWAL)
    assert rows_listed(desk, second) == []
    assert desk.world.rows(FORMER_OPEN, second.id) == []
    features(desk, second, MEASUREMENT, PROGRAM_RENEWAL, RENEWAL_FRESHNESS)
    assert rows_listed(desk, second) == [copy]
    # it ends every copy, the marked one of the other executor too
    desk.hub.clock.advance(1)
    confirmed_by(desk, second, copy, "superseded")
    assert hand(desk, runner, present, items).json() == {"handed": True, "confirmed": True, "outcome": "superseded"}
    ends = confirmations(desk)
    assert {ends[row][1:] for row in (latter, copy)} == {(second.id, "superseded")}
    assert desk.world.rows("SELECT id FROM hub.renewal_handover WHERE reopened") == []
    assert (rows_listed(desk, executor), rows_listed(desk, second)) == ([], [])


@EVERY_KIND
def test_a_refusal_ends_only_the_own_copy_of_a_renewal_opened_again(
    desk: Desk, pair: tuple[Actor, Actor], owner: psycopg.Connection[Any], kind: str
) -> None:
    runner, executor = pair
    name(desk, executor)
    without_the_proof(owner)
    present, _, latter = two_logins(desk, pair, kind, "written")
    every_migration(owner)
    second, _ = desk.fleet.platform_device()
    join(desk, second)
    name(desk, second)
    for device in (executor, second):
        features(desk, device, MEASUREMENT, PROGRAM_RENEWAL, RENEWAL_FRESHNESS)
    items = [sealed(desk, runner, device, present) for device in (executor, second)]
    assert hand(desk, runner, present, items).json() == WAITING
    confirmed_by(desk, executor, latter, "refused")
    assert hand(desk, runner, present, items).json() == WAITING
    [copy] = rows_listed(desk, second)
    assert rows_listed(desk, executor) == []
    confirmed_by(desk, second, copy, "refused")
    assert hand(desk, runner, present, items).json() == {"handed": True, "confirmed": True, "outcome": "refused"}


@EVERY_KIND
def test_a_later_copy_the_former_hub_code_stored_is_marked_by_the_migration(
    desk: Desk, pair: tuple[Actor, Actor], owner: psycopg.Connection[Any], kind: str
) -> None:
    """A copy for a further executor, stored while its renewal was open again without a mark, is of the same renewal:
    open to every executor it would reach one that does not compare."""
    runner, executor = pair
    name(desk, executor)
    without_the_proof(owner)
    present, _, latter = two_logins(desk, pair, kind, "gone")
    with owner.transaction():
        owner.execute(PROOF)
        owner.execute(REOPENED_ENDED)
    second, _ = desk.fleet.platform_device()
    join(desk, second)
    name(desk, second)
    assert hand(desk, runner, present, [sealed(desk, runner, second, present)]).json() == WAITING
    [later] = rows_listed(desk, second)
    the_mark(owner)
    assert (rows_listed(desk, executor), rows_listed(desk, second)) == ([], [])
    assert confirmations(desk)[later] == confirmations(desk)[latter]
    for device, row in ((executor, latter), (second, later)):
        features(desk, device, MEASUREMENT, PROGRAM_RENEWAL, RENEWAL_FRESHNESS)
        assert rows_listed(desk, device) == [row]


@EVERY_KIND
@pytest.mark.parametrize("migration", [REOPENED_ENDED, REOPENED, REOPENED_AT], ids=["ended", "reopened", "at"])
def test_the_migration_computes_the_generation_as_the_code_does(desk: Desk, kind: str, migration: str) -> None:
    found = re.search(r"encode\(sha256\(.*c\.sig\), 'hex'\)", migration)
    assert found is not None
    record = further(desk, desk.scene.writer, kind)
    rows = desk.world.rows(f"SELECT {found[0]} FROM hub.credential c WHERE c.id = %s", record["header"]["id"])
    assert rows == [(crypto.renewal_generation(record),)]


# -- the origin of a renewal opened again, and the end of a renewal ----------------------------------------------------

COMPARES = (MEASUREMENT, PROGRAM_RENEWAL, RENEWAL_FRESHNESS)
FORMER_INSERT = (
    "INSERT INTO hub.renewal_handover (id, device_id, executor_id, executor_seq, subscription_id, owner_id,"
    " base_version, sealed, sig, created_at, kind, generation, generation_sig)"
    " VALUES (%s, %s, %s, %s, %s, %s, 1, %s, %s, %s, %s, %s, %s)"
    " ON CONFLICT (device_id, subscription_id, base_version, generation, executor_id, executor_seq)"
    " DO NOTHING RETURNING id::text"
)
"""How the hub code from before `20261229133000_renewal_reopened_at` stores a copy, for every executor it knows."""


def former_copy(desk: Desk, runner: Actor, executor: Actor, record: Json, *, legacy: bool = False) -> tuple[Any, ...]:
    """The values of `FORMER_INSERT`; `legacy`: without a generation."""
    signature = b"\x00" * 64
    return (
        uuid7(),
        runner.id,
        executor.id,
        max(certification(desk, executor), 0),
        record["header"]["id"],
        record["header"]["owner"],
        signature,
        signature,
        desk.hub.clock(),
        record["header"]["kind"],
        None if legacy else crypto.renewal_generation(record),
        None if legacy else signature,
    )


def stored_by_the_former_code(
    desk: Desk, runner: Actor, executor: Actor, record: Json, *, legacy: bool = False
) -> list[str]:
    rows = desk.world.rows(FORMER_INSERT, *former_copy(desk, runner, executor, record, legacy=legacy))
    return [str(row[0]) for row in rows]


def another_executor(desk: Desk) -> Actor:
    """An executor that joins now and does not compare."""
    device, _ = desk.fleet.platform_device()
    join(desk, device)
    name(desk, device)
    return device


def opened_again(
    desk: Desk, pair: tuple[Actor, Actor], owner: psycopg.Connection[Any], kind: str, *, edited: int = 1
) -> tuple[Json, str]:
    """A renewal that was opened again now and waits, and its copy; the owner wrote its record up to `edited` since."""
    name(desk, pair[1])
    without_the_proof(owner)
    record, _, copy = two_logins(desk, pair, kind, "gone")
    for version in range(2, edited + 1):
        by_the_owner(desk, desk.scene.writer, record, version, primary=False)
    every_migration(owner)
    now = desk.hub.clock()
    desk.world.rows("UPDATE hub.renewal_handover SET reopened_at = %s WHERE reopened RETURNING id", now)
    return record, copy


@EVERY_KIND
@pytest.mark.parametrize("outcome", renewals.ENDS)
def test_a_renewal_opened_again_that_ended_gets_no_further_copy(
    desk: Desk, pair: tuple[Actor, Actor], owner: psycopg.Connection[Any], kind: str, outcome: str
) -> None:
    """The finding: the end took the mark from every copy, so an executor that joined since and does not compare got an
    unmarked one when the sender asked again, and could write the older access token over the newer one."""
    runner, executor = pair
    present, copy = opened_again(desk, pair, owner, kind)
    features(desk, executor, *COMPARES)
    confirmed_by(desk, executor, copy, outcome)
    second = another_executor(desk)
    before = stored(desk)
    ended = {"handed": True, "confirmed": True, "outcome": outcome}
    items = [sealed(desk, runner, device, present) for device in (executor, second)]
    assert hand(desk, runner, present, items).json() == ended
    assert stored_by_the_former_code(desk, runner, second, present) == []
    assert (stored(desk), rows_listed(desk, second)) == (before, [])
    marks = desk.world.rows("SELECT reopened, reopened_at IS NULL FROM hub.renewal_handover WHERE id = %s", copy)
    assert marks == [(False, False)]
    # the sender is told so as well while no executor measures its owner
    for device in (executor, second):
        features(desk, device)
    assert hand(desk, runner, present, items).json() == ended


@EVERY_KIND
@pytest.mark.parametrize("former", [False, True], ids=["this-code", "the-former-code"])
def test_a_refused_renewal_opened_again_still_goes_only_to_an_executor_that_compares(
    desk: Desk, pair: tuple[Actor, Actor], owner: psycopg.Connection[Any], kind: str, former: bool
) -> None:
    runner, executor = pair
    present, copy = opened_again(desk, pair, owner, kind)
    features(desk, executor, *COMPARES)
    confirmed_by(desk, executor, copy, "refused")
    second = another_executor(desk)
    items = [sealed(desk, runner, device, present) for device in (executor, second)]
    if former:
        assert len(stored_by_the_former_code(desk, runner, second, present)) == 1
    else:
        assert hand(desk, runner, present, items).json() == {"handed": True, "confirmed": True, "outcome": "refused"}
        assert len(desk.world.rows("SELECT id FROM hub.renewal_handover WHERE executor_id = %s", second.id)) == 0
        # nobody compares any more: it waits, and nothing is stored
        features(desk, executor, MEASUREMENT, PROGRAM_RENEWAL)
        assert hand(desk, runner, present, items).json() == WAITING
        features(desk, executor, *COMPARES)
    assert rows_listed(desk, second) == []
    assert desk.world.rows(FORMER_OPEN, second.id) == []
    features(desk, second, *COMPARES)
    assert hand(desk, runner, present, items).json() == WAITING
    [later] = rows_listed(desk, second)
    marks = desk.world.rows("SELECT DISTINCT reopened_at FROM hub.renewal_handover WHERE generation IS NOT NULL")
    assert len([row for row in marks if row[0] is not None]) == 1  # the origin of its sibling
    features(desk, second, MEASUREMENT, PROGRAM_RENEWAL)
    assert rows_listed(desk, second) == []
    features(desk, second, *COMPARES)
    confirmed_by(desk, second, later, "written")
    assert hand(desk, runner, present, items).json() == {"handed": True, "confirmed": True, "outcome": "written"}


@EVERY_KIND
@pytest.mark.parametrize("legacy", [False, True], ids=["generation", "no-generation"])
def test_no_renewal_that_ended_gets_a_further_copy(
    desk: Desk, pair: tuple[Actor, Actor], kind: str, legacy: bool
) -> None:
    runner, executor = pair
    record = further(desk, desk.scene.writer, kind)
    name(desk, executor)
    items = [sealed(desk, runner, executor, record, legacy=legacy)]
    assert hand(desk, runner, record, items).json() == WAITING
    confirmed_by(desk, executor, rows_listed(desk, executor)[0])
    second = another_executor(desk)
    items.append(sealed(desk, runner, second, record, legacy=legacy))
    assert hand(desk, runner, record, items).json() == {"handed": True, "confirmed": True, "outcome": "written"}
    assert (len(stored(desk)), rows_listed(desk, second)) == (1, [])
    # one that is only refused goes to the executor that joined since, as before
    other = further(desk, desk.scene.writer, kind)
    assert hand(desk, runner, other, [sealed(desk, runner, executor, other, legacy=legacy)]).json() == WAITING
    confirmed_by(desk, executor, rows_listed(desk, executor)[0], "refused")
    both = [sealed(desk, runner, device, other, legacy=legacy) for device in (executor, second)]
    assert hand(desk, runner, other, both).json() == WAITING
    assert len(rows_listed(desk, second)) == 1


@EVERY_KIND
def test_a_sender_that_does_not_compare_never_writes_a_renewal_opened_again_itself(
    desk: Desk, pair: tuple[Actor, Actor], owner: psycopg.Connection[Any], kind: str
) -> None:
    """Without an executor the answer `handed` false tells the sender to write it; one of an older release would do so
    without the comparison."""
    runner, executor = pair
    present, _copy = opened_again(desk, pair, owner, kind)
    items = [sealed(desk, runner, executor, present)]
    features(desk, executor)
    assert hand(desk, runner, present, items).json() == WAITING
    features(desk, runner, RENEWAL_FRESHNESS)
    assert hand(desk, runner, present, items).json() == NOT_HANDED


@EVERY_KIND
@pytest.mark.parametrize("outcome", ["superseded", "refused"])
def test_the_migration_settles_the_copies_stored_after_the_mark_was_gone(
    desk: Desk, pair: tuple[Actor, Actor], owner: psycopg.Connection[Any], kind: str, outcome: str
) -> None:
    """Rows of the hub code of pull request #4350: the marked copy ended or was refused, then an executor that does not
    compare got an open one. It gets the end of its sibling, or the mark; the origin is on every copy."""
    runner, executor = pair
    present, copy = opened_again(desk, pair, owner, kind)
    features(desk, executor, *COMPARES)
    desk.hub.clock.advance(1)
    confirmed_by(desk, executor, copy, outcome)
    second = another_executor(desk)
    normal = newly_handed(desk, runner, executor, further(desk, desk.scene.writer, kind))
    with owner.transaction():
        owner.execute("ALTER TABLE hub.renewal_handover DROP COLUMN reopened_at")
        owner.execute("ALTER TABLE hub.renewal_handover DISABLE TRIGGER renewal_handover_reopened")
    [late] = stored_by_the_former_code(desk, runner, second, present)
    assert [row[0] for row in desk.world.rows(FORMER_OPEN, second.id)] == [late]
    before = confirmations(desk)
    with owner.transaction():
        owner.execute("ALTER TABLE hub.renewal_handover ENABLE TRIGGER renewal_handover_reopened")
        owner.execute(REOPENED_AT)
    after = confirmations(desk)
    assert after == {**before, late: before[copy]}
    assert after[late][2] == outcome
    rows = desk.world.rows("SELECT id::text, reopened, reopened_at IS NOT NULL FROM hub.renewal_handover")
    marks = {row[0]: tuple(row[1:]) for row in rows}
    assert (marks[copy], marks[late], marks[normal]) == ((False, True), (outcome == "refused", True), (False, False))
    assert rows_listed(desk, second) == []
    features(desk, second, *COMPARES)
    assert rows_listed(desk, second) == ([late] if outcome == "refused" else [])
    kept = desk.world.rows(
        "SELECT old_values FROM hub.row_history WHERE table_name = 'renewal_handover' AND row_key ->> 'id' = %s", late
    )
    opened = dict.fromkeys(("confirmed_at", "confirmed_by", "outcome", "confirmed_generation"))
    assert kept == [({**opened, **({"reopened": False} if outcome == "refused" else {})},)]


CONFIRM_4350 = (
    "WITH own AS (SELECT id FROM hub.renewal_handover WHERE device_id = %s AND subscription_id = %s"
    " AND base_version = %s AND generation IS NOT DISTINCT FROM %s AND (confirmed_at IS NULL OR reopened)"
    " ORDER BY id FOR UPDATE) UPDATE hub.renewal_handover h SET confirmed_at = %s, confirmed_by = %s, outcome = %s,"
    " confirmed_generation = %s, reopened = false FROM own WHERE h.id = own.id"
)
"""The confirmation of the hub code of pull request #4350, word for word: one statement."""
WRITTEN = {"handed": True, "confirmed": True, "outcome": "written"}
LEGACY = pytest.mark.parametrize("legacy", [False, True], ids=["generation", "no-generation"])
WHICH_CODE = pytest.mark.parametrize("former", [False, True], ids=["this-code", "the-former-code"])


def ended_on(connection: psycopg.Connection[Any], desk: Desk, executor: Actor, handover: str, *, former: bool) -> None:
    """The confirmation `written` of a copy inside the transaction of `connection`."""
    now = desk.hub.clock()
    if not former:
        renewals.confirm(
            connection,
            executor=UUID(executor.id),
            root_key=root_public(),
            handover=UUID(handover),
            outcome="written",
            now=now,
        )
        return
    found = "SELECT device_id, subscription_id, base_version, generation FROM hub.renewal_handover WHERE id = %s"
    row = connection.execute(found, (handover,)).fetchone()
    assert row is not None
    assert connection.execute(CONFIRM_4350, (*row, now, executor.id, "written", row[3])).rowcount >= 1


def beside(desk: Desk, first: Callable[[psycopg.Connection[Any]], object], then: Callable[[], object]) -> None:
    """`first` in a transaction on a connection of its own, and `then` on another one while that is open: it waits for
    the first one, or is through before that commits."""
    with ThreadPoolExecutor(1) as threads:
        with desk.hub.pool.connection() as connection, connection.transaction():
            first(connection)
            running = threads.submit(then)
            deadline = time.monotonic() + 10
            while not running.done() and waiting(desk.hub.pool) == 0:
                assert time.monotonic() < deadline, "the other transaction neither ended nor waited"
                time.sleep(0.002)
        running.result(timeout=30)


@EVERY_KIND
@LEGACY
@WHICH_CODE
@pytest.mark.parametrize("confirmed_first", [False, True], ids=["copy-first", "confirmation-first"])
def test_a_copy_stored_beside_a_confirmation_ends_with_it(  # noqa: PLR0917 - the cases
    desk: Desk, pair: tuple[Actor, Actor], kind: str, legacy: bool, former: bool, confirmed_first: bool
) -> None:
    """A new copy and the confirmation of its renewal at the same time, on two connections: the confirmation ends the
    copy, or it is not stored after it. The former code confirms with one statement, whose snapshot is older than the
    copy it waited for; a copy without a generation was not compared with the end at all."""
    runner, executor = pair
    record = further(desk, desk.scene.writer, kind)
    name(desk, executor)
    second = another_executor(desk)
    first = newly_handed(desk, runner, executor, record, legacy=legacy)
    items = [sealed(desk, runner, second, record, legacy=legacy)]

    def confirms() -> None:
        with desk.hub.pool.connection() as connection, connection.transaction():
            ended_on(connection, desk, executor, first, former=former)

    def stores() -> None:
        if former:
            stored_by_the_former_code(desk, runner, second, record, legacy=legacy)
        else:
            assert hand(desk, runner, record, items).json() == WRITTEN

    if confirmed_first:
        beside(desk, lambda connection: ended_on(connection, desk, executor, first, former=former), stores)
    else:
        copy = former_copy(desk, runner, second, record, legacy=legacy)
        beside(desk, lambda connection: connection.execute(FORMER_INSERT, copy), confirms)
    assert rows_listed(desk, second) == []
    ends = [("written", executor.id)] * (1 if confirmed_first else 2)
    assert [(row[4], row[3]) for row in stored(desk)] == ends
    unnamed = "SELECT id FROM hub.renewal_handover WHERE confirmed_generation IS DISTINCT FROM generation"
    assert desk.world.rows(unnamed) == []
    assert hand(desk, runner, record, items).json() == WRITTEN


@EVERY_KIND
@LEGACY
@WHICH_CODE
@pytest.mark.parametrize("turned", [False, True], ids=["first-ends", "second-ends"])
def test_the_first_copies_of_a_renewal_at_the_same_time_end_together(  # noqa: PLR0917 - the cases
    desk: Desk, pair: tuple[Actor, Actor], kind: str, legacy: bool, former: bool, turned: bool
) -> None:
    """Two hand-overs for different executors, neither of which finds a copy: one of them is confirmed before the other
    one commits."""
    runner, executor = pair
    record = further(desk, desk.scene.writer, kind)
    name(desk, executor)
    late, ending = (executor, another_executor(desk))[:: -1 if turned else 1]
    ends = [sealed(desk, runner, ending, record, legacy=legacy)]

    def handed_and_ended() -> None:
        assert hand(desk, runner, record, ends).json() == WAITING
        [copy] = rows_listed(desk, ending)
        with desk.hub.pool.connection() as connection, connection.transaction():
            ended_on(connection, desk, ending, copy, former=former)

    copy = former_copy(desk, runner, late, record, legacy=legacy)
    beside(desk, lambda connection: connection.execute(FORMER_INSERT, copy), handed_and_ended)
    assert rows_listed(desk, late) == []
    assert [(row[4], row[3]) for row in stored(desk)] == [("written", ending.id)] * 2
    assert hand(desk, runner, record, ends).json() == WRITTEN


@EVERY_KIND
@pytest.mark.parametrize("confirmed_first", [False, True], ids=["copy-first", "confirmation-first"])
def test_a_copy_without_a_generation_stays_open_once_its_id_was_removed(
    desk: Desk, pair: tuple[Actor, Actor], kind: str, confirmed_first: bool
) -> None:
    """Nobody can tell which login of the ID it means, so the end of another copy is not its end, also beside it."""
    runner, executor = pair
    writer = desk.scene.writer
    former = further(desk, writer, kind)
    name(desk, executor)
    second = another_executor(desk)
    first = newly_handed(desk, runner, executor, former, legacy=True)
    removed(desk, writer, former)
    present = further(desk, writer, kind, former["header"]["id"])
    items = [sealed(desk, runner, second, present, legacy=True)]

    def confirms() -> None:
        confirmed_by(desk, executor, first)

    if confirmed_first:
        confirms()
        assert hand(desk, runner, present, items).json() == WAITING
    else:
        copy = former_copy(desk, runner, second, present, legacy=True)
        beside(desk, lambda connection: connection.execute(FORMER_INSERT, copy), confirms)
    assert len(rows_listed(desk, second)) == 1
    assert sorted(row[4] for row in stored(desk)) == ["", "written"]


@EVERY_KIND
@pytest.mark.parametrize("former_first", [True, False], ids=["former-first", "present-first"])
def test_a_confirmation_without_a_generation_ends_only_its_own_copy_once_the_id_was_removed(
    desk: Desk, pair: tuple[Actor, Actor], kind: str, former_first: bool
) -> None:
    """Both copies are stored before either ends: the one that waits may be the only copy of the other login."""
    runner, executor = pair
    writer = desk.scene.writer
    former = further(desk, writer, kind)
    name(desk, executor)
    second = another_executor(desk)
    old = (executor, newly_handed(desk, runner, executor, former, legacy=True), "superseded")
    removed(desk, writer, former)
    present = further(desk, writer, kind, former["header"]["id"])
    new = (second, newly_handed(desk, runner, second, present, legacy=True), "written")
    first, last = (old, new) if former_first else (new, old)
    confirmed_by(desk, *first)
    assert rows_listed(desk, first[0]) == []
    assert rows_listed(desk, last[0]) == [last[1]]
    assert sorted(row[4] for row in stored(desk)) == ["", first[2]]
    confirmed_by(desk, *last)
    assert sorted(row[4] for row in stored(desk)) == ["superseded", "written"]


@EVERY_KIND
@LEGACY
def test_two_confirmations_beside_a_new_copy_never_wait_in_a_circle(
    desk: Desk, pair: tuple[Actor, Actor], monkeypatch: pytest.MonkeyPatch, kind: str, legacy: bool
) -> None:
    """The first confirmation does not see a copy with a lower ID and ends it after its own rows; the executor of that
    copy confirms at the same time and would lock the lower one first."""
    runner, executor = pair
    pool = desk.hub.pool
    record = further(desk, desk.scene.writer, kind)
    name(desk, executor)
    second = another_executor(desk)
    lower, higher = sorted((uuid7(), uuid7()), key=str)
    with monkeypatch.context() as patch:
        patch.setattr(renewals, "uuid7", lambda: higher)
        assert hand(desk, runner, record, [sealed(desk, runner, executor, record, legacy=legacy)]).json() == WAITING
    copy = (str(lower), *former_copy(desk, runner, second, record, legacy=legacy)[1:])

    def confirms(who: Actor, row: str) -> int:
        body = {"handover_id": row, "outcome": "written"}
        return int(desk.client(who).post(f"{HANDOVERS}/confirm", json=body).status_code)

    with ThreadPoolExecutor(2) as threads:
        with pool.connection() as connection, connection.transaction():
            connection.execute(FORMER_INSERT, copy)
            one = threads.submit(confirms, executor, str(higher))
            until_waiting(pool, what="the first confirmation")
        other = threads.submit(confirms, second, str(lower))
        assert (one.result(timeout=30), other.result(timeout=30)) == (200, 200)
    assert [row[4] for row in stored(desk)] == ["written", "written"]


@EVERY_KIND
@LEGACY
def test_the_migration_ends_the_open_copies_of_a_renewal_that_ended(
    desk: Desk, pair: tuple[Actor, Actor], owner: psycopg.Connection[Any], kind: str, legacy: bool
) -> None:
    """Copies the gaps left: each gets the end of its sibling, and what it held is kept. One without a generation whose
    ID was removed since stays, and so does one whose sibling is only refused."""
    runner, executor = pair
    writer = desk.scene.writer
    name(desk, executor)
    second = another_executor(desk)
    left, reused, refused = (further(desk, writer, kind) for _ in range(3))
    for record, outcome in ((left, "superseded"), (reused, "gone"), (refused, "refused")):
        confirmed_by(desk, executor, newly_handed(desk, runner, executor, record, legacy=legacy), outcome)
    removed(desk, writer, reused)
    with owner.transaction():
        without_the_settlement(owner)
        owner.execute("ALTER TABLE hub.renewal_handover DISABLE TRIGGER renewal_handover_reopened")
    late, doubtful, waits = (
        stored_by_the_former_code(desk, runner, second, record, legacy=legacy)[0] for record in (left, reused, refused)
    )
    with owner.transaction():
        owner.execute("ALTER TABLE hub.renewal_handover ENABLE TRIGGER renewal_handover_reopened")
        owner.execute(SETTLED)
    after = confirmations(desk)
    assert (after[late][1:], after[waits]) == ((executor.id, "superseded"), (None, None, None))
    assert after[doubtful][2] == (None if legacy else "gone")
    kept = desk.world.rows(
        "SELECT row_key ->> 'id', old_values FROM hub.row_history WHERE table_name = 'renewal_handover'"
    )
    held = {**dict.fromkeys(("confirmed_at", "confirmed_by", "outcome", "confirmed_generation")), "reopened": False}
    assert dict(kept) == dict.fromkeys((late,) if legacy else (late, doubtful), held)


@EVERY_KIND
@LEGACY
def test_a_restore_writes_every_copy_of_a_renewal_that_ended(
    desk: Desk, pair: tuple[Actor, Actor], owner: psycopg.Connection[Any], kind: str, legacy: bool
) -> None:
    """The rows of a backup are stored with their triggers on: an open copy beside the end of its renewal, as an older
    backup may hold one, is stored as exported and not left out."""
    runner, executor = pair
    record = further(desk, desk.scene.writer, kind)
    name(desk, executor)
    second = another_executor(desk)
    confirmed_by(desk, executor, newly_handed(desk, runner, executor, record, legacy=legacy))
    with owner.transaction():
        owner.execute("ALTER TABLE hub.renewal_handover DISABLE TRIGGER renewal_handover_reopened")
    assert len(stored_by_the_former_code(desk, runner, second, record, legacy=legacy)) == 1
    with owner.transaction():
        owner.execute("ALTER TABLE hub.renewal_handover ENABLE TRIGGER renewal_handover_reopened")
    exported = "SELECT * FROM hub.renewal_handover ORDER BY id"
    before = desk.world.rows(exported)
    assert len(before) == 2
    with owner.transaction():
        owner.execute("SELECT pg_catalog.set_config('agent_hub.restoring', 'on', true)")
        owner.execute("CREATE TEMP TABLE exported ON COMMIT DROP AS SELECT * FROM hub.renewal_handover")
        owner.execute("DELETE FROM hub.renewal_handover")
        owner.execute("INSERT INTO hub.renewal_handover SELECT * FROM exported ORDER BY id")
    assert desk.world.rows(exported) == before


# -- who asks, who may get it, and what is gone (Review 2 of pull request #4350) ---------------------------------------


@EVERY_KIND
@pytest.mark.parametrize("asks", [{}, {RENEWAL_HEADER: ""}], ids=["no-header", "no-ability"])
def test_a_runner_set_back_is_listed_nothing_by_the_word_of_the_one_before(
    desk: Desk, pair: tuple[Actor, Actor], owner: psycopg.Connection[Any], kind: str, asks: dict[str, str]
) -> None:
    """The finding: the capable runner disconnects, an older one with the same certificate reads the state before its
    channel announces what it takes, and got the renewals only the one before could write."""
    runner, executor = pair
    _present, copy = opened_again(desk, pair, owner, kind)
    normal = newly_handed(desk, runner, executor, further(desk, desk.scene.writer, kind))
    features(desk, executor, *COMPARES)
    assert rows_listed(desk, executor) == [copy, normal]
    assert rows_listed(desk, executor, asks) == ([normal] if kind == KIND else [])
    # the request names what its runner has, whatever was announced last
    features(desk, executor, MEASUREMENT)
    every = {RENEWAL_HEADER: ",".join(sorted(RENEWAL_ABILITIES))}
    assert rows_listed(desk, executor, every) == [copy, normal]
    # a runner of a release that announces the second kind and names nothing yet takes it as before
    features(desk, executor, MEASUREMENT, PROGRAM_RENEWAL)
    assert rows_listed(desk, executor, {}) == [normal]


@EVERY_KIND
def test_a_sender_set_back_never_writes_a_renewal_opened_again_itself(
    desk: Desk, pair: tuple[Actor, Actor], owner: psycopg.Connection[Any], kind: str
) -> None:
    runner, executor = pair
    present, _copy = opened_again(desk, pair, owner, kind)
    items = [sealed(desk, runner, executor, present)]
    features(desk, executor)
    features(desk, runner, *COMPARES)
    assert hand(desk, runner, present, items).json() == NOT_HANDED
    assert hand(desk, runner, present, items, headers={}).json() == WAITING


@EVERY_KIND
def test_a_renewal_opened_again_waits_while_its_executors_take_neither_ability(
    desk: Desk, pair: tuple[Actor, Actor], owner: psycopg.Connection[Any], kind: str
) -> None:
    """The finding: without `central.program_renewal` no executor was left for the second kind, which was taken for an
    owner nobody measures, so the sender was told to write the renewal itself. Both kinds wait."""
    runner, executor = pair
    present, _copy = opened_again(desk, pair, owner, kind)
    features(desk, runner, *COMPARES)
    items = [sealed(desk, runner, executor, present)]
    before = stored(desk)
    for announced in ((MEASUREMENT,), (MEASUREMENT, RENEWAL_FRESHNESS)):
        features(desk, executor, *announced)
        taken = kind == KIND and len(announced) == 2
        assert hand(desk, runner, present, items).json() == WAITING
        assert (stored(desk) == before, rows_listed(desk, executor) == []) == (True, not taken)
    features(desk, executor)  # nobody measures the owner any more
    assert hand(desk, runner, present, items).json() == NOT_HANDED


@EVERY_KIND
@pytest.mark.parametrize("legacy", [False, True], ids=["generation", "no-generation"])
def test_a_renewal_is_not_refused_while_an_executor_that_may_open_it_has_no_copy(
    desk: Desk, pair: tuple[Actor, Actor], kind: str, legacy: bool
) -> None:
    """A request names a part of the executors: the sender keeps its row until every one of them had its turn."""
    runner, executor = pair
    record = further(desk, desk.scene.writer, kind)
    name(desk, executor)
    second = another_executor(desk)
    items = [sealed(desk, runner, device, record, legacy=legacy) for device in (executor, second)]
    assert hand(desk, runner, record, items[:1]).json() == WAITING
    confirmed_by(desk, executor, rows_listed(desk, executor)[0], "refused")
    assert hand(desk, runner, record, items[:1]).json() == WAITING
    assert hand(desk, runner, record, items[1:]).json() == WAITING
    confirmed_by(desk, second, rows_listed(desk, second)[0], "refused")
    refused = {"handed": True, "confirmed": True, "outcome": "refused"}
    assert [hand(desk, runner, record, [item]).json() for item in items] == [refused, refused]


@EVERY_KIND
@pytest.mark.parametrize("reused", [False, True], ids=["gone", "another-login"])
@pytest.mark.parametrize("refused", [False, True], ids=["as-marked", "after-a-refusal"])
def test_the_migration_ends_a_marked_copy_whose_record_was_removed_since(
    desk: Desk, pair: tuple[Actor, Actor], owner: psycopg.Connection[Any], kind: str, *, reused: bool, refused: bool
) -> None:
    """The finding: `20261229123000_renewal_reopened` marked a row that was still open without asking whether its record
    is there and its ID was not removed since. The row ends with what it held, and holds no claim back."""
    runner, executor = pair
    writer = desk.scene.writer
    name(desk, executor)
    without_the_proof(owner)
    present, _, stale = two_logins(desk, pair, kind, "superseded")
    lasting, _, waits = two_logins(desk, pair, kind, "superseded")
    with owner.transaction():
        without_the_mark(owner)
        for migration in (PROOF, REOPENED_ENDED):
            owner.execute(migration)
    assert confirmations(desk)[stale][0] is None
    removed(desk, writer, present)
    if reused:
        further(desk, writer, kind, present["header"]["id"])
    with owner.transaction():
        owner.execute(REOPENED)
    rows = desk.world.rows("SELECT id::text FROM hub.renewal_handover WHERE reopened ORDER BY created_at, id")
    assert rows == [(stale,), (waits,)]
    if refused:  # its marked copy took the refusal of a sibling
        desk.world.rows("UPDATE hub.renewal_handover SET outcome = 'refused' WHERE id = %s RETURNING id", stale)
    before = confirmations(desk)
    with owner.transaction():
        owner.execute(REOPENED_AT)
    after = confirmations(desk)
    assert after == {**before, stale: (*before[stale][:2], "gone" if refused else "superseded")}
    marks = desk.world.rows("SELECT id::text, reopened FROM hub.renewal_handover WHERE reopened_at IS NOT NULL")
    assert dict(marks) == {stale: False, waits: True}
    kept = desk.world.rows(
        "SELECT old_values FROM hub.row_history WHERE table_name = 'renewal_handover' AND row_key ->> 'id' = %s"
        " AND old_values -> 'reopened' = 'true'::jsonb",
        stale,
    )
    assert kept == [({"reopened": True, "outcome": before[stale][2]},)]
    features(desk, executor, *COMPARES)
    assert rows_listed(desk, executor) == [waits]
    assert stored_by_the_former_code(desk, runner, another_executor(desk), present) == []
    assert lasting["header"]["id"] != present["header"]["id"]


# -- a claim while a renewal opened again waits ------------------------------------------------------------------------


@EVERY_KIND
@pytest.mark.parametrize("edited", [1, 2, 3])
def test_nobody_claims_a_record_while_a_renewal_of_it_that_was_opened_again_waits(
    desk: Desk, pair: tuple[Actor, Actor], owner: psycopg.Connection[Any], kind: str, edited: int
) -> None:
    """The finding: after an owner's edit an executor that does not compare claimed the record, was refused with the
    replaced refresh token and marked it, and the waiting renewal ended as superseded with the only new one. The
    executor that carries the renewal out needs no claim, and its confirmation ends the wait."""
    runner, executor = pair
    writer = desk.scene.writer
    present, copy = opened_again(desk, pair, owner, kind, edited=edited)
    other = further(desk, writer, kind)
    passed(desk, UNANSWERED.total_seconds() + 1, executor)
    assert polls(desk, executor) == [writer.id]
    assert not claim(desk, executor, writer, present, version=edited)
    # a renewal nobody opened again holds no claim back, on its own record as before
    assert hand(desk, runner, other, [sealed(desk, runner, executor, other)]).json() == WAITING
    assert claim(desk, executor, writer, other)

    features(desk, executor, *COMPARES)
    assert copy in rows_listed(desk, executor)
    answer = renewed(desk, executor, writer, present, edited + 1, primary=False, renewed=True)
    assert answer.json() == {"version": edited + 1}, answer.text
    confirmed_by(desk, executor, copy)
    assert claim(desk, executor, writer, present, version=edited + 1)


@EVERY_KIND
def test_a_renewal_opened_again_holds_the_claims_back_for_a_limited_time(
    desk: Desk, pair: tuple[Actor, Actor], owner: psycopg.Connection[Any], kind: str
) -> None:
    _runner, executor = pair
    writer = desk.scene.writer
    present, copy = opened_again(desk, pair, owner, kind, edited=2)
    passed(desk, FINISH.total_seconds() - 1, executor)
    assert not claim(desk, executor, writer, present, version=2)
    passed(desk, 1, executor)
    assert claim(desk, executor, writer, present, version=2)
    features(desk, executor, *COMPARES)
    assert rows_listed(desk, executor) == [copy]  # it still waits for its executor


@EVERY_KIND
def test_a_record_that_proves_its_login_is_claimed_while_a_renewal_opened_again_waits(
    desk: Desk, pair: tuple[Actor, Actor], owner: psycopg.Connection[Any], kind: str
) -> None:
    """The refresh token of the record is valid and must not wait: a device renewed the login since the waiting renewal,
    or a claim on the stored version was given since. An edit of the owner takes that proof away, a login a device made
    gives it back, and a login stored again under the ID is none the waiting renewal is of."""
    _runner, executor = pair
    writer = desk.scene.writer
    name(desk, executor)
    without_the_proof(owner)
    present, _, copy = two_logins(desk, pair, kind, "gone")
    online(desk, executor)
    assert claim(desk, executor, writer, present)
    assert renewed(desk, executor, writer, present, 2, primary=False, renewed=True).json() == {"version": 2}
    every_migration(owner)
    now = desk.hub.clock()
    desk.world.rows("UPDATE hub.renewal_handover SET reopened_at = %s WHERE reopened RETURNING id", now)
    the_rule_began(desk, owner)
    passed(desk, 1, executor)
    # its next request fails and gives the claim back, which takes nothing from the proof
    for _attempt in range(2):
        first = granted(desk, executor, writer, present, 2)
        assert not claim(desk, executor, writer, present, version=2, returned=True, claim_id=first)
    assert claim(desk, executor, writer, present, version=2)
    by_the_owner(desk, writer, present, 3, primary=False)
    assert not claim(desk, executor, writer, present, version=3)
    # a login the device made itself: the word of the device that it is one is the proof
    address = {"epoch": 1, "sealed": "A" * 496}
    assert renewed(desk, executor, writer, present, 4, primary=False, address=address).json() == {"version": 4}
    assert claim(desk, executor, writer, present, version=4)
    removed(desk, writer, present)
    again = further(desk, writer, kind, present["header"]["id"])
    assert desk.world.rows("SELECT id::text FROM hub.renewal_handover WHERE reopened") == [(copy,)]
    assert claim(desk, executor, writer, again)


def the_rule_began(desk: Desk, owner: psycopg.Connection[Any], *, seconds: float = 0) -> None:
    """The hub code that holds the claims back runs since `seconds` from now."""
    at = desk.hub.clock() + timedelta(seconds=seconds)
    assert owner.execute("UPDATE hub.schema_version SET applied_at = %s WHERE version = %s", (at, RULE)).rowcount == 1


def certified_again(desk: Desk, executor: Actor) -> None:
    """The executor loses its certification and gets a new one with a new central certificate: it opens nothing that was
    sealed before."""
    before = certification(desk, executor)
    desk.fleet.platform.post({"type": "device_decertify", "device": executor.id})
    desk.fleet.certify(executor, desk.fleet.platform_invite())
    assert certification(desk, executor) > before
    name(desk, executor)
    features(desk, executor, *COMPARES)


@EVERY_KIND
def test_a_copy_nobody_can_open_any_more_holds_the_claims_only_until_its_sender_had_time_for_another(
    desk: Desk, pair: tuple[Actor, Actor], owner: psycopg.Connection[Any], kind: str
) -> None:
    """The finding: a copy sealed to an older certification blocked the renewal of a valid login for seven days, also
    when its sender had deleted its own row and no other copy could come."""
    _runner, executor = pair
    writer = desk.scene.writer
    present, copy = opened_again(desk, pair, owner, kind, edited=2)
    features(desk, executor, *COMPARES)
    passed(desk, 2 * UNANSWERED.total_seconds(), executor)
    assert rows_listed(desk, executor) == [copy]
    assert not claim(desk, executor, writer, present, version=2)
    certified_again(desk, executor)
    assert rows_listed(desk, executor) == []
    assert not claim(desk, executor, writer, present, version=2)  # the sender may hand it over again any moment
    passed(desk, UNANSWERED.total_seconds() - 1, executor)
    assert not claim(desk, executor, writer, present, version=2)
    passed(desk, 1, executor)
    assert claim(desk, executor, writer, present, version=2)


@EVERY_KIND
def test_a_sender_that_kept_its_renewal_holds_the_claims_back_as_before(
    desk: Desk, pair: tuple[Actor, Actor], owner: psycopg.Connection[Any], kind: str
) -> None:
    """The only new refresh token stays protected: a copy for the new certification holds as every one that can be
    opened, and once it cannot be opened either, it still shows that its sender has the renewal."""
    runner, executor = pair
    writer = desk.scene.writer
    present, copy = opened_again(desk, pair, owner, kind, edited=2)
    certified_again(desk, executor)
    passed(desk, 1, executor)
    assert hand(desk, runner, present, [sealed(desk, runner, executor, present)]).json() == WAITING
    [later] = rows_listed(desk, executor)
    assert later != copy
    passed(desk, 2 * UNANSWERED.total_seconds(), executor)
    assert not claim(desk, executor, writer, present, version=2)
    certified_again(desk, executor)
    passed(desk, 2 * UNANSWERED.total_seconds(), executor)
    assert rows_listed(desk, executor) == []
    assert not claim(desk, executor, writer, present, version=2)
    passed(desk, FINISH.total_seconds() - 4 * UNANSWERED.total_seconds(), executor)
    assert claim(desk, executor, writer, present, version=2)


@EVERY_KIND
def test_a_copy_nobody_can_open_holds_no_claim_once_its_sender_may_hand_nothing_over(
    desk: Desk, pair: tuple[Actor, Actor], owner: psycopg.Connection[Any], kind: str
) -> None:
    runner, executor = pair
    writer = desk.scene.writer
    present, copy = opened_again(desk, pair, owner, kind, edited=2)
    features(desk, executor, *COMPARES)
    desk.fleet.platform.post({"type": "device_decertify", "device": runner.id})
    assert rows_listed(desk, executor) == [copy]
    assert not claim(desk, executor, writer, present, version=2)  # its executor can still open it
    certified_again(desk, executor)
    assert claim(desk, executor, writer, present, version=2)


@EVERY_KIND
def test_only_a_claim_given_under_the_rule_proves_a_later_login(
    desk: Desk, pair: tuple[Actor, Actor], owner: psycopg.Connection[Any], kind: str
) -> None:
    """The hub of before gave a claim whatever waited, so a claim of then, also one that was given back, tells nothing
    of the refresh token its device sent. Neither does one given before the waiting copy was stored."""
    runner, executor = pair
    writer = desk.scene.writer
    present, _copy = opened_again(desk, pair, owner, kind, edited=2)
    passed(desk, 10, executor)
    with desk.hub.pool.connection() as connection, connection.transaction():
        record = UUID(present["header"]["id"])
        claims.logged_in(connection, record, UUID(executor.id), version=2, now=desk.hub.clock())
    the_rule_began(desk, owner, seconds=5)
    passed(desk, 10, executor)
    assert not claim(desk, executor, writer, present, version=2)
    the_rule_began(desk, owner, seconds=-15)
    assert claim(desk, executor, writer, present, version=2)
    passed(desk, 1, executor)
    certified_again(desk, executor)
    assert claim(desk, executor, writer, present, version=2)
    passed(desk, 1, executor)
    assert hand(desk, runner, present, [sealed(desk, runner, executor, present)]).json() == WAITING
    assert not claim(desk, executor, writer, present, version=2)


@EVERY_KIND
@pytest.mark.parametrize("legacy", [False, True], ids=["generation", "no-generation"])
def test_a_renewal_is_not_refused_while_an_executor_certified_again_has_no_new_copy(
    desk: Desk, pair: tuple[Actor, Actor], kind: str, legacy: bool
) -> None:
    """The finding: the refusal of the copy sealed to the former certification counted for the new one, so a sender that
    did not know the new one yet deleted its row, although the executor could open another copy."""
    runner, executor = pair
    record = further(desk, desk.scene.writer, kind)
    name(desk, executor)
    second = another_executor(desk)
    items = [sealed(desk, runner, device, record, legacy=legacy) for device in (executor, second)]
    assert hand(desk, runner, record, items).json() == WAITING
    for device in (executor, second):
        confirmed_by(desk, device, rows_listed(desk, device)[0], "refused")
    refused = {"handed": True, "confirmed": True, "outcome": "refused"}
    assert hand(desk, runner, record, items).json() == refused
    certified_again(desk, second)
    assert hand(desk, runner, record, items).json() == WAITING  # the item of `second` is passed over
    items[1] = sealed(desk, runner, second, record, legacy=legacy)
    assert hand(desk, runner, record, items).json() == WAITING
    confirmed_by(desk, second, rows_listed(desk, second)[0], "refused")
    assert hand(desk, runner, record, items).json() == refused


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


def claim(desk: Desk, device: Actor, owner: Actor, record: Json, version: int = 1, **said: object) -> bool:
    body = {"owner_id": owner.id, "subscription_id": record["header"]["id"], "version": version, **said}
    response = desk.client(device).post(CLAIMS, json=body)
    assert response.status_code == 200, response.text
    return bool(response.json()["claimed"])


def renewed(
    desk: Desk, device: Actor, owner: Actor, record: Json, version: int, *, primary: bool, **said: object
) -> Any:
    """The device writes its renewal of `record` as `version`."""
    header = record["header"]
    new = desk.record(owner, header["kind"], record_id=header["id"], version=version, author=device, body=PROGRAM_LOGIN)
    if not primary:
        body = {"owner_id": owner.id, "record": new, "expected_version": version - 1, **said}
        return desk.client(device).put(f"/v1/device/subscriptions/{header['id']}", json=body)
    body = {"record": new, "expected_version": version - 1, "renewal": True, **said}
    return desk.client(device).put(f"/v1/device/credentials/{owner.id}/{header['kind']}", json=body)


def by_the_owner(desk: Desk, owner: Actor, record: Json, version: int, *, primary: bool, **said: object) -> None:
    """The owner writes the record as `version`: a login, a logout or an edit, which the hub cannot open."""
    header = record["header"]
    new = desk.record(owner, header["kind"], record_id=header["id"], version=version, body=PROGRAM_LOGIN)
    path = f"/v1/me/credentials/{header['kind']}" if primary else f"/v1/subscriptions/{header['id']}"
    answer = owner.browser.put(path, json={"record": new, "expected_version": version - 1, **said})
    assert answer.json() == {"version": version}, answer.text


def claimed(desk: Desk) -> list[tuple[Any, ...]]:
    return list(desk.world.rows("SELECT device_id::text, version FROM hub.renewal_claim ORDER BY device_id"))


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
    """The first device may hold the new login and has not written it: the refresh token is not sent a second time while
    it may still come back. A device that stays away leaves the login to the elected one after `UNANSWERED`."""
    lower, higher = pair
    writer = desk.scene.writer
    record = store(desk, writer)
    assert claim(desk, lower, writer, record)
    online(desk, lower, ago=WINDOW)
    passed(desk, CLAIM_S - 1, higher)
    assert not claim(desk, higher, writer, record)
    passed(desk, 1, higher)
    assert not claim(desk, higher, writer, record)
    passed(desk, UNANSWERED.total_seconds() - CLAIM_S - 1, higher)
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


@EVERY_LOGIN
def test_a_claim_ends_with_another_login_of_a_person(
    desk: Desk, pair: tuple[Actor, Actor], store: Store, primary: bool
) -> None:
    """The owner logs in again, or out, under the same record ID while the claiming device is away: what that device
    renewed belongs to the login before, and its claim allows no write over the new one."""
    lower, higher = pair
    writer = desk.scene.writer
    record = store(desk, writer)
    assert claim(desk, lower, writer, record)
    online(desk, lower, ago=WINDOW)
    assert polls(desk, higher) == [writer.id]
    by_the_owner(desk, writer, record, 2, primary=primary)
    answer = renewed(desk, lower, writer, record, 3, primary=primary)
    assert (answer.status_code, answer.json()) == (403, {"error": "forbidden"})
    # the new login is nobody's claim: the elected device renews it as soon as no request can be under way
    passed(desk, CLAIM_S, higher)
    assert claim(desk, higher, writer, record, version=2)
    assert renewed(desk, higher, writer, record, 3, primary=primary).json() == {"version": 3}


@EVERY_LOGIN
def test_a_claim_ends_with_the_first_write_of_its_device(
    desk: Desk, pair: tuple[Actor, Actor], store: Store, primary: bool
) -> None:
    lower, higher = pair
    writer = desk.scene.writer
    record = store(desk, writer)
    assert claim(desk, lower, writer, record)
    online(desk, lower, ago=WINDOW)
    assert renewed(desk, lower, writer, record, 2, primary=primary).json() == {"version": 2}
    passed(desk, CLAIM_S, higher)
    assert claim(desk, higher, writer, record, version=2)
    assert renewed(desk, higher, writer, record, 3, primary=primary).json() == {"version": 3}
    answer = renewed(desk, lower, writer, record, 4, primary=primary)
    assert (answer.status_code, answer.json()) == (403, {"error": "forbidden"})


@EVERY_LOGIN
def test_a_claim_goes_along_with_a_write_of_another_device(
    desk: Desk, pair: tuple[Actor, Actor], store: Store, primary: bool
) -> None:
    """The device that took over was refused with the replaced refresh token and marked the record: the login is still
    the one the first device renewed, and it may write that renewal over the mark, once."""
    lower, higher = pair
    writer = desk.scene.writer
    record = store(desk, writer)
    assert claim(desk, lower, writer, record)
    online(desk, lower, ago=WINDOW)
    passed(desk, UNANSWERED.total_seconds(), higher)
    assert claim(desk, higher, writer, record)
    assert renewed(desk, higher, writer, record, 2, primary=primary).json() == {"version": 2}
    assert claimed(desk) == [(lower.id, 2), (higher.id, 1)]
    assert renewed(desk, lower, writer, record, 3, primary=primary).json() == {"version": 3}
    assert claimed(desk) == [(lower.id, 2), (higher.id, 1)]


@EVERY_LOGIN
def test_a_claim_goes_along_with_a_rotation_of_the_owners_key(
    desk: Desk, pair: tuple[Actor, Actor], store: Store, primary: bool
) -> None:
    """The rotation seals the same login under a new key, so the refresh token is still the one being replaced."""
    lower, higher = pair
    writer = desk.scene.writer
    record = store(desk, writer)
    assert claim(desk, lower, writer, record)
    header, key = record["header"], desk.key_only(writer, 2)
    rotated = desk.record(
        writer, header["kind"], record_id=header["id"], version=2, epoch=2, key=key, body=PROGRAM_LOGIN
    )
    body = {"epoch": 2, "wraps": [desk.wrap(writer, writer, 2, writer)], "records": [rotated]}
    answer = writer.browser.post("/v1/me/credentials/rotate", json=body)
    assert answer.status_code == 200, answer.text
    assert claimed(desk) == [(lower.id, 2)]
    online(desk, lower, ago=WINDOW)
    passed(desk, CLAIM_S, higher)
    assert not claim(desk, higher, writer, record, version=2)


@EVERY_LOGIN
def test_a_claim_goes_along_with_an_edit_whose_client_says_that_the_login_stayed(
    desk: Desk, pair: tuple[Actor, Actor], store: Store, primary: bool
) -> None:
    """`same_login`: a new name or note is no login, so the device writes its renewal over it; an edit without the word
    may be a login."""
    lower, _higher = pair
    writer = desk.scene.writer
    record = store(desk, writer)
    assert claim(desk, lower, writer, record)
    by_the_owner(desk, writer, record, 2, primary=primary, same_login=True)
    assert claimed(desk) == [(lower.id, 2)]
    by_the_owner(desk, writer, record, 3, primary=primary)
    assert claimed(desk) == [(lower.id, 2)]


@EVERY_LOGIN
def test_a_claim_ends_with_a_login_the_platform_made_itself(
    desk: Desk, pair: tuple[Actor, Actor], store: Store, primary: bool
) -> None:
    """The elected device logs the account in again without a person (`login.unattended`): the write has no request but
    names the account's address, so what the first device renewed belongs to the login before."""
    lower, higher = pair
    writer = desk.scene.writer
    record = store(desk, writer)
    assert claim(desk, lower, writer, record)
    online(desk, lower, ago=WINDOW)
    passed(desk, UNANSWERED.total_seconds(), higher)
    address = {"epoch": 1, "sealed": "A" * 496}
    assert renewed(desk, higher, writer, record, 2, primary=primary, address=address).json() == {"version": 2}
    # the row of the new login of a further record says that it is one, and holds nobody back
    assert claimed(desk) == [(lower.id, 1), *([] if primary else [(higher.id, 2)])]
    answer = renewed(desk, lower, writer, record, 3, primary=primary)
    assert (answer.status_code, answer.json()) == (403, {"error": "forbidden"})


@EVERY_LOGIN
def test_a_claim_that_was_given_back_holds_nobody_and_allows_no_write(
    desk: Desk, pair: tuple[Actor, Actor], store: Store, primary: bool
) -> None:
    """The provider gave no new login: the next elected device need not wait for one that cannot arrive."""
    lower, higher = pair
    writer = desk.scene.writer
    record = store(desk, writer)
    assert claim(desk, lower, writer, record)
    assert not claim(desk, higher, writer, record, returned=True)  # it holds none, so nothing changes
    online(desk, lower, ago=WINDOW)
    assert not claim(desk, higher, writer, record)
    assert not claim(desk, lower, writer, record, returned=True)
    answer = renewed(desk, lower, writer, record, 2, primary=primary)
    assert (answer.status_code, answer.json()) == (403, {"error": "forbidden"})
    assert claim(desk, higher, writer, record)
    assert renewed(desk, higher, writer, record, 2, primary=primary).json() == {"version": 2}


def granted(desk: Desk, device: Actor, owner: Actor, record: Json, version: int = 1) -> str:
    """The identifier of the claim the device gets."""
    body = {"owner_id": owner.id, "subscription_id": record["header"]["id"], "version": version}
    answer = desk.client(device).post(CLAIMS, json=body).json()
    assert set(answer) == {"claimed", "claim_id"}
    assert answer["claimed"] is True
    return str(answer["claim_id"])


@EVERY_LOGIN
@pytest.mark.parametrize("moved", [False, True], ids=["same-version", "carried"])
def test_a_late_return_ends_no_newer_claim_of_the_same_device(
    desk: Desk, pair: tuple[Actor, Actor], store: Store, primary: bool, moved: bool
) -> None:
    """The return of the first claim arrives after the device claimed again and asks the provider: the other device
    waits on, also once an edit moved the claim to the next version. The return of the newer claim ends it."""
    lower, higher = pair
    writer = desk.scene.writer
    record = store(desk, writer)
    first, second = granted(desk, lower, writer, record), granted(desk, lower, writer, record)
    assert first != second
    version = 1
    if moved:
        version = 2
        by_the_owner(desk, writer, record, version, primary=primary, same_login=True)
    assert not claim(desk, lower, writer, record, returned=True, claim_id=first)
    assert not claim(desk, lower, desk.scene.reader, record, returned=True, claim_id=second)  # not that owner's record
    online(desk, lower, ago=WINDOW)
    passed(desk, CLAIM_S, higher)
    assert not claim(desk, higher, writer, record, version=version)
    assert not claim(desk, lower, writer, record, version=version, returned=True, claim_id=second)
    assert claim(desk, higher, writer, record, version=version)


@EVERY_LOGIN
def test_a_claim_an_older_hub_granted_again_does_not_end_with_the_former_identifier(
    desk: Desk, pair: tuple[Actor, Actor], store: Store, primary: bool
) -> None:
    """A hub set back to a release from before the identifiers grants the device its next claim and leaves the former
    identifier in the row. A late return that names it ends nothing: the other device waits for the request under way.
    A return without an identifier, as that hub asks for, ends the claim the device holds."""
    lower, higher = pair
    writer = desk.scene.writer
    record = store(desk, writer)
    former = granted(desk, lower, writer, record)
    passed(desk, 1, lower, higher)
    rows = desk.world.rows(
        "INSERT INTO hub.renewal_claim (credential_id, device_id, version, claimed_at) VALUES (%s, %s, 1, %s)"
        " ON CONFLICT (credential_id, device_id) DO UPDATE SET version = EXCLUDED.version,"
        " claimed_at = EXCLUDED.claimed_at RETURNING claim_id::text",
        record["header"]["id"],
        lower.id,
        desk.hub.clock(),
    )
    assert rows == [(former,)]
    assert not claim(desk, lower, writer, record, returned=True, claim_id=former)
    online(desk, lower, ago=WINDOW)
    passed(desk, CLAIM_S, higher)
    assert not claim(desk, higher, writer, record)
    assert not claim(desk, lower, writer, record, returned=True)
    assert claim(desk, higher, writer, record)


def released(desk: Desk, owner: Actor, record: Json, version: int) -> Any:
    """The owner chooses the use of the record, which takes the mark of a primary one."""
    header = record["header"]
    new = desk.record(owner, header["kind"], record_id=header["id"], version=version, body=PROGRAM_LOGIN)
    body = {"record": new, "expected_version": version - 1, "use": {"pool": False, "orgs": []}}
    return owner.browser.put(f"/v1/subscriptions/{header['id']}", json=body)


@pytest.mark.parametrize("kind", [KIND, PROGRAM_KIND], ids=["first", "second"])
@pytest.mark.parametrize("state", ["under-way", "unwritten", "returned", "replaced"])
def test_the_use_of_a_primary_record_waits_for_no_claim(
    desk: Desk, pair: tuple[Actor, Actor], kind: str, state: str
) -> None:
    """ADR-1882, amendment of 2026-12-28, with ADR-092 section 2: a claim holds back devices, never a person. The
    renewal of the claiming device finds no primary record any more and is stored by the ID of the record alone."""
    lower, higher = pair
    writer = desk.scene.writer
    record = _primary(kind)(desk, writer)
    assert claim(desk, lower, writer, record)
    version = 1
    if state == "unwritten":
        passed(desk, CLAIM_S + 1, lower, higher)
    if state == "returned":
        assert not claim(desk, lower, writer, record, returned=True)
    if state == "replaced":
        version = 2
        by_the_owner(desk, writer, record, version, primary=True)
    answer = released(desk, writer, record, version + 1)
    assert (answer.status_code, answer.json()) == (200, {"version": version + 1})
    marked = desk.world.rows("SELECT is_primary FROM hub.credential WHERE id = %s", record["header"]["id"])
    assert marked == [(False,)]
    late = renewed(desk, lower, writer, record, version + 2, primary=True)
    assert (late.status_code, late.json()) == (404, {"error": "not_found"})
    # made of the version before: the device reads what stands there now and decides (`agent_runner.quota.renewal`)
    stale = renewed(desk, lower, writer, record, version + 1, primary=False)
    assert (stale.status_code, stale.json()["error"]) == (409, "version_conflict")
    assert renewed(desk, lower, writer, record, version + 2, primary=False).json() == {"version": version + 2}


@pytest.mark.parametrize("kind", [KIND, PROGRAM_KIND], ids=["first", "second"])
def test_another_device_waits_for_a_request_under_way_also_after_the_use_was_chosen(
    desk: Desk, pair: tuple[Actor, Actor], kind: str
) -> None:
    lower, higher = pair
    writer = desk.scene.writer
    record = _primary(kind)(desk, writer)
    assert claim(desk, lower, writer, record)
    assert released(desk, writer, record, 2).json() == {"version": 2}
    online(desk, lower, ago=WINDOW)
    assert polls(desk, higher) == [writer.id]
    assert not claim(desk, higher, writer, record, version=2)
    passed(desk, CLAIM_S, higher)
    assert claim(desk, higher, writer, record, version=2)
