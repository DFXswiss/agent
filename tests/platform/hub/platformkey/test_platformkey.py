"""U-HUB-platformkey (ADR-470, rule E-50): the platform key at the hub - certificates and root-signed wraps from the
operator, what a platform device reads and wraps, and the credential reads of a platform device for every user."""

from __future__ import annotations

import secrets
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_hub.credentials import eligibility
from agent_hub.crypto import platformkey as crypto
from agent_hub.crypto.encoding import b64u_decode
from agent_hub.crypto.keys import ed25519_seed
from agent_hub.platformkey import store
from tests.platform.hub.conftest import root_private_key
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.orgs.support import Actor

Json = dict[str, Any]


def secret(epoch: int) -> bytes:
    return crypto.derive_platform_key(ed25519_seed(root_private_key()), epoch)


def certificate(desk: Desk, epoch: int, *, seq: int | None = None, root: Ed25519PrivateKey | None = None) -> Json:
    head = len(desk.fleet.platform.entries) - 1 if seq is None else seq
    return crypto.make_certificate(root or root_private_key(), secret(epoch), epoch=epoch, seq=head)


def key_wrap(device: Actor, epoch: int, signer: Ed25519PrivateKey | None = None) -> Json:
    wrap = crypto.wrap_platform_key(
        device.identity.kem_public(), epoch=epoch, recipient=device.id, platform_key=secret(epoch)
    )
    sig = crypto.sign_platform_wrap(signer or root_private_key(), epoch=epoch, recipient=device.id, wrap=wrap)
    return {"epoch": epoch, "device_id": device.id, "wrap": wrap, "sig": sig}


def cred_wrap(desk: Desk, signer: Actor, user: Actor, cred_epoch: int = 1, platform_epoch: int = 1) -> Json:
    fields = {"user": user.id, "cred_epoch": cred_epoch, "platform_epoch": platform_epoch}
    public = b64u_decode(crypto.platform_kem_public(secret(platform_epoch)), 32)
    wrap = crypto.wrap_cred_key(public, cred_key=desk.key_only(user, cred_epoch), **fields)  # type: ignore[arg-type]
    sig = crypto.sign_cred_wrap(signer.identity.sig, wrap=wrap, **fields)  # type: ignore[arg-type]
    return {"user_id": user.id, "cred_epoch": cred_epoch, "platform_epoch": platform_epoch, "wrap": wrap, "sig": sig}


def post_root(desk: Desk, body: Json) -> Any:
    return desk.hub.root.post("/v1/platform/key", json=body)


@pytest.fixture
def two(desk: Desk) -> tuple[Actor, Actor]:
    first, _ = desk.fleet.platform_device()
    second, _ = desk.fleet.platform_device()
    return first, second


def test_the_operator_stores_an_epoch_and_its_wraps(desk: Desk, two: tuple[Actor, Actor]) -> None:
    first, second = two
    assert desk.hub.root.get("/v1/platform/key").json() == {"keys": [], "wraps": []}
    answer = post_root(desk, {"certificate": certificate(desk, 1), "wraps": [key_wrap(first, 1)]})
    assert answer.json() == {"stored": 1, "ignored": 0}, answer.text
    # the same certificate again with one wrap present and one new: idempotent per slot
    again = post_root(desk, {"certificate": certificate(desk, 1), "wraps": [key_wrap(first, 1), key_wrap(second, 1)]})
    assert again.json() == {"stored": 1, "ignored": 1}
    view = desk.hub.root.get("/v1/platform/key").json()
    assert [item["cert"]["epoch"] for item in view["keys"]] == [1]
    assert view["wraps"] == sorted(
        [{"epoch": 1, "device_id": first.id}, {"epoch": 1, "device_id": second.id}],
        key=lambda row: str(row["device_id"]),
    )
    assert desk.audit("platform_key.put")[0][5] == {"epoch": 1, "wraps": 1}
    # nothing new: no audit row
    assert post_root(desk, {"certificate": None, "wraps": []}).json() == {"stored": 0, "ignored": 0}
    assert len(desk.audit("platform_key.put")) == 2


