"""U-HUB-model-credentials (ADR-1027; ADR-538 sections 1 to 4, rule E-62, owner decision 1 of 2026-12-12): the
model-access records of the family `google` are sealed only to the central executors' device keys, stored, replaced
and hidden through the API, read only by a central executor, never by a runner device, never noticed to one, and their
check and subscription login go to a central executor only.

The family `openai` left this store with the owner decision of 2026-12-14 (the second agent program's credentials are
handled exactly like the first program's: records under the owner's `CK`): a new write of its kinds is `404
not_found`, a row written before is kept, listed and removable and counts for no access
(`test_the_second_program_kinds_are_no_longer_written_here`)."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import httpx
import pytest

from agent_hub.central import store as central_store
from agent_hub.crypto import central_credential as sealed
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.model_credentials import store
from agent_hub.models import listnames
from agent_hub.requests import purposes
from tests.platform.hub.central.test_central import certificate, features, join, post, root_public
from tests.platform.hub.credentials.support import CANARY, Desk
from tests.platform.hub.orgs.support import Actor

Json = dict[str, Any]
KIND = sealed.GOOGLE_API_KEY
BODY = {"key": f"{CANARY}-model-key"}


def executor(desk: Desk, *, joined: bool = True) -> Actor:
    """A platform device named in a valid central certificate that takes device requests."""
    device, _ = desk.fleet.platform_device()
    if joined:
        join(desk, device)
    post(desk, certificate(desk, device))
    features(desk, device, "central.requests")
    return device


def runner(desk: Desk) -> Actor:
    """A certified platform device that is no central executor (a runner device), assigned to the scene's workgroup."""
    device, _ = desk.fleet.platform_device()
    join(desk, device)
    return device


def record(
    desk: Desk,
    owner: Actor,
    recipients: list[Actor],
    *,
    kind: str = KIND,
    version: int = 1,
    record_id: str | None = None,
    author: Actor | None = None,
    body: Json | None = None,
    signer: Actor | None = None,
) -> Json:
    writer = author or owner
    return sealed.seal(
        id=record_id or uuid7(),
        owner=owner.id,
        kind=kind,
        version=version,
        author=writer.id,
        ts=format_time(desk.hub.clock()),
        recipients={device.id: device.identity.kem_public() for device in recipients},
        body=json.dumps(body or BODY).encode(),
        signer=(signer or writer).identity.sig,
    )


def put(owner: Actor, body: Json, expected: int, kind: str = KIND) -> httpx.Response:
    return owner.browser.put(f"/v1/me/model-credentials/{kind}", json={"record": body, "expected_version": expected})


def listing(owner: Actor) -> Json:
    response = owner.browser.get("/v1/me/model-credentials")
    assert response.status_code == 200, response.text
    return dict(response.json())


def rows(desk: Desk, owner: Actor) -> list[tuple[Any, ...]]:
    return desk.world.rows(
        "SELECT id, kind, version, removed_at FROM hub.central_credential WHERE owner_id = %s ORDER BY created_at, id",
        owner.id,
    )


def usable(desk: Desk, owner: Actor, kind: str = KIND) -> bool:
    with desk.hub.pool.connection() as connection:
        return store.has_usable(connection, UUID(owner.id), kind, root_public())


def error(response: httpx.Response) -> tuple[int, str, Any]:
    body = response.json()
    return response.status_code, body["error"], body.get("detail")


# -- storage ---------------------------------------------------------------------------------------------------------


def test_without_a_central_executor_nothing_is_stored(desk: Desk) -> None:
    """No key path a runner could open: without a valid central executor the write is refused and nothing stored."""
    owner, device = desk.scene.writer, runner(desk)
    assert listing(owner) == {"credentials": [], "executors": []}
    assert error(put(owner, record(desk, owner, [device]), 0)) == (409, "conflict", {"reason": "central_unavailable"})
    assert rows(desk, owner) == []
    assert not usable(desk, owner)


