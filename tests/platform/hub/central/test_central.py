"""U-HUB-central (rule E-62, ADR-538 step P1): the central certificate, the flag of the desired state, the routing of
credential operations and device requests to a central executor, and the scheduler that places no session on it."""

from __future__ import annotations

import threading
import time
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_hub.central import store
from agent_hub.crypto import central as crypto
from agent_hub.crypto.encoding import b64u_decode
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
    # a newer head takes the place of the stored certificate; an older or another one of the same head does not
    assert post(desk, certificate(desk, first)).json() == {"stored": True}
    third, _ = desk.fleet.platform_device()
    assert post(desk, certificate(desk, first)).json() == {"stored": True}
    assert desk.audit("platform_central.put")[-1][5] == {"seq": head(desk), "replaced": True}
    assert post(desk, certificate(desk, first, seq=since)).json()["error"] == "params_invalid"
    assert [item["cert"]["seq"] for item in desk.hub.root.get("/v1/platform/central").json()["certificates"]] == [
        head(desk)
    ]
    assert third.id not in desk.hub.root.get("/v1/platform/central").json()["valid"]
    # both certificates are stored (E-66), only the newest counts
    assert stored_seqs(desk, first) == [since, head(desk)]


def stored_seqs(desk: Desk, device: Actor) -> list[int]:
    with desk.hub.pool.connection() as connection:
        rows = connection.execute(
            "SELECT seq FROM hub.central_certificate WHERE device_id = %s ORDER BY seq", (device.id,)
        ).fetchall()
    return [int(found[0]) for found in rows]


def test_the_older_certificate_is_kept(desk: Desk, two: tuple[Actor, Actor]) -> None:
    """A newer certificate is stored next to the older one (E-66): the older one stays, only the newest counts."""
    first, _second = two
    older = certificate(desk, first)
    assert post(desk, older).json() == {"stored": True}
    desk.fleet.platform_device()
    newer = certificate(desk, first)
    assert post(desk, newer).json() == {"stored": True}
    assert stored_seqs(desk, first) == [older["cert"]["seq"], newer["cert"]["seq"]]
    # the newest is listed and judged, the older one again is refused and changes nothing
    view = desk.hub.root.get("/v1/platform/central").json()
    assert view == {"certificates": [newer], "valid": [first.id]}
    with desk.hub.pool.connection() as connection:
        assert store.valid_certificates(connection, root_public()) == [newer]
        assert store.is_executor(connection, UUID(first.id), root_public())
    assert post(desk, older).json()["error"] == "params_invalid"
    assert post(desk, newer).json() == {"stored": False}
    assert stored_seqs(desk, first) == [older["cert"]["seq"], newer["cert"]["seq"]]
    # the writer may not change or delete a stored certificate
    with desk.hub.pool.connection() as connection:
        for statement in (
            "UPDATE hub.central_certificate SET created_at = created_at",
            "DELETE FROM hub.central_certificate",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege), connection.transaction():
                connection.execute(statement)


def racing(desk: Desk, device: Actor, first_sig: bytes | None) -> Any:
    """`put_certificate` of the device's certificate while another transaction holds an uncommitted insert of the
    same device and `seq` with `first_sig` (the certificate's own signature when None); its answer or error code."""
    body = certificate(desk, device)
    sig = b64u_decode(body["sig"], 64) if first_sig is None else first_sig
    answer: dict[str, Any] = {}

    def second() -> None:
        with desk.hub.pool.connection() as connection:
            try:
                with connection.transaction():
                    answer["put"] = store.put_certificate(
                        connection, root=root_public(), certificate=body, now=desk.hub.clock()
                    )
            except HubError as error:
                answer["put"] = error.code

    with desk.hub.pool.connection() as connection:
        with connection.transaction():
            connection.execute(
                "INSERT INTO hub.central_certificate (device_id, seq, sig, created_at) VALUES (%s, %s, %s, %s)",
                (device.id, body["cert"]["seq"], sig, desk.hub.clock()),
            )
            thread = threading.Thread(target=second)
            thread.start()
            # the second insert waits for this transaction's row: commit only then
            for _ in range(500):
                waiting = connection.execute(
                    "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'"
                    " AND datname = current_database()"
                ).fetchone()
                if waiting is not None and waiting[0] > 0:
                    break
                time.sleep(0.01)
            else:
                pytest.fail("the second insert never waited")
        thread.join(10)
    return answer["put"]