def test_the_operator_is_refused(desk: Desk, two: tuple[Actor, Actor]) -> None:
    first, _ = two
    head = len(desk.fleet.platform.entries) - 1
    assert post_root(desk, {"certificate": certificate(desk, 1, seq=head + 1)}).json()["error"] == "params_invalid"
    other = Ed25519PrivateKey.generate()
    assert post_root(desk, {"certificate": certificate(desk, 1, root=other)}).status_code == 401
    assert post_root(desk, {"wraps": [key_wrap(first, 1)]}).json()["error"] == "wrap_unauthorized"
    assert post_root(desk, {"certificate": certificate(desk, 1)}).status_code == 200
    # another certificate for a stored epoch, a wrap for an org device, a wrap signed by somebody else
    assert post_root(desk, {"certificate": certificate(desk, 1, seq=0)}).json()["error"] == "params_invalid"
    assert post_root(desk, {"wraps": [key_wrap(desk.scene.device, 1)]}).json()["error"] == "wrap_unauthorized"
    assert post_root(desk, {"wraps": [key_wrap(first, 1, other)]}).status_code == 401
    assert desk.hub.root.get("/v1/platform/key").json()["wraps"] == []
    # the epoch follows the decertifications of the log, so an epoch may leave a gap; never one below the newest
    assert post_root(desk, {"certificate": certificate(desk, 3)}).json() == {"stored": 0, "ignored": 0}
    assert post_root(desk, {"certificate": certificate(desk, 2)}).json()["error"] == "params_invalid"
    view = desk.hub.root.get("/v1/platform/key").json()
    assert [item["cert"]["epoch"] for item in view["keys"]] == [1, 3]


def test_a_platform_device_reads_and_wraps(desk: Desk, two: tuple[Actor, Actor], monkeypatch: Any) -> None:
    first, second = two
    # before the first epoch nobody misses anything
    empty = desk.client(first).get("/v1/device/platform-key").json()
    assert (empty["keys"], empty["wraps"], empty["missing"]) == ([], [], [])
    post_root(desk, {"certificate": certificate(desk, 1), "wraps": [key_wrap(first, 1)]})
    view = desk.client(first).get("/v1/device/platform-key").json()
    assert view["missing"] == [second.id]
    assert [(item["epoch"], item["wrapped_by"]) for item in view["wraps"]] == [(1, None)]
    assert (view["cred_wraps"], view["next_after"]) == ([], None)
    # the second device holds nothing yet; an org device is no platform device
    assert desk.client(second).get("/v1/device/platform-key").json()["wraps"] == []
    assert desk.client(desk.scene.device).get("/v1/device/platform-key").status_code == 404
    # the first device wraps the epoch for the second and seals two users' CK
    writer, reader = desk.scene.writer, desk.scene.reader
    body = {
        "key_wraps": [key_wrap(second, 1, first.identity.sig)],
        "cred_wraps": [cred_wrap(desk, first, writer), cred_wrap(desk, first, reader)],
    }
    assert desk.client(first).post("/v1/device/platform-key/wraps", json=body).json() == {"stored": 3, "ignored": 0}
    assert desk.client(first).post("/v1/device/platform-key/wraps", json=body).json() == {"stored": 0, "ignored": 3}
    assert desk.audit("platform_key.wraps")[0][5] == {"stored": 3, "ignored": 0}
    seen = desk.client(second).get("/v1/device/platform-key").json()
    assert [item["wrapped_by"] for item in seen["wraps"]] == [first.id]
    assert seen["missing"] == []
    assert sorted(item["user_id"] for item in seen["cred_wraps"]) == sorted([writer.id, reader.id])
    # one page at a time
    monkeypatch.setattr(store, "PAGE", 1)
    page = desk.client(second).get("/v1/device/platform-key").json()
    assert len(page["cred_wraps"]) == 1
    assert page["next_after"] is not None
    rest = desk.client(second).get(f"/v1/device/platform-key?after={page['next_after']}").json()
    assert len(rest["cred_wraps"]) == 1
    assert rest["next_after"] is None
    assert rest["cred_wraps"][0]["user_id"] != page["cred_wraps"][0]["user_id"]
    # key wraps alone: only their recipient is told
    third, _ = desk.fleet.platform_device()
    alone = {"key_wraps": [key_wrap(third, 1, second.identity.sig)]}
    assert desk.client(second).post("/v1/device/platform-key/wraps", json=alone).json() == {"stored": 1, "ignored": 0}
    assert [item["wrapped_by"] for item in desk.client(third).get("/v1/device/platform-key").json()["wraps"]] == [
        second.id
    ]


