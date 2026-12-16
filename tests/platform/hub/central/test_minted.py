"""U-HUB-central-revocation (rule E-62, ADR-538 section 6 and section 7 item 5, step P4): a runner device hands the
hashes of the GitHub tokens it minted sealed to the central executors that take the revocation, each executor confirms
its own copy, and the sender learns when one kept it. Without a central executor that takes the revocation nothing
changes, and nothing of a hand-over is ever changed or deleted (E-66)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_hub.central import minted, store
from agent_hub.crypto import central as crypto
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.platformjoin import store as join_store
from tests.platform.hub.central.test_central import central_state, certificate, features, join, post, root_public
from tests.platform.hub.conftest import contracts_registry
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.orgs.support import Actor

Json = dict[str, Any]
REVOCATION = "central.revocation"
HANDOVERS = "/v1/device/minted-handovers"
DIGEST = "ab" * 32
REF = crypto.minted_ref(DIGEST)
UNCHECKED = {"contract": False}
"""A request the test client does not hold against its contract: the hub refuses it."""
WAITING = {"handed": True, "confirmed": False, "outcome": None}
NOT_CENTRAL = {"handed": False, "confirmed": False, "outcome": None}


@pytest.fixture
def pair(desk: Desk) -> tuple[Actor, Actor]:
    """A runner device and a central executor; both serve the scene's workgroup and are online."""
    runner, _ = desk.fleet.platform_device()
    executor, _ = desk.fleet.platform_device()
    join(desk, runner)
    join(desk, executor)
    return runner, executor


def name(desk: Desk, executor: Actor, *announced: str) -> None:
    """The operator names the executor, and its runner announces the revocation (or `announced`)."""
    assert post(desk, certificate(desk, executor)).json() == {"stored": True}
    features(desk, executor, *(announced or (REVOCATION,)))


def certification(desk: Desk, device: Actor) -> int:
    row = desk.world.rows("SELECT coalesce(certified_seq, -1) FROM hub.device WHERE id = %s", device.id)
    return int(row[0][0])


def sealed(desk: Desk, sender: Actor, recipient: Actor, owner: Actor, **changes: Any) -> Json:
    """One item: the sender's minted token of `owner` for one executor, sealed to the keys of its current certification
    (or `seq`)."""
    fields = crypto.minted_fields(
        sender=sender.id, recipient=recipient.id, owner=changes.get("owner_id", owner.id), ref=changes.get("ref", REF)
    )
    signer = changes.get("signer", sender.identity.sig)
    digest = changes.get("digest", DIGEST)
    made = crypto.seal_minted(recipient.identity.kem_public(), signer, fields, token_sha256=digest)
    seq = changes.get("seq", certification(desk, recipient))
    return {"device": recipient.id, "seq": max(seq, 0), **made}


def hand(desk: Desk, sender: Actor, owner: Actor, items: list[Json], ref: str = REF) -> Any:
    return desk.client(sender).post(HANDOVERS, json={"owner_id": owner.id, "ref": ref, "items": items})


def confirm(desk: Desk, executor: Actor, handover: str, outcome: str) -> Any:
    return desk.client(executor).post(f"{HANDOVERS}/confirm", json={"handover_id": handover, "outcome": outcome})


def stored(desk: Desk) -> list[tuple[Any, ...]]:
    return list(
        desk.world.rows(
            "SELECT device_id::text, executor_id::text, owner_id::text, coalesce(confirmed_by::text, ''),"
            " coalesce(outcome, '') FROM hub.minted_handover ORDER BY created_at, id"
        )
    )


# -- the flag --------------------------------------------------------------------------------------------------------


def test_the_flag_names_the_revocation(desk: Desk, pair: tuple[Actor, Actor]) -> None:
    runner, executor = pair
    assert central_state(desk, runner)["functions"] == []
    assert central_state(desk, runner)["minted"] == []
    name(desk, executor)
    for device in (runner, executor):
        seen = central_state(desk, device)
        assert (seen["functions"], seen["minted"]) == (["revocation"], [])
    contracts_registry().validate(
        "api/device-state.response.json", desk.client(executor).get("/v1/device/state").json()
    )
    # a device of an organization is the recorded exception until D-538-1
    assert central_state(desk, desk.scene.device)["functions"] == []
    with desk.hub.pool.connection() as connection:
        assert store.serving(connection, root_public(), store.REVOCATION) == [UUID(executor.id)]
        assert store.FEATURES[store.REVOCATION] == REVOCATION