def test_a_concurrent_first_certificate_is_a_repeat_or_refused(desk: Desk, two: tuple[Actor, Actor]) -> None:
    """Two first POSTs of one device at once: the second insert conflicts and is answered without a server error."""
    same, other = two
    assert racing(desk, same, None) == {"stored": False}
    assert racing(desk, other, bytes(64)) == "params_invalid"
    assert desk.audit("platform_central.put") == []


def test_a_decertified_executor_loses_the_role(desk: Desk, two: tuple[Actor, Actor]) -> None:
    first, second = two
    post(desk, certificate(desk, first))
    features(desk, first, "central.operations")
    assert central_state(desk, second)["functions"] == ["operations"]
    desk.fleet.platform.post({"type": "device_decertify", "device": first.id})
    view = desk.hub.root.get("/v1/platform/central").json()
    assert (len(view["certificates"]), view["valid"]) == (1, [])  # the row stays (E-66), the role is gone
    assert central_state(desk, second) == {
        "api": 2,
        "functions": [],
        "executor": False,
        "certificates": [],
        "operations": [],
        "routed": [],
        "renewals": [],
        "minted": [],
    }


# -- the flag of the desired state -------------------------------------------------------------------------------------


def test_nothing_changes_without_a_central_executor(desk: Desk, two: tuple[Actor, Actor]) -> None:
    first, _second = two
    empty = {
        "api": 2,
        "functions": [],
        "executor": False,
        "certificates": [],
        "operations": [],
        "routed": [],
        "renewals": [],
        "minted": [],
    }
    assert central_state(desk, first) == empty
    assert central_state(desk, desk.scene.device) == empty
    # a certificate alone names no function: the executor's runner has announced none
    post(desk, certificate(desk, first))
    assert central_state(desk, first)["functions"] == []
    assert central_state(desk, first)["executor"] is True


def test_the_flag_names_what_runs_centrally(desk: Desk, two: tuple[Actor, Actor]) -> None:
    first, second = two
    post(desk, certificate(desk, first))
    features(desk, first, "central.requests", "central.operations", "central.pull_outcomes", "central.measurement")
    seen = central_state(desk, second)
    assert seen["functions"] == ["measurement", "operations", "pull_outcomes", "requests"]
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


def route(desk: Desk, device: Actor) -> UUID | None:
    """The executor the rule of P1 names for an operation of the scene's workgroup on `device` (`store.candidates`,
    the first): the one the route of a pre-check names (`agent_hub.central.transfers.route`), which the registration of
    a hand-over then takes (`store.route_operation`, tested with real routes in
    `tests/platform/hub/operations/test_central_handover.py`)."""
    with desk.hub.pool.connection() as connection:
        found = store.candidates(
            connection,
            device=UUID(device.id),
            wg_id=UUID(desk.scene.wg),
            root_key=root_public(),
            now=desk.hub.clock(),
            online_seconds=ONLINE_SECONDS,
        )
    return found[0] if found else None


def test_a_credential_operation_goes_to_the_central_executor(desk: Desk, two: tuple[Actor, Actor]) -> None:
    session_device, executor = two
    join(desk, executor)
    # no executor exists yet
    assert route(desk, session_device) is None
    post(desk, certificate(desk, executor))
    assert route(desk, session_device) is None  # the executor's runner takes no operations yet
    features(desk, executor, "central.operations")
    assert route(desk, session_device) == UUID(executor.id)
    # the executor never takes the operations of its own sessions
    assert route(desk, executor) is None
    # web.request: ADR-904 S1b; mail.draft, mail.send, mail.label: ADR-904 S2a; telegram.*: ADR-904 S2b
    for credential in (
        "github.checkout",
        "mail.find",
        "dfx.debug",
        "web.request",
        "mail.draft",
        "mail.send",
        "mail.label",
        "telegram.find",
        "telegram.send",
    ):
        assert store.needs_credential(credential)
    # an operation that needs no credential stays with the session's device
    for local in ("workvm.request", "test.run", "task.complete", "subagent.request"):
        assert not store.needs_credential(local)


def test_no_routing_to_an_executor_that_cannot_serve(desk: Desk, two: tuple[Actor, Actor]) -> None:
    session_device, executor = two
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