def test_a_device_is_refused(desk: Desk, two: tuple[Actor, Actor]) -> None:
    first, second = two
    post_root(desk, {"certificate": certificate(desk, 1), "wraps": [key_wrap(first, 1)]})
    writer = desk.scene.writer
    post = desk.client(second).post
    # the second device holds no epoch: it may not wrap one
    assert (
        post("/v1/device/platform-key/wraps", json={"key_wraps": [key_wrap(first, 1, second.identity.sig)]}).json()[
            "error"
        ]
        == "wrap_unauthorized"
    )
    send = desk.client(first).post
    refused = [
        cred_wrap(desk, first, writer, cred_epoch=2),  # beyond the user's current CK epoch
        cred_wrap(desk, first, writer, platform_epoch=2),  # an unknown epoch
        cred_wrap(desk, first, desk.world.user(registered=False)),  # no user
    ]
    for item in refused:
        assert send("/v1/device/platform-key/wraps", json={"cred_wraps": [item]}).json()["error"] == "wrap_unauthorized"
    forged = cred_wrap(desk, second, writer)
    assert send("/v1/device/platform-key/wraps", json={"cred_wraps": [forged]}).status_code == 401
    assert (
        send(
            "/v1/device/platform-key/wraps", json={"key_wraps": [key_wrap(desk.scene.device, 1, first.identity.sig)]}
        ).json()["error"]
        == "wrap_unauthorized"
    )
    org = desk.client(desk.scene.device).post("/v1/device/platform-key/wraps", json={"cred_wraps": []})
    assert org.status_code == 403
    assert desk.audit("platform_key.wraps") == []


def member(desk: Desk, device: Actor) -> None:
    """The device as a member of the scene's org (the projection a `device_assign` writes)."""
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) VALUES (%s, %s, 'device',"
            " 'device', 0)",
            (desk.scene.org, device.id),
        )


def test_a_platform_device_reads_the_records_of_the_users_it_serves(desk: Desk, two: tuple[Actor, Actor]) -> None:
    first, second = two
    writer = desk.scene.writer
    assert desk.put(writer, desk.record(writer), 0).status_code == 200
    target = f"/v1/device/credentials/{writer.id}/github"
    # a platform device that shares no organization with the user reads nothing
    assert desk.client(first).get(target).status_code == 404
    member(desk, first)
    assert desk.client(first).get(target).status_code == 200
    # an organization's records stay with its devices, another org's device reads nothing
    assert desk.client(first).get(f"/v1/device/github-identities?owner_id={desk.scene.org}").status_code == 404
    assert desk.client(desk.stranger_device()).get(target).status_code == 404
    # notices reach the platform devices of the user's organizations once the user's CK is sealed for the platform key
    post_root(desk, {"certificate": certificate(desk, 1), "wraps": [key_wrap(first, 1)]})
    with desk.hub.pool.connection() as connection:
        assert store.platform_holders(connection, writer.id) == set()
    body = {"cred_wraps": [cred_wrap(desk, first, writer)]}
    assert desk.client(first).post("/v1/device/platform-key/wraps", json=body).status_code == 200
    root = root_private_key().public_key().public_bytes_raw()
    with desk.hub.pool.connection() as connection:
        assert {str(found) for found in store.platform_holders(connection, writer.id)} == {first.id}
        assert not store.readable_for_platform(connection, second.id, writer.id)
        assert not store.readable_for_platform(connection, desk.scene.device.id, writer.id)
        # the notices of a user's records reach the sharing platform device; an organization's keep to its devices
        assert first.id in {str(found) for found in eligibility.holder_ids(connection, writer.id, root)}
        org = eligibility.holder_ids(connection, desk.scene.org, root)
        assert org == eligibility.org_device_ids(connection, desk.scene.org, root)
        assert first.id not in {str(found) for found in org}


