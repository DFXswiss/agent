"""U-HUB-central (rule E-62, ADR-538 step P1): the central certificate, the flag of the desired state, the routing of
credential operations and device requests to a central executor, and the scheduler that places no session on it."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_hub.central import store
from agent_hub.crypto import central as crypto
from agent_hub.crypto.errors import CryptoError
from agent_hub.device.features import record_features
from agent_hub.errors import HubError
from agent_hub.outbox.handlers_operation import _check_reporter
from agent_hub.requests import purposes
from agent_hub.scheduler import load
from tests.platform.hub.conftest import root_private_key
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.orgs.support import Actor

Json = dict[str, Any]
ONLINE_SECONDS = 30


def root_public() -> bytes:
    return root_private_key().public_key().public_bytes_raw()


def head(desk: Desk) -> int:
    return len(desk.fleet.platform.entries) - 1


def certificate(desk: Desk, device: Actor, *, seq: int | None = None, root: Ed25519PrivateKey | None = None) -> Json:
    return crypto.make_certificate(root or root_private_key(), device=device.id, seq=head(desk) if seq is None else seq)


def post(desk: Desk, body: Json) -> Any:
    return desk.hub.root.post("/v1/platform/central", json={"certificate": body})


def features(desk: Desk, device: Actor, *announced: str) -> None:
    with desk.hub.pool.connection() as connection, connection.transaction():
        record_features(connection, device.id, list(announced))


def central_state(desk: Desk, device: Actor) -> Json:
    response = desk.client(device).get("/v1/device/state")
    assert response.status_code == 200, response.text
    return dict(response.json()["central"])


@pytest.fixture
def two(desk: Desk) -> tuple[Actor, Actor]:
    first, _ = desk.fleet.platform_device()
    second, _ = desk.fleet.platform_device()
    return first, second


# -- the certificate -------------------------------------------------------------------------------------------------


def test_the_certificate_verifies_only_under_the_root() -> None:
    device = "0193002d-0000-7000-8000-000000000042"
    made = crypto.make_certificate(root_private_key(), device=device, seq=7)
    assert crypto.verify_certificate(root_public(), made) == {"device": device, "seq": 7, "v": 1}
    other = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    with pytest.raises(CryptoError, match="signature_invalid"):
        crypto.verify_certificate(other, made)
    moved = {"cert": {**made["cert"], "seq": 8}, "sig": made["sig"]}  # type: ignore[dict-item]
    with pytest.raises(CryptoError, match="signature_invalid"):
        crypto.verify_certificate(root_public(), moved)
    for broken in ({"cert": made["cert"]}, {**made, "cert": {**made["cert"], "v": 2}}):  # type: ignore[dict-item]
        with pytest.raises(CryptoError, match="header_invalid"):
            crypto.verify_certificate(root_public(), broken)
    with pytest.raises(CryptoError, match="header_invalid"):
        crypto.make_certificate(root_private_key(), device="not-a-device", seq=1)


def test_the_operator_names_a_central_executor(desk: Desk, two: tuple[Actor, Actor], published: Any) -> None:
    first, second = two
    assert desk.hub.root.get("/v1/platform/central").json() == {"certificates": [], "valid": []}
    answer = post(desk, certificate(desk, first))
    assert answer.json() == {"stored": True}, answer.text
    assert post(desk, certificate(desk, first)).json() == {"stored": False}
    view = desk.hub.root.get("/v1/platform/central").json()
    assert view["valid"] == [first.id]
    assert [item["cert"]["device"] for item in view["certificates"]] == [first.id]
    rows = desk.audit("platform_central.put")
    assert [row[5] for row in rows] == [{"seq": head(desk), "replaced": False}]
    # every platform device is told to read its flag again
    told = {str(item.audience.id) for item in published.items() if item.frame == "reconcile"}
    assert {first.id, second.id} <= told


def test_the_operator_is_refused(desk: Desk) -> None:
    first, certified = desk.fleet.platform_device()
    since = head(desk)
    # beyond the head, before the device's certification, an org device, another root
    assert post(desk, certificate(desk, first, seq=since + 1)).json()["error"] == "params_invalid"
    assert post(desk, certificate(desk, first, seq=certified - 1)).json()["error"] == "params_invalid"
    assert post(desk, certificate(desk, desk.scene.device)).json()["error"] == "params_invalid"
    assert post(desk, certificate(desk, first, root=Ed25519PrivateKey.generate())).status_code == 401
    assert desk.hub.root.get("/v1/platform/central").json() == {"certificates": [], "valid": []}
    # a newer head replaces the stored certificate; an older or another one of the same head does not
    assert post(desk, certificate(desk, first)).json() == {"stored": True}
    third, _ = desk.fleet.platform_device()
    assert post(desk, certificate(desk, first)).json() == {"stored": True}
    assert desk.audit("platform_central.put")[-1][5] == {"seq": head(desk), "replaced": True}
    assert post(desk, certificate(desk, first, seq=since)).json()["error"] == "params_invalid"
    assert [item["cert"]["seq"] for item in desk.hub.root.get("/v1/platform/central").json()["certificates"]] == [
        head(desk)
    ]
    assert third.id not in desk.hub.root.get("/v1/platform/central").json()["valid"]


def test_a_decertified_executor_loses_the_role(desk: Desk, two: tuple[Actor, Actor]) -> None:
    first, second = two
    post(desk, certificate(desk, first))
    features(desk, first, "central.operations")
    assert central_state(desk, second)["functions"] == ["operations"]
    desk.fleet.platform.post({"type": "device_decertify", "device": first.id})
    view = desk.hub.root.get("/v1/platform/central").json()
    assert (len(view["certificates"]), view["valid"]) == (1, [])  # the row stays (E-66), the role is gone
    assert central_state(desk, second) == {
        "api": 1,
        "functions": [],
        "executor": False,
        "certificates": [],
        "operations": [],
        "routed": [],
    }


# -- the flag of the desired state -------------------------------------------------------------------------------------


def test_nothing_changes_without_a_central_executor(desk: Desk, two: tuple[Actor, Actor]) -> None:
    first, _second = two
    empty = {"api": 1, "functions": [], "executor": False, "certificates": [], "operations": [], "routed": []}
    assert central_state(desk, first) == empty
    assert central_state(desk, desk.scene.device) == empty
    # a certificate alone names no function: the executor's runner has announced none
    post(desk, certificate(desk, first))
    assert central_state(desk, first)["functions"] == []
    assert central_state(desk, first)["executor"] is True


def test_the_flag_names_what_runs_centrally(desk: Desk, two: tuple[Actor, Actor]) -> None:
    first, second = two
    post(desk, certificate(desk, first))
    features(desk, first, "central.requests", "central.operations", "central.pull_outcomes")
    seen = central_state(desk, second)
    assert seen["functions"] == ["operations", "pull_outcomes", "requests"]
    assert seen["executor"] is False
    assert [item["cert"]["device"] for item in seen["certificates"]] == [first.id]
    # a device of an organization is the recorded exception until D-538-1: nothing is central for it
    org = central_state(desk, desk.scene.device)
    assert (org["functions"], org["certificates"], org["executor"]) == ([], [], False)
    # a device that only announces a feature without a certificate takes nothing
    features(desk, first)
    features(desk, second, "central.operations")
    assert central_state(desk, second)["functions"] == []


# -- the routing of operations ---------------------------------------------------------------------------------------


def join(desk: Desk, device: Actor, *, online: bool = True) -> None:
    """The device as an active member of the scene's org assigned to its workgroup, online or not."""
    now = desk.hub.clock()
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) VALUES (%s, %s, 'device',"
            " 'device', 0) ON CONFLICT DO NOTHING",
            (desk.scene.org, device.id),
        )
        connection.execute(
            "INSERT INTO hub.wg_device (wg_id, device_id, assigned_seq) VALUES (%s, %s, 0)", (desk.scene.wg, device.id)
        )
        seen = now if online else now - timedelta(hours=1)
        connection.execute(
            "INSERT INTO hub.device_presence (device_id, hub_instance, connected_at, last_heartbeat_at)"
            " VALUES (%s, 'test', %s, %s)",
            (device.id, seen, seen),
        )