def test_a_record_is_sealed_to_exactly_the_central_executors(desk: Desk) -> None:
    owner, central, device = desk.scene.writer, executor(desk), runner(desk)
    executors = listing(owner)["executors"]
    assert [(item["device"], item["certificate"]["cert"]["device"]) for item in executors] == [(central.id, central.id)]
    # sealed to a runner device, or to the executor and a runner device: refused, nothing stored
    listnames.ASKED.take()
    for recipients in ([device], [central, device]):
        answer = put(owner, record(desk, owner, recipients), 0)
        assert error(answer) == (409, "conflict", {"reason": "recipients_stale"})
    assert rows(desk, owner) == []
    sealed_record = record(desk, owner, [central])
    assert listnames.ASKED.take().users == set()  # a refused write names no stored model list
    assert put(owner, sealed_record, 0).json() == {"version": 1}
    assert listnames.ASKED.take().users == {UUID(owner.id)}  # the owner's lists are computed again (ADR-5092)
    # only the executor's device key opens what the hub stored; the hub holds ciphertext only
    stored = central_read(desk, central, owner)
    assert stored == sealed_record
    plain = sealed.open_(
        stored, owner.identity.sig.public_key().public_bytes_raw(), device=central.id, device_kem=central.identity.kem
    )
    assert json.loads(plain) == BODY
    assert all(CANARY not in text for text in dump_central(desk))
    meta = listing(owner)["credentials"]
    assert [(item["id"], item["kind"], item["version"], item["recipients"], item["usable"]) for item in meta] == [
        (sealed_record["header"]["id"], KIND, 1, [central.id], True)
    ]
    assert usable(desk, owner)
    assert [row[5] for row in desk.audit("central_credential.put")] == [{"kind": KIND, "version": 1}]


def test_replace_repeat_and_conflicts(desk: Desk) -> None:
    owner, central = desk.scene.writer, executor(desk)
    first = record(desk, owner, [central])
    assert put(owner, first, 0).json() == {"version": 1}
    assert put(owner, first, 0).json() == {"version": 1}  # the same bytes again: a repeat
    record_id = first["header"]["id"]
    second = record(desk, owner, [central], version=2, record_id=record_id)
    assert error(put(owner, second, 0))[1] == "request_invalid"  # version must be expected + 1
    stale = record(desk, owner, [central], version=1, record_id=record_id)
    assert error(put(owner, stale, 0)) == (409, "version_conflict", {"expected": 1})
    for expected in (0, 1):  # another record is refused at its ID whatever version it expects
        another = record(desk, owner, [central], version=expected + 1)
        assert error(put(owner, another, expected)) == (400, "request_invalid", {"pointers": ["/record/header/id"]})
    assert put(owner, second, 1).json() == {"version": 2}
    assert [(row[1], row[2]) for row in rows(desk, owner)] == [(KIND, 2)]
    # the replaced version stays in the row history, without its ciphertext (E-66)
    kept = desk.world.rows("SELECT old_values FROM hub.row_history WHERE table_name = 'central_credential' ORDER BY id")
    assert kept
    assert all("ct" not in item[0] for item in kept)
    assert kept[-1][0]["version"] == 1


def test_a_write_out_of_form_is_refused(desk: Desk) -> None:
    owner, other, central = desk.scene.writer, desk.scene.reader, executor(desk)
    # another owner, another kind, another author, a foreign signature, an unknown kind, a used ID
    assert error(put(owner, record(desk, other, [central], author=owner), 0))[1] == "header_invalid"
    assert error(put(owner, record(desk, owner, [central], kind=sealed.GOOGLE_SUBSCRIPTION), 0))[1] == "header_invalid"
    assert error(put(owner, record(desk, owner, [central], author=other), 0))[1] == "signature_invalid"
    # signed by the caller but naming another author
    assert error(put(owner, record(desk, owner, [central], author=other, signer=owner), 0))[1] == "header_invalid"
    broken = record(desk, owner, [central])
    broken["sig"] = record(desk, owner, [central])["sig"]
    assert error(put(owner, broken, 0))[1] == "signature_invalid"
    assert put(owner, record(desk, owner, [central]), 0, kind="anthropic_api_key").status_code == 404
    taken = record(desk, other, [central])
    assert put(other, taken, 0).json() == {"version": 1}
    reused = record(desk, owner, [central], record_id=taken["header"]["id"])
    assert error(put(owner, reused, 0))[:2] == (409, "id_conflict")
    assert [row[2] for row in rows(desk, owner)] == []