def test_an_organizations_sealed_key_reaches_no_platform_device(desk: Desk, two: tuple[Actor, Actor]) -> None:
    """ADR-1892 (amended): an organization's key sealed for the platform key - rows the hub stored while #1892 and
    #1913 took them - is handed to no platform device, not even one that is a member of the organization; a new one is
    refused. Users' keys are handed as before."""
    first, second = two
    member(desk, first)
    post_root(desk, {"certificate": certificate(desk, 1), "wraps": [key_wrap(first, 1), key_wrap(second, 1)]})
    writer = desk.scene.writer
    sealed = {"cred_wraps": [cred_wrap(desk, first, writer)]}
    assert desk.client(first).post("/v1/device/platform-key/wraps", json=sealed).status_code == 200
    org = desk.scene.org
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %s, 1, now())"
            " ON CONFLICT DO NOTHING",
            (org,),
        )
        connection.execute(
            "INSERT INTO hub.platform_cred_wrap (user_id, cred_epoch, platform_epoch, wrap, wrapped_by, sig,"
            " created_at) VALUES (%s, 1, 1, %s, %s, %s, now())",
            (org, secrets.token_bytes(80), first.id, secrets.token_bytes(64)),
        )
    for device in (first, second):
        handed = desk.client(device).get("/v1/device/platform-key").json()["cred_wraps"]
        assert [item["user_id"] for item in handed] == [writer.id], device
    fields = {"user": org, "cred_epoch": 1, "platform_epoch": 1}
    public = b64u_decode(crypto.platform_kem_public(secret(1)), 32)
    wrap = crypto.wrap_cred_key(public, cred_key=secrets.token_bytes(32), **fields)  # type: ignore[arg-type]
    sig = crypto.sign_cred_wrap(first.identity.sig, wrap=wrap, **fields)  # type: ignore[arg-type]
    item = {"user_id": org, "cred_epoch": 1, "platform_epoch": 1, "wrap": wrap, "sig": sig}
    refused = desk.client(first).post("/v1/device/platform-key/wraps", json={"cred_wraps": [item]})
    assert refused.json()["error"] == "wrap_unauthorized"
    with desk.hub.pool.connection() as connection:
        root = root_private_key().public_key().public_bytes_raw()
        assert not eligibility.holds(connection, first.id, org, root)


def test_a_row_of_a_decertified_wrapper_is_replaced(desk: Desk, two: tuple[Actor, Actor]) -> None:
    first, second = two
    post_root(desk, {"certificate": certificate(desk, 1), "wraps": [key_wrap(first, 1), key_wrap(second, 1)]})
    writer = desk.scene.writer
    body = {"cred_wraps": [cred_wrap(desk, first, writer)]}
    assert desk.client(first).post("/v1/device/platform-key/wraps", json=body).json()["stored"] == 1
    # while the first device is active its row stays; after its decertification the second device's row replaces it
    again = {"cred_wraps": [cred_wrap(desk, second, writer)]}
    assert desk.client(second).post("/v1/device/platform-key/wraps", json=again).json() == {"stored": 0, "ignored": 1}
    desk.fleet.platform.post({"type": "device_decertify", "device": first.id})
    assert desk.client(second).post("/v1/device/platform-key/wraps", json=again).json() == {"stored": 1, "ignored": 0}
    rows = desk.world.rows("SELECT wrapped_by::text FROM hub.platform_cred_wrap WHERE user_id = %s", writer.id)
    assert rows == [(second.id,)]


def test_a_wrap_needs_a_platform_device_as_sender(desk: Desk) -> None:
    root = root_private_key().public_key().public_bytes_raw()
    with desk.hub.pool.connection() as connection, pytest.raises(Exception, match="forbidden"):
        store.put_device(
            connection,
            device=desk.uuid(desk.scene.device),
            key_wraps=[],
            cred_wraps=[],
            now=desk.hub.clock(),
            root_key=root,
        )


def test_a_decertified_device_is_refused(desk: Desk, two: tuple[Actor, Actor]) -> None:
    """A decertified platform device is refused already by the device authentication; an organization's device by the
    gate `certified_seq` (ADR-471, `test_a_platform_device_reads_and_wraps`, `test_a_device_is_refused`)."""
    first, _second = two
    post_root(desk, {"certificate": certificate(desk, 1), "wraps": [key_wrap(first, 1)]})
    desk.fleet.platform.post({"type": "device_decertify", "device": first.id})
    read = desk.client(first).get("/v1/device/platform-key")
    assert (read.status_code, read.json()) == (401, {"error": "key_revoked"})
    posted = desk.client(first).post("/v1/device/platform-key/wraps", json={"cred_wraps": []})
    assert (posted.status_code, posted.json()) == (401, {"error": "key_revoked"})


def test_the_certificate_and_wraps_open(desk: Desk) -> None:
    device = desk.scene.device
    key = secret(3)
    cert = crypto.verify_certificate(root_private_key().public_key().public_bytes_raw(), certificate(desk, 3, seq=0))
    item = key_wrap(device, 3)
    opened = crypto.unwrap_platform_key(
        device.identity.kem, epoch=3, recipient=device.id, wrap=item["wrap"], certified_kem=str(cert["kem"])
    )
    assert opened == key
    with pytest.raises(Exception, match="decrypt_failed"):
        crypto.unwrap_platform_key(
            device.identity.kem,
            epoch=3,
            recipient=device.id,
            wrap=item["wrap"],
            certified_kem=crypto.platform_kem_public(secrets.token_bytes(32)),
        )
