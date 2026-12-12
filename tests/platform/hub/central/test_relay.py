"""U-HUB-central (ADR-538 section 3a, step P3 part 2): the hub's part of the central model relay - boot keys kept as a
runner reports them, the sessions listed to a central executor that announced `central.relay`, grants stored only
for a listed session and its current key, the newest grant handed to the session's runner, and the relay's reports
taken for the sessions it serves. The hub opens nothing: a grant is ciphertext."""

from __future__ import annotations

import base64
import secrets
import uuid
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.central import relay
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.orgs.support import Actor

from .test_central import central_state, certificate, features, post, root_public

Json = dict[str, Any]


def key_text(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


KEY, NEW_KEY = key_text(bytes(32)), key_text(bytes([1]) * 32)
SEALED = key_text(secrets.token_bytes(80))


def uuid7() -> str:
    raw = bytearray(uuid.uuid4().bytes)
    raw[6] = (raw[6] & 0x0F) | 0x70
    return str(uuid.UUID(bytes=bytes(raw)))


@pytest.fixture
def two(desk: Desk) -> tuple[Actor, Actor]:
    first, _ = desk.fleet.platform_device()
    second, _ = desk.fleet.platform_device()
    return first, second


def session_on(desk: Desk, device: Actor, *, state: str = "working", family: str | None = "claude") -> str:
    now = desk.hub.clock()
    task, session = uuid7(), uuid7()
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
            " VALUES (%s, %s, %s, %s, 'working', %s, %s, %s)",
            (task, desk.scene.org, desk.scene.wg, desk.scene.admin.id, now, now, now),
        )
        connection.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at,"
            " model_access) VALUES (%s, %s, %s, %s, %s, %s, 0, %s, %s, 'subscription')",
            (session, task, desk.scene.org, desk.scene.wg, desk.scene.admin.id, device.id, state, now),
        )
        if family is not None:
            connection.execute(
                "UPDATE hub.session SET bound_family = %s, bound_model_id = NULL WHERE id = %s", (family, session)
            )
    return session


def report_key(desk: Desk, device: Actor, session: str, key: str, *, later: int = 0) -> None:
    with desk.hub.pool.connection() as connection, connection.transaction():
        relay.record_key(connection, UUID(device.id), UUID(session), key, desk.hub.clock() + timedelta(seconds=later))


def executor_ready(desk: Desk, executor: Actor, runner: Actor) -> None:
    post(desk, certificate(desk, executor))
    features(desk, executor, "central.relay")
    features(desk, runner, "model.relay")


def store(desk: Desk, executor: Actor, items: list[Json]) -> Json:
    with desk.hub.pool.connection() as connection, connection.transaction():
        return relay.store_grants(connection, UUID(executor.id), root_public(), items, desk.hub.clock())


def item(session: str, key: str = KEY, grant: str | None = None) -> Json:
    return {"session_id": session, "grant_id": grant or uuid7(), "boot_key": key, "sealed": SEALED}


def test_nothing_is_listed_without_an_executor_that_announced_the_relay(desk: Desk, two: tuple[Actor, Actor]) -> None:
    runner, executor = two
    session = session_on(desk, runner)
    report_key(desk, runner, session, KEY)
    features(desk, runner, "model.relay")
    post(desk, certificate(desk, executor))
    seen = central_state(desk, executor)
    assert "relay" not in seen
    assert "relay" not in seen["functions"]
    with desk.hub.pool.connection() as connection:
        assert relay.listed(connection, UUID(executor.id), root_public()) == []
    assert store(desk, executor, [item(session)])["refused"][0]["reason"] == relay.NOT_CENTRAL