def test_removal_hides_and_never_deletes(desk: Desk, published: Any) -> None:
    owner, central = desk.scene.writer, executor(desk)
    first = record(desk, owner, [central])
    assert put(owner, first, 0).json() == {"version": 1}
    listnames.ASKED.take()
    assert owner.browser.delete(f"/v1/me/model-credentials/{KIND}").json() == {}
    assert listnames.ASKED.take().users == {UUID(owner.id)}  # the owner's stored model lists follow the removal
    assert error(owner.browser.delete(f"/v1/me/model-credentials/{KIND}"))[:2] == (404, "not_found")
    assert listnames.ASKED.take().users == set()
    assert owner.browser.delete("/v1/me/model-credentials/github").status_code == 404
    assert listing(owner)["credentials"] == []
    assert not usable(desk, owner)
    assert error(desk.client(central).get(f"/v1/device/model-credentials/{owner.id}/{KIND}"))[:2] == (404, "not_found")
    # a new record of the kind starts again at version 1 under a new ID; the hidden row stays
    assert put(owner, record(desk, owner, [central]), 0).json() == {"version": 1}
    found = rows(desk, owner)
    assert [(row[2], row[3] is not None) for row in found] == [(1, True), (1, False)]
    assert found[0][0] != found[1][0]
    assert [row[5] for row in desk.audit("central_credential.remove")] == [{"kind": KIND, "version": 1}]


# -- readers ---------------------------------------------------------------------------------------------------------


def central_read(desk: Desk, device: Actor, owner: Actor, kind: str = KIND) -> Json:
    response = desk.client(device).get(f"/v1/device/model-credentials/{owner.id}/{kind}")
    assert response.status_code == 200, response.text
    return dict(response.json()["record"])


def dump_central(desk: Desk) -> list[str]:
    return [str(text) for (text,) in desk.world.rows("SELECT t::text FROM hub.central_credential t")]


def test_a_runner_device_never_reads_and_is_never_noticed(desk: Desk, published: Any) -> None:
    owner, central, device = desk.scene.writer, executor(desk), runner(desk)
    assert put(owner, record(desk, owner, [central]), 0).json() == {"version": 1}
    for reader in (device, desk.scene.device):
        answer = desk.client(reader).get(f"/v1/device/model-credentials/{owner.id}/{KIND}")
        assert error(answer)[:2] == (403, "forbidden")
    # no change notice, no `credentials` hint: a runner device never learns of these records
    assert desk.world.rows("SELECT kind FROM hub.credential_notice WHERE owner_id = %s", owner.id) == []
    assert [item for item in published.items() if item.frame == "credentials"] == []
    # the executor reads only kinds and owners it holds; a malformed owner is not found
    assert error(desk.client(central).get(f"/v1/device/model-credentials/{owner.id}/github"))[:2] == (404, "not_found")
    assert error(desk.client(central).get(f"/v1/device/model-credentials/not-a-uuid/{KIND}"))[:2] == (
        404,
        "not_found",
    )
    other = desk.scene.reader
    assert error(desk.client(central).get(f"/v1/device/model-credentials/{other.id}/{KIND}"))[:2] == (404, "not_found")


def test_a_record_not_sealed_to_the_reading_executor(desk: Desk) -> None:
    owner, first = desk.scene.writer, executor(desk)
    assert put(owner, record(desk, owner, [first]), 0).json() == {"version": 1}
    second = executor(desk)
    # a second executor came later: the record is not sealed to it, it reads nothing; the record stays usable
    assert error(desk.client(second).get(f"/v1/device/model-credentials/{owner.id}/{KIND}"))[:2] == (404, "not_found")
    assert usable(desk, owner)
    assert listing(owner)["credentials"][0]["usable"] is True
    # a new write must name both
    assert error(put(owner, record(desk, owner, [first], version=2), 1))[1] == "conflict"