def route(desk: Desk, device: Actor, operation_type: str = "github.commit") -> UUID | None:
    with desk.hub.pool.connection() as connection:
        return store.route_operation(
            connection,
            device=UUID(device.id),
            wg_id=UUID(desk.scene.wg),
            operation_type=operation_type,
            root_key=root_public(),
            now=desk.hub.clock(),
            online_seconds=ONLINE_SECONDS,
        )


def test_a_credential_operation_goes_to_the_central_executor(desk: Desk, two: tuple[Actor, Actor]) -> None:
    session_device, executor = two
    join(desk, executor)
    # the runner of the session hands over, but no executor exists yet
    features(desk, session_device, "central.handover")
    assert route(desk, session_device) is None
    post(desk, certificate(desk, executor))
    assert route(desk, session_device) is None  # the executor's runner takes no operations yet
    features(desk, executor, "central.operations")
    assert route(desk, session_device) == UUID(executor.id)
    for credential in ("github.checkout", "mail.find", "dfx.debug"):
        assert route(desk, session_device, credential) == UUID(executor.id)
    # an operation that needs no credential stays with the session's device
    for local in ("workvm.request", "test.run", "task.complete", "subagent.request"):
        assert route(desk, session_device, local) is None
    # an older runner of the session executes everything itself
    features(desk, session_device)
    assert route(desk, session_device) is None
    # a device of an organization is the recorded exception until D-538-1
    features(desk, desk.scene.device, "central.handover")
    assert route(desk, desk.scene.device) is None