# -- the hand-over -----------------------------------------------------------------------------------------------------


def test_a_runner_device_hands_a_minted_token_to_the_central_executor(
    desk: Desk, pair: tuple[Actor, Actor], published: Any
) -> None:
    runner, executor = pair
    writer = desk.scene.writer
    item = sealed(desk, runner, executor, writer)
    # the revocation is not central yet: nothing is stored, the device keeps its row
    assert hand(desk, runner, writer, [item]).json() == NOT_CENTRAL
    # an executor named for another function only takes nothing either
    name(desk, executor, "central.measurement")
    assert hand(desk, runner, writer, [item]).json() == NOT_CENTRAL
    assert stored(desk) == []
    features(desk, executor, REVOCATION)
    published.clear()
    answer = hand(desk, runner, writer, [item])
    assert answer.json() == WAITING, answer.text
    contracts_registry().validate("api/device-minted-handovers-post.response.json", answer.json())
    assert stored(desk) == [(runner.id, executor.id, writer.id, "", "")]
    assert {str(found.audience.id) for found in published.items() if found.frame == "reconcile"} == {executor.id}
    assert [(str(row[1]), row[5]) for row in desk.audit("minted_handover.put")] == [
        (runner.id, {"owner": writer.id, "executors": 1})
    ]
    # the same again, also sealed anew, changes nothing
    assert hand(desk, runner, writer, [sealed(desk, runner, executor, writer)]).json() == WAITING
    assert len(stored(desk)) == 1
    assert len(desk.audit("minted_handover.put")) == 1
    # the executor reads it in its desired state and opens it with its device key
    [listed] = central_state(desk, executor)["minted"]
    assert (listed["device_id"], listed["owner_id"], listed["ref"]) == (runner.id, writer.id, REF)
    assert (listed["sealed"], listed["sig"]) == (item["sealed"], item["sig"])
    fields = crypto.minted_fields(sender=runner.id, recipient=executor.id, owner=writer.id, ref=REF)
    crypto.verify_minted(runner.identity.sig_public(), fields, sealed=listed["sealed"], sig=listed["sig"])
    assert crypto.open_minted(executor.identity.kem, fields, sealed=listed["sealed"]) == DIGEST
    assert central_state(desk, runner)["minted"] == []  # only the executor it is addressed to
    # the executor keeps it: the sender is told to reconcile and learns it with its next request
    published.clear()
    answer = confirm(desk, executor, listed["handover_id"], "kept")
    assert (answer.status_code, answer.json()) == (200, {}), answer.text
    assert {str(found.audience.id) for found in published.items() if found.frame == "reconcile"} == {runner.id}
    assert stored(desk) == [(runner.id, executor.id, writer.id, executor.id, "kept")]
    detail = {"owner": writer.id, "sender": runner.id, "outcome": "kept"}
    assert [(str(row[1]), row[5]) for row in desk.audit("minted_handover.confirm")] == [(executor.id, detail)]
    assert central_state(desk, executor)["minted"] == []
    published.clear()
    assert hand(desk, runner, writer, [item]).json() == {"handed": True, "confirmed": True, "outcome": "kept"}
    assert [found for found in published.items() if found.frame == "reconcile"] == []
    # a confirmation again changes nothing
    assert confirm(desk, executor, listed["handover_id"], "refused").status_code == 200
    assert stored(desk)[0][4] == "kept"
    assert len(desk.audit("minted_handover.confirm")) == 1