def test_usable_needs_a_valid_recipient(desk: Desk) -> None:
    owner, central = desk.scene.writer, executor(desk)
    assert put(owner, record(desk, owner, [central]), 0).json() == {"version": 1}
    assert usable(desk, owner)
    assert not usable(desk, owner, sealed.GOOGLE_SUBSCRIPTION)
    assert not usable(desk, owner, "github")
    desk.fleet.platform.post({"type": "device_decertify", "device": central.id})
    assert not usable(desk, owner)
    assert listing(owner)["credentials"][0]["usable"] is False
    assert listing(owner)["executors"] == []
    # a device that is no valid central executor reads nothing (the decertified one cannot even sign in any more)
    with desk.hub.pool.connection() as connection, pytest.raises(HubError) as caught:
        store.for_executor(connection, UUID(central.id), UUID(owner.id), KIND, root_public())
    assert caught.value.code == "forbidden"


def test_store_functions_refuse_unknown_kinds(desk: Desk) -> None:
    owner = desk.scene.writer
    with desk.hub.pool.connection() as connection:
        with pytest.raises(HubError) as caught:
            store.put(
                connection,
                owner=UUID(owner.id),
                kind="github",
                record={},
                expected_version=0,
                author=None,  # type: ignore[arg-type]
                now=desk.hub.clock(),
                root_key=root_public(),
            )
        assert caught.value.code == "not_found"
        with pytest.raises(HubError) as removed:
            store.remove(connection, owner=None, kind="github", now=desk.hub.clock())  # type: ignore[arg-type]
        assert removed.value.code == "not_found"


# -- device requests: check and subscription login ---------------------------------------------------------------------


def send(desk: Desk, user: Actor, device: Actor, kind: str, body: Json) -> httpx.Response:
    return desk.send(user, desk.request(user, device, kind, body=body))


def test_the_check_goes_to_a_central_executor_only(desk: Desk, monkeypatch: Any) -> None:
    user, device, kind = desk.scene.writer, runner(desk), "model.check"
    body = {"kind": KIND}
    # no central executor at all: the clear refusal
    assert error(send(desk, user, device, kind, body)) == (409, "conflict", {"reason": "central_unavailable"})
    central = executor(desk)
    # a runner device, a device of an organization: never
    for other in (device, desk.scene.device):
        assert error(send(desk, user, other, kind, body))[:2] == (403, "device_not_assigned")
    answer = send(desk, user, central, kind, body)
    assert answer.status_code == 200, answer.text
    request_id = answer.json()["request_id"]
    fetched = desk.client(central).get(f"/v1/device/requests/{request_id}")
    assert fetched.status_code == 200, fetched.text
    # once the device is no valid central executor any more the request is neither served to it nor answered by it
    reply = desk.response(central, user, request_id, kind, final=True, body={"step": "done", "valid": True})
    with monkeypatch.context() as patched:
        patched.setattr(central_store, "is_executor", lambda *_args: False)
        assert error(desk.client(central).get(f"/v1/device/requests/{request_id}"))[:2] == (404, "not_found")
        refused = desk.client(central).post(f"/v1/device/requests/{request_id}/responses", json={"envelope": reply})
        assert error(refused)[:2] == (404, "not_found")
    # the executor answers: the chain is answered
    posted = desk.client(central).post(f"/v1/device/requests/{request_id}/responses", json={"envelope": reply})
    assert posted.status_code == 200, posted.text
    assert desk.state(request_id) == "answered"


OWNER_DECISION_OPEN = (409, "combination_unavailable", {"reason": "owner_decision_open"})