def test_the_executor_gets_the_sessions_and_the_runner_the_grant(desk: Desk, two: tuple[Actor, Actor]) -> None:
    runner, executor = two
    session = session_on(desk, runner)
    executor_ready(desk, executor, runner)
    # no key reported yet: nothing to seal to
    assert central_state(desk, executor)["relay"] == {"sessions": []}
    report_key(desk, runner, session, KEY)
    seen = central_state(desk, executor)
    assert "relay" in seen["functions"]
    [listed] = seen["relay"]["sessions"]
    assert listed == {
        "session_id": session,
        "device_id": runner.id,
        "org_id": desk.scene.org,
        "owner_id": desk.scene.admin.id,
        "boot_key": KEY,
        "family": "claude",
        "access": None,
        "grant_id": None,
    }
    grant = item(session)
    assert store(desk, executor, [grant]) == {"stored": [grant["grant_id"]], "refused": []}
    assert central_state(desk, executor)["relay"]["sessions"][0]["grant_id"] == grant["grant_id"]
    with desk.hub.pool.connection() as connection:
        found = relay.grants_for(connection, UUID(runner.id), [session])
    assert found == {session: {"grant_id": grant["grant_id"], "boot_key": KEY, "sealed": SEALED}}
    # the grant is the newest for the key; a newer key leaves the runner without one until the executor seals again
    report_key(desk, runner, session, NEW_KEY, later=1)
    with desk.hub.pool.connection() as connection:
        assert relay.grants_for(connection, UUID(runner.id), [session]) == {}
    assert store(desk, executor, [item(session)])["refused"][0]["reason"] == relay.STALE_KEY
    newer = item(session, NEW_KEY)
    assert store(desk, executor, [newer])["stored"] == [newer["grant_id"]]
    assert central_state(desk, executor)["relay"]["sessions"][0]["grant_id"] == newer["grant_id"]


def test_the_device_state_carries_the_grant_to_the_sessions_device(desk: Desk) -> None:
    device = desk.scene.device  # a device that serves the scene's workgroup
    session = session_on(desk, device)
    report_key(desk, device, session, KEY)
    grant = uuid7()
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.relay_grant (grant_id, session_id, executor_id, boot_key, sealed, created_at)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            (grant, session, uuid7(), bytes(32), base64.urlsafe_b64decode(SEALED + "=="), desk.hub.clock()),
        )

    def entry() -> Json:
        state = desk.client(device).get("/v1/device/state").json()
        [found] = [item for item in state["sessions"] if item["session_id"] == session]
        return dict(found)

    assert "relay" not in entry()  # a runner without `model.relay` gets none
    features(desk, device, "model.relay")
    assert entry()["relay"] == {"grant_id": grant, "boot_key": KEY, "sealed": SEALED}


def test_a_grant_for_a_session_not_listed_is_refused(desk: Desk, two: tuple[Actor, Actor]) -> None:
    runner, executor = two
    executor_ready(desk, executor, runner)
    ended = session_on(desk, runner, state="stopped")
    report_key(desk, runner, ended, KEY)
    unbound = session_on(desk, runner, family=None)
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.session SET model_access = NULL WHERE id = %s", (unbound,))
    report_key(desk, runner, unbound, KEY)
    found = store(desk, executor, [item(ended), item(unbound)])
    assert [entry["reason"] for entry in found["refused"]] == [relay.NOT_LISTED, relay.NOT_LISTED]


def test_an_unbound_session_takes_the_family_of_its_access(desk: Desk, two: tuple[Actor, Actor]) -> None:
    runner, executor = two
    executor_ready(desk, executor, runner)
    session = session_on(desk, runner, family=None)
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.session SET model_access = 'platform' WHERE id = %s", (session,))
    report_key(desk, runner, session, KEY)
    assert central_state(desk, executor)["relay"]["sessions"][0]["family"] == "openrouter"


def test_a_device_of_an_organization_and_a_runner_without_the_feature_get_nothing(
    desk: Desk, two: tuple[Actor, Actor]
) -> None:
    runner, executor = two
    executor_ready(desk, executor, runner)
    session = session_on(desk, desk.scene.device)
    report_key(desk, desk.scene.device, session, KEY)
    assert central_state(desk, executor)["relay"]["sessions"] == []
    features(desk, runner)  # the runner no longer announces model.relay
    mine = session_on(desk, runner)
    report_key(desk, runner, mine, KEY)
    assert central_state(desk, executor)["relay"]["sessions"] == []
    with desk.hub.pool.connection() as connection:
        assert relay.grants_for(connection, UUID(runner.id), [mine]) == {}