def test_no_routing_to_an_executor_that_cannot_serve(desk: Desk, two: tuple[Actor, Actor]) -> None:
    session_device, executor = two
    features(desk, session_device, "central.handover")
    post(desk, certificate(desk, executor))
    features(desk, executor, "central.operations")
    # not assigned to the workgroup
    assert route(desk, session_device) is None
    join(desk, executor, online=False)
    assert route(desk, session_device) is None  # offline
    desk.fleet.platform.post({"type": "device_decertify", "device": executor.id})
    assert route(desk, session_device) is None


def test_the_reporter_of_a_routed_operation() -> None:
    device, executor, other = (UUID(f"0193002d-0000-7000-8000-00000000000{n}") for n in (1, 2, 3))
    # not routed: only the session's device
    _check_reporter(device, device, None, "succeeded")
    with pytest.raises(HubError, match="forbidden"):
        _check_reporter(other, device, None, "succeeded")
    # routed: the executor reports every step, the session's device may only give it up
    for step in ("executing", "succeeded", "failed", "expired"):
        _check_reporter(executor, device, executor, step)
    _check_reporter(device, device, executor, "expired")
    for step in ("executing", "succeeded", "failed"):
        with pytest.raises(HubError, match="forbidden"):
            _check_reporter(device, device, executor, step)
    with pytest.raises(HubError, match="forbidden"):
        _check_reporter(other, device, executor, "expired")


# -- the device requests ---------------------------------------------------------------------------------------------


def row(device: str, kind: str = "platform", *, online: bool = True, can: list[str] | None = None) -> Json:
    return {
        "device_id": device,
        "kind": kind,
        "org_id": "org",
        "wg_ids": ["wg"],
        "online": online,
        "can": list(purposes.CAPABILITIES) if can is None else can,
    }


def test_a_central_executor_takes_the_requests_of_platform_devices() -> None:
    items = [row("a"), row("b"), row("c")]
    central = frozenset({"c"})
    for purpose in sorted(purposes.CENTRAL_PURPOSES):
        ordered, preferred = purposes.choose(items, purpose, org=None, wg="wg", first=None, central=central)
        assert preferred == "c", purpose
        assert ordered[0]["device_id"] == "c"
    # the purpose `request` and a hub without a central executor keep today's order
    assert purposes.choose(items, purposes.REQUEST, org=None, wg="wg", first=None, central=central)[1] == "a"
    assert purposes.choose(items, purposes.SUBSCRIPTION_LOGIN, org=None, wg="wg", first=None)[1] == "a"

    # an executor that cannot serve the purpose or is offline takes nothing (pull_status waits for its device)
    def taker(rows: list[Json], purpose: str) -> str | None:
        return purposes.choose(rows, purpose, org=None, wg="wg", first=None, central=central)[1]

    assert taker([row("a"), row("c", can=[purposes.GITHUB_SIGN_IN])], purposes.SUBSCRIPTION_LOGIN) == "a"
    offline = [row("a"), row("c", online=False)]
    assert taker(offline, purposes.CREDENTIAL_CHECK) == "a"
    assert taker(offline, purposes.PULL_STATUS) == "c"