def test_every_executor_of_the_owner_keeps_its_own_copy(desk: Desk, pair: tuple[Actor, Actor], published: Any) -> None:
    """Each executor confirms only its own copy, so every executor the owner has keeps the hash; the sender's row
    goes with the first `kept`, and a refusal of one executor is no answer while another copy is open."""
    runner, executor = pair
    writer = desk.scene.writer
    second, _ = desk.fleet.platform_device()
    join(desk, second)
    outside, _ = desk.fleet.platform_device()  # an executor that has not joined the owner's organization
    for device in (executor, second, outside):
        name(desk, device)
    items = [sealed(desk, runner, device, writer) for device in (executor, second, outside)]
    assert hand(desk, runner, writer, items).json() == WAITING
    assert sorted(row[1] for row in stored(desk)) == sorted([executor.id, second.id])
    mine = central_state(desk, executor)["minted"][0]["handover_id"]
    theirs = central_state(desk, second)["minted"][0]["handover_id"]
    assert confirm(desk, executor, theirs, "kept").status_code == 404  # addressed to `second`
    assert confirm(desk, executor, mine, "refused").status_code == 200
    assert hand(desk, runner, writer, items).json() == WAITING  # the other copy is still open
    assert confirm(desk, second, theirs, "kept").status_code == 200
    assert hand(desk, runner, writer, items).json() == {"handed": True, "confirmed": True, "outcome": "kept"}
    assert sorted((row[1], row[4]) for row in stored(desk)) == sorted([(executor.id, "refused"), (second.id, "kept")])
    # every copy refused: the sender is told so
    ref = crypto.minted_ref("cd" * 32)
    items = [sealed(desk, runner, device, writer, ref=ref, digest="cd" * 32) for device in (executor, second)]
    assert hand(desk, runner, writer, items, ref).json() == WAITING
    for device in (executor, second):
        found = next(row for row in central_state(desk, device)["minted"] if row["ref"] == ref)["handover_id"]
        assert confirm(desk, device, found, "refused").status_code == 200
    # every copy refused: the sender is told so, but nothing is confirmed - it keeps its row and revokes itself
    published.clear()
    assert hand(desk, runner, writer, items, ref).json() == {"handed": True, "confirmed": False, "outcome": "refused"}
    assert [found for found in published.items() if found.frame == "reconcile"] == []  # nothing open to read