@pytest.mark.parametrize("kind", [sealed.OPENAI_SUBSCRIPTION, sealed.GOOGLE_SUBSCRIPTION])
def test_no_model_login_is_taken_until_the_owner_decides(desk: Desk, kind: str) -> None:
    """ADR-1027 section 12 b and c: a `model.login` is the login of the held family (the second program's login is
    the request kind `program.login` since the owner decision of 2026-12-14) and is `409 combination_unavailable`
    with the reason `owner_decision_open` at its creation, to a central executor and to a runner device alike, whatever
    kind its sealed body names - the hub cannot see it, so it refuses the kind: nothing is stored, nothing is sent."""
    user, central, device = desk.scene.writer, executor(desk), runner(desk)
    for target in (central, device):
        assert error(send(desk, user, target, "model.login", {"kind": kind})) == OWNER_DECISION_OPEN
    assert desk.world.rows("SELECT count(*) FROM hub.device_request WHERE user_id = %s", user.id) == [(0,)]


@pytest.mark.parametrize("kind", [sealed.GOOGLE_SUBSCRIPTION])
def test_no_subscription_record_of_the_relayed_family_is_taken_until_the_owner_decides(desk: Desk, kind: str) -> None:
    """ADR-1027 section 12 b and c: a record of the subscription kind of the relayed family is `409
    combination_unavailable` with the reason `owner_decision_open`, and no login request can exist that would let a
    device write one (`test_no_model_login_is_taken_until_the_owner_decides`): nothing is stored."""
    user, central, device = desk.scene.writer, executor(desk), runner(desk)
    assert error(put(user, record(desk, user, [central], kind=kind), 0, kind)) == OWNER_DECISION_OPEN
    assert desk.world.rows("SELECT count(*) FROM hub.device_request WHERE user_id = %s", user.id) == [(0,)]
    check = send(desk, user, central, "model.check", {"kind": kind}).json()["request_id"]

    def write(writer: Actor, request_id: str, found_kind: str = kind) -> httpx.Response:
        body = record(desk, user, [central], kind=found_kind, author=writer)
        return desk.client(writer).put(
            f"/v1/device/model-credentials/{user.id}/{found_kind}",
            json={"record": body, "expected_version": 0, "request_id": request_id},
        )

    # no login request can exist, so no device writes one: a runner device, a check request, an unknown kind or owner
    assert error(write(device, check))[:2] == (403, "forbidden")
    assert error(write(central, check))[:2] == (403, "forbidden")
    body = {"record": record(desk, user, [central], kind=kind, author=central), "expected_version": 0}
    body["request_id"] = check
    assert desk.client(central).put(f"/v1/device/model-credentials/{user.id}/github", json=body).status_code == 403
    assert desk.client(central).put(f"/v1/device/model-credentials/nobody/{kind}", json=body).status_code == 403
    assert rows(desk, user) == []
    assert desk.client(device).get(f"/v1/device/model-credentials/{user.id}/{kind}").status_code == 403