def test_a_key_of_a_former_device_is_not_listed(desk: Desk, two: tuple[Actor, Actor]) -> None:
    runner, executor = two
    executor_ready(desk, executor, runner)
    session = session_on(desk, runner)
    report_key(desk, executor, session, KEY)  # reported by another device than the session's
    assert central_state(desk, executor)["relay"]["sessions"] == []


def test_an_invalid_key_is_refused(desk: Desk, two: tuple[Actor, Actor]) -> None:
    runner, _executor = two
    session = session_on(desk, runner)
    with pytest.raises(HubError) as raised:
        report_key(desk, runner, session, "short")
    assert raised.value.code == "params_invalid"


def test_the_route_stores_and_tells_the_runner(desk: Desk, two: tuple[Actor, Actor], published: Any) -> None:
    runner, executor = two
    session = session_on(desk, runner)
    executor_ready(desk, executor, runner)
    report_key(desk, runner, session, KEY)
    grant = item(session)
    answer = desk.client(executor).post("/v1/device/relay-grants", json={"items": [grant]})
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"stored": [grant["grant_id"]], "refused": []}
    told = {str(found.audience.id) for found in published.items() if found.frame == "reconcile"}
    assert runner.id in told


def test_the_outbox_handlers_of_the_relay(
    desk: Desk, two: tuple[Actor, Actor], monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_hub.models import outbox as handlers  # noqa: PLC0415
    from agent_hub.outbox.bodies import RelayKeyBody  # noqa: PLC0415

    runner, executor = two
    session = session_on(desk, runner)
    executor_ready(desk, executor, runner)
    now = desk.hub.clock()
    with desk.hub.pool.connection() as connection, connection.transaction():
        # the runner's `relay_key`: kept for the session on it, at the device's time when it is not ahead
        pushed = SimpleNamespace(connection=connection, device=UUID(runner.id), now=now)
        ahead = format_time(now + timedelta(hours=1))
        handlers.relay_key(pushed, RelayKeyBody(session_id=session, boot_key=KEY, at=ahead))  # type: ignore[arg-type]
        assert connection.execute(
            "SELECT reported_at FROM hub.relay_key WHERE session_id = %s", (session,)
        ).fetchall() == [(now,)]
        from_executor = SimpleNamespace(connection=connection, device=UUID(executor.id), now=now)
        with pytest.raises(HubError) as raised:  # a key of a session on another device
            handlers.relay_key(from_executor, RelayKeyBody(session_id=session, boot_key=KEY, at=ahead))  # type: ignore[arg-type]
        assert raised.value.code == "forbidden"
        # a report of the relay: the session of another device is taken only from the executor that serves it
        owner = handlers.session_of(pushed, session)  # type: ignore[arg-type]
        assert str(owner[3]) == session
        monkeypatch.setattr(handlers.scheduler_settings, "access", lambda: None)
        with pytest.raises(HubError):  # the hub's configuration is not bound yet
            handlers.session_of(from_executor, session)  # type: ignore[arg-type]
        monkeypatch.setattr(handlers.scheduler_settings, "access", lambda: SimpleNamespace(root_key=root_public()))
        assert handlers.session_of(from_executor, session) == owner  # type: ignore[arg-type]
        other, _ = desk.fleet.platform_device()
        with pytest.raises(HubError) as raised:
            handlers.session_of(SimpleNamespace(connection=connection, device=UUID(other.id)), session)  # type: ignore[arg-type]
        assert raised.value.code == "forbidden"
        with pytest.raises(HubError) as raised:
            handlers.session_of(from_executor, uuid7())  # type: ignore[arg-type]
        assert raised.value.code == "not_found"


def test_the_relay_serves_only_the_sessions_listed_to_it(desk: Desk, two: tuple[Actor, Actor]) -> None:
    runner, executor = two
    session = session_on(desk, runner)
    executor_ready(desk, executor, runner)
    with desk.hub.pool.connection() as connection:
        assert not relay.session_served(connection, UUID(executor.id), root_public(), session)
    report_key(desk, runner, session, KEY)
    with desk.hub.pool.connection() as connection:
        assert relay.session_served(connection, UUID(executor.id), root_public(), session)
        assert not relay.session_served(connection, UUID(runner.id), root_public(), session)