def test_a_device_of_an_organization_keeps_its_requests() -> None:
    central = frozenset({"c"})
    items = [row("a", "org"), row("c")]
    for purpose in (purposes.SUBSCRIPTION_LOGIN, purposes.CREDENTIAL_CHECK):
        assert purposes.choose(items, purpose, org=None, wg="wg", first=None, central=central)[1] == "a"
    # the task's device of an organization stays first for its pull status
    assert purposes.choose(items, purposes.PULL_STATUS, org=None, wg="wg", first="a", central=central)[1] == "a"
    # the task's platform device gives way
    platform = [row("a"), row("c")]
    assert purposes.choose(platform, purposes.PULL_STATUS, org=None, wg="wg", first="a", central=central)[1] == "c"


def test_the_pull_status_goes_only_to_an_executor_of_the_workgroup() -> None:
    """An executor outside the workgroup cannot open its links: it never takes the pull status (Review 1)."""
    central = frozenset({"c"})
    outside = {**row("c"), "wg_ids": ["other"]}
    assert purposes.choose([outside], purposes.PULL_STATUS, org=None, wg="wg", first=None, central=central)[1] is None
    found = purposes.choose([row("a"), outside], purposes.PULL_STATUS, org=None, wg="wg", first="a", central=central)
    assert found[1] == "a"
    assert [item["device_id"] for item in found[0]] == ["a", "c"]
    # assigned to the workgroup, it takes it also while offline (a pull-status read waits for its device)
    inside = {**row("c", online=False), "wg_ids": ["wg"]}
    assert (
        purposes.choose([row("a"), inside], purposes.PULL_STATUS, org=None, wg="wg", first="a", central=central)[1]
        == "c"
    )


def test_the_devices_route_prefers_the_central_executor(desk: Desk, two: tuple[Actor, Actor]) -> None:
    """`GET /v1/me/devices?purpose=` reads the executors that take requests; without one nothing changes."""
    first, executor = sorted(two, key=lambda actor: actor.id)
    join(desk, first)
    join(desk, executor)
    writer = desk.scene.writer
    target = "/v1/me/devices?purpose=credential_check"
    before = writer.browser.get(target)
    assert before.status_code == 200, before.text
    assert before.json()["preferred"] == first.id  # the first online device by ID, as before
    post(desk, certificate(desk, executor))
    assert writer.browser.get(target).json() == before.json()  # no function announced: nothing changes
    features(desk, executor, "central.requests")
    after = writer.browser.get(target).json()
    assert after["preferred"] == executor.id
    assert after["devices"][0]["device_id"] == executor.id
    # the purpose `request` keeps today's order
    assert writer.browser.get("/v1/me/devices?purpose=request").json()["preferred"] == before.json()["preferred"]


# -- the scheduler ---------------------------------------------------------------------------------------------------


def test_no_session_is_placed_on_a_central_executor(desk: Desk) -> None:
    device = desk.scene.device
    with desk.hub.pool.connection() as connection:
        found = load.candidates(connection, desk.scene.wg, desk.hub.clock(), ONLINE_SECONDS)
    assert device.id in {item.device_id for item in found}
    # any stored certificate takes a device out of the placement
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.central_certificate (device_id, seq, sig, created_at) VALUES (%s, 0, %s, %s)",
            (device.id, bytes(64), desk.hub.clock()),
        )
    with desk.hub.pool.connection() as connection:
        found = load.candidates(connection, desk.scene.wg, desk.hub.clock(), ONLINE_SECONDS)
    assert device.id not in {item.device_id for item in found}