def test_the_executor_that_answers_a_login_stores_its_record(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The write the hub refuses until the owner decides (ADR-1027 section 12): a stored request becomes a login and
    the hold is lifted, so the only successful answer of `PUT /v1/device/model-credentials/{owner}/{kind}` is here."""
    user, central, kind = desk.scene.writer, executor(desk), sealed.GOOGLE_SUBSCRIPTION
    request = send(desk, user, central, "model.check", {"kind": kind}).json()["request_id"]
    desk.world.rows("UPDATE hub.device_request SET kind = 'model.login' WHERE id = %s RETURNING id", request)
    monkeypatch.setattr(store, "OPEN_KINDS", frozenset())
    body = {"record": record(desk, user, [central], kind=kind, author=central), "expected_version": 0}
    answer = desk.client(central).put(
        f"/v1/device/model-credentials/{user.id}/{kind}", json={**body, "request_id": request}
    )
    assert (answer.status_code, answer.json()) == (200, {"version": 1})
    assert [row[1:3] for row in rows(desk, user)] == [(kind, 1)]


def test_the_model_access_purpose_names_central_executors_only() -> None:
    rows_in = [
        {"device_id": "a-runner", "online": True, "org_id": "o", "can": [], "wg_ids": [], "kind": "platform"},
        {"device_id": "c-offline", "online": False, "org_id": "o", "can": [], "wg_ids": [], "kind": "platform"},
        {"device_id": "b-online", "online": True, "org_id": "o", "can": [], "wg_ids": [], "kind": "platform"},
    ]
    takers = frozenset({"b-online", "c-offline"})
    ordered, preferred = purposes.choose(rows_in, purposes.MODEL_ACCESS, org=None, wg=None, first=None, central=takers)
    assert [item["device_id"] for item in ordered] == ["b-online", "c-offline"]
    assert preferred == "b-online"
    ordered, preferred = purposes.choose(
        rows_in, purposes.MODEL_ACCESS, org=None, wg=None, first=None, central=frozenset({"c-offline"})
    )
    assert [item["device_id"] for item in ordered] == ["c-offline"]
    assert preferred is None
    assert purposes.choose(rows_in, purposes.MODEL_ACCESS, org=None, wg=None, first=None) == ([], None)


def test_the_relay_serves_the_api_key_of_the_relayed_family_only() -> None:
    """A subscription login of the relayed family cannot pass the relay without its token entering the VM (an open
    owner point of ADR-1027): only its API key is a relay kind; the second program's kinds are no relay kinds."""
    assert [kind for kind in sorted(sealed.KINDS) if store.relay_serves(kind)] == [sealed.GOOGLE_API_KEY]
    assert not store.relay_serves("anthropic_api_key")
    assert {sealed.OPENAI_API_KEY, sealed.OPENAI_SUBSCRIPTION} == store.MOVED_KINDS
    assert {sealed.GOOGLE_API_KEY, sealed.GOOGLE_SUBSCRIPTION} == store.WRITE_KINDS
    assert {sealed.GOOGLE_SUBSCRIPTION} == store.OPEN_KINDS


def _legacy_row(desk: Desk, owner: Actor, central: Actor, kind: str) -> str:
    """A row of a second-program kind as the store kept it before the owner decision of 2026-12-14."""
    sealed_record = record(desk, owner, [central], kind=kind)
    header = sealed_record["header"]
    with desk.hub.pool.connection() as connection:
        connection.execute(
            "INSERT INTO hub.central_credential (id, owner_id, kind, version, header_text, ct, sig, recipients,"
            " created_at, updated_at) VALUES (%s, %s, %s, 1, %s, %s, %s, %s, now(), now())",
            (
                header["id"],
                owner.id,
                kind,
                json.dumps(header, separators=(",", ":"), sort_keys=True),
                b"ct",
                bytes(64),
                [central.id],
            ),
        )
    return str(header["id"])


@pytest.mark.parametrize("kind", [sealed.OPENAI_API_KEY, sealed.OPENAI_SUBSCRIPTION])
def test_the_second_program_kinds_are_no_longer_written_here(desk: Desk, kind: str) -> None:
    """The owner decision of 2026-12-14: the second agent program's records live under the owner's `CK`
    (`PUT /v1/me/credentials/{kind}`). Here a new write is `404 not_found` - with or without a central executor, never
    `owner_decision_open` -, and a row written before is kept (E-66): listed, removable, never usable for an access."""
    owner, central = desk.scene.writer, executor(desk)
    assert error(put(owner, record(desk, owner, [central], kind=kind), 0, kind))[:2] == (404, "not_found")
    assert rows(desk, owner) == []
    record_id = _legacy_row(desk, owner, central, kind)
    assert [(item["id"], item["kind"]) for item in listing(owner)["credentials"]] == [(record_id, kind)]
    assert not usable(desk, owner, kind)
    # a new version of the kept row is not taken either
    assert error(put(owner, record(desk, owner, [central], kind=kind, version=2, record_id=record_id), 1, kind))[
        :2
    ] == (404, "not_found")
    assert owner.browser.delete(f"/v1/me/model-credentials/{kind}").json() == {}
    assert [(row[1], row[3] is not None) for row in rows(desk, owner)] == [(kind, True)]
    assert listing(owner)["credentials"] == []
    with desk.hub.pool.connection() as connection, pytest.raises(HubError) as caught:
        store.put(
            connection,
            owner=UUID(owner.id),
            kind=kind,
            record={},
            expected_version=0,
            author=None,  # type: ignore[arg-type]
            now=desk.hub.clock(),
            root_key=root_public(),
        )
    assert caught.value.code == "not_found"