def test_an_executor_certified_again_gets_a_new_copy(
    desk: Desk, pair: tuple[Actor, Actor], monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, executor = pair
    writer = desk.scene.writer
    name(desk, executor)
    first = certification(desk, executor)
    assert hand(desk, runner, writer, [sealed(desk, runner, executor, writer)]).json() == WAITING
    [copy] = central_state(desk, executor)["minted"]
    later = first + 5

    def certified(connection: Any, device: UUID, root: bytes) -> int | None:
        return later if str(device) == executor.id else join_store.certified_seq(connection, device, root)

    monkeypatch.setattr(minted, "certified_seq", certified)
    assert central_state(desk, executor)["minted"] == []
    assert confirm(desk, executor, copy["handover_id"], "refused").status_code == 404
    answer = hand(desk, runner, writer, [sealed(desk, runner, executor, writer, seq=first)])
    assert (answer.status_code, answer.json()["error"]) == (400, "params_invalid")
    assert hand(desk, runner, writer, [sealed(desk, runner, executor, writer, seq=later)]).json() == WAITING
    rows = desk.world.rows("SELECT executor_seq FROM hub.minted_handover ORDER BY executor_seq")
    assert [int(row[0]) for row in rows] == [first, later]


def test_the_newest_copy_of_an_executor_decides_its_refusal(desk: Desk, pair: tuple[Actor, Actor]) -> None:
    runner, executor = pair
    owner = desk.scene.writer.id

    def row(seq: int, outcome: str | None) -> None:
        with desk.hub.pool.connection() as connection, connection.transaction():
            connection.execute(
                "INSERT INTO hub.minted_handover (id, device_id, executor_id, executor_seq, owner_id, ref, sealed, sig,"
                " created_at, confirmed_at, confirmed_by, outcome) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
                " %s)",
                (
                    uuid7(),
                    runner.id,
                    executor.id,
                    seq,
                    owner,
                    REF,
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
            return minted._settled(connection, UUID(runner.id), UUID(owner), REF)

    assert settled() == {"confirmed": False, "outcome": None}
    row(3, "refused")
    assert settled() == {"confirmed": False, "outcome": "refused"}
    row(7, None)
    assert settled() == {"confirmed": False, "outcome": None}
    row(9, "kept")
    assert settled() == {"confirmed": True, "outcome": "kept"}


def test_a_hand_over_is_refused(desk: Desk, pair: tuple[Actor, Actor]) -> None:
    runner, executor = pair
    writer = desk.scene.writer
    name(desk, executor)
    good = sealed(desk, runner, executor, writer)
    # a device of an organization hands nothing over, nor does a device that may not read the owner's records
    own = desk.scene.device
    assert hand(desk, own, writer, [sealed(desk, own, executor, writer)]).status_code == 403
    stranger, _ = desk.fleet.platform_device()
    assert hand(desk, stranger, writer, [sealed(desk, stranger, executor, writer)]).status_code == 403
    # no item for a central executor of the owner: the sender reads the certificates again
    other, _ = desk.fleet.platform_device()
    answer = hand(desk, runner, writer, [sealed(desk, runner, other, writer), sealed(desk, runner, runner, writer)])
    assert (answer.status_code, answer.json()["error"]) == (400, "params_invalid")
    # a signature of another key, and a signature over another reference
    forged = sealed(desk, runner, executor, writer, signer=Ed25519PrivateKey.generate())
    assert hand(desk, runner, writer, [forged]).json()["error"] == "signature_invalid"
    assert hand(desk, runner, writer, [good], crypto.minted_ref("cd" * 32)).json()["error"] == "signature_invalid"
    assert stored(desk) == []
    malformed: tuple[Json, ...] = (
        {"items": []},
        {"items": [{**good, "sealed": "short"}]},
        {"items": [{**good, "device": "no-device"}]},
        {"items": [good] * (minted.MAX_ITEMS + 1)},
        {"ref": "AB" * 32},
        {"extra": True},
    )
    for broken in malformed:
        body = {"owner_id": writer.id, "ref": REF, "items": [good]}
        answer = desk.client(runner).post(HANDOVERS, json={**body, **broken}, extensions=UNCHECKED)
        assert answer.status_code == 400, broken
    for broken_confirm in ({"handover_id": uuid7(), "outcome": "written"}, {"handover_id": uuid7()}):
        answer = desk.client(executor).post(f"{HANDOVERS}/confirm", json=broken_confirm, extensions=UNCHECKED)
        assert answer.status_code == 400, broken_confirm
    assert confirm(desk, executor, uuid7(), "kept").status_code == 404


def test_the_executor_reads_at_most_a_page_oldest_first(desk: Desk, pair: tuple[Actor, Actor]) -> None:
    runner, executor = pair
    writer = desk.scene.writer
    name(desk, executor)
    refs = []
    for number in range(minted.PAGE + 2):
        desk.hub.clock.advance(1)
        digest = f"{number:064x}"
        ref = crypto.minted_ref(digest)
        refs.append(ref)
        item = sealed(desk, runner, executor, writer, ref=ref, digest=digest)
        assert hand(desk, runner, writer, [item], ref).json() == WAITING
    assert [found["ref"] for found in central_state(desk, executor)["minted"]] == refs[: minted.PAGE]


def test_nothing_of_a_hand_over_is_changed_or_deleted(desk: Desk, pair: tuple[Actor, Actor]) -> None:
    """E-66: the writer cannot delete a hand-over, and a confirmation is complete or absent."""
    runner, executor = pair
    name(desk, executor)
    assert hand(desk, runner, desk.scene.writer, [sealed(desk, runner, executor, desk.scene.writer)]).json() == WAITING
    with desk.hub.pool.connection() as connection:
        with pytest.raises(psycopg.errors.InsufficientPrivilege), connection.transaction():
            connection.execute("DELETE FROM hub.minted_handover")
        with pytest.raises(psycopg.errors.CheckViolation), connection.transaction():
            connection.execute("UPDATE hub.minted_handover SET outcome = 'kept'")
        with connection.transaction(), pytest.raises(HubError, match="not_found"):
            minted.confirm(
                connection,
                executor=UUID(runner.id),
                root_key=root_public(),
                handover=UUID(uuid7()),
                outcome="kept",
                now=desk.hub.clock(),
            )
