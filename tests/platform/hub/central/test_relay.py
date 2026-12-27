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
from agent_hub.scheduler import settings as scheduler_settings
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.orgs.support import Actor

from .test_central import ONLINE_SECONDS, central_state, certificate, features, post, root_public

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


def presence(desk: Desk, device: Actor, *, seen_ago: int = 0, disconnected: bool = False) -> None:
    """The device's live connection with its last heartbeat `seen_ago` seconds before the hub clock, or ended."""
    now = desk.hub.clock()
    seen = now - timedelta(seconds=seen_ago)
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.device_presence (device_id, hub_instance, connected_at, last_heartbeat_at,"
            " disconnected_at) VALUES (%s, 'test', %s, %s, %s) ON CONFLICT (device_id) DO UPDATE SET"
            " last_heartbeat_at = EXCLUDED.last_heartbeat_at, disconnected_at = EXCLUDED.disconnected_at",
            (device.id, seen, seen, now if disconnected else None),
        )


def online(desk: Desk) -> relay.Online:
    return relay.Online(desk.hub.clock(), ONLINE_SECONDS)


def executor_ready(desk: Desk, executor: Actor, runner: Actor) -> None:
    post(desk, certificate(desk, executor))
    features(desk, executor, "central.relay")
    features(desk, runner, "model.relay")
    presence(desk, executor)


def store(desk: Desk, executor: Actor, items: list[Json]) -> Json:
    with desk.hub.pool.connection() as connection, connection.transaction():
        return relay.store_grants(connection, UUID(executor.id), root_public(), items, online(desk))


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
        assert relay.listed(connection, UUID(executor.id), root_public(), online(desk)) == []
    assert store(desk, executor, [item(session)])["refused"][0]["reason"] == relay.NOT_CENTRAL


def test_the_executor_gets_the_sessions_and_the_runner_the_grant(desk: Desk, two: tuple[Actor, Actor]) -> None:
    runner, executor = two
    session = session_on(desk, runner)
    executor_ready(desk, executor, runner)
    # no key reported yet: nothing to seal to
    assert central_state(desk, executor)["relay"] == {"sessions": [], "runs": []}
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
        found = relay.grants_for(connection, UUID(runner.id), [session], root_public(), online(desk))
    assert found == {session: {"grant_id": grant["grant_id"], "boot_key": KEY, "sealed": SEALED}}
    # the grant is the newest for the key; a newer key leaves the runner without one until the executor seals again
    report_key(desk, runner, session, NEW_KEY, later=1)
    with desk.hub.pool.connection() as connection:
        assert relay.grants_for(connection, UUID(runner.id), [session], root_public(), online(desk)) == {}
    assert store(desk, executor, [item(session)])["refused"][0]["reason"] == relay.STALE_KEY
    newer = item(session, NEW_KEY)
    assert store(desk, executor, [newer])["stored"] == [newer["grant_id"]]
    assert central_state(desk, executor)["relay"]["sessions"][0]["grant_id"] == newer["grant_id"]


def test_the_device_state_carries_the_grant_to_the_sessions_device(desk: Desk) -> None:
    device = desk.scene.device  # a device that serves the scene's workgroup
    executor, _ = desk.fleet.platform_device()
    session = session_on(desk, device)
    report_key(desk, device, session, KEY)
    grant = uuid7()
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.relay_grant (grant_id, session_id, executor_id, boot_key, sealed, created_at)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            (grant, session, executor.id, bytes(32), base64.urlsafe_b64decode(SEALED + "=="), desk.hub.clock()),
        )

    def entry() -> Json:
        state = desk.client(device).get("/v1/device/state").json()
        [found] = [item for item in state["sessions"] if item["session_id"] == session]
        return dict(found)

    assert "relay" not in entry()  # a runner without `model.relay` gets none
    features(desk, device, "model.relay")
    assert "relay" not in entry()  # its executor is no valid central executor that serves the relay
    post(desk, certificate(desk, executor))
    features(desk, executor, "central.relay")
    assert "relay" not in entry()  # its executor is not online
    presence(desk, executor)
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
        assert relay.grants_for(connection, UUID(runner.id), [mine], root_public(), online(desk)) == {}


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


@pytest.mark.parametrize("sealed", ["A" * 97, "A" * 97 + "B"], ids=["length", "trailing-bits"])
def test_a_grant_whose_ciphertext_is_no_canonical_base64url_is_refused(
    desk: Desk, two: tuple[Actor, Actor], sealed: str
) -> None:
    """The whole push is refused, the good grant before it as well, and nothing is stored."""
    runner, executor = two
    session = session_on(desk, runner)
    executor_ready(desk, executor, runner)
    report_key(desk, runner, session, KEY)
    items = [item(session), {**item(session), "sealed": sealed}]
    unchecked: Json = {"extensions": {"contract": False}}  # the hub refuses it itself
    answer = desk.client(executor).post("/v1/device/relay-grants", json={"items": items}, **unchecked)
    assert (answer.status_code, answer.json()["error"]) == (400, "request_invalid")
    with desk.hub.pool.connection() as connection:
        assert connection.execute("SELECT 1 FROM hub.relay_grant").fetchall() == []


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
        window = SimpleNamespace(online_seconds=ONLINE_SECONDS, root_key=root_public())
        pushed = SimpleNamespace(connection=connection, device=UUID(runner.id), now=now, push=window, after=[])
        ahead = format_time(now + timedelta(hours=1))
        handlers.relay_key(pushed, RelayKeyBody(session_id=session, boot_key=KEY, at=ahead))  # type: ignore[arg-type]
        assert connection.execute(
            "SELECT reported_at FROM hub.relay_key WHERE session_id = %s", (session,)
        ).fetchall() == [(now,)]
        from_executor = SimpleNamespace(connection=connection, device=UUID(executor.id), now=now, push=window)
        with pytest.raises(HubError) as raised:  # a key of a session on another device
            handlers.relay_key(from_executor, RelayKeyBody(session_id=session, boot_key=KEY, at=ahead))  # type: ignore[arg-type]
        assert raised.value.code == "forbidden"
        # a report of the relay: the session of another device is taken only from the executor that serves it
        owner = handlers.session_of(pushed, session)  # type: ignore[arg-type]
        assert str(owner[3]) == session
        monkeypatch.setattr(scheduler_settings, "access", lambda: SimpleNamespace(root_key=root_public()))
        with pytest.raises(HubError):  # listed to it, but no grant of it yet: it serves nothing
            handlers.session_of(from_executor, session)  # type: ignore[arg-type]
        assert not handlers.relayed_elsewhere(pushed, session)  # type: ignore[arg-type]
        connection.execute(
            "INSERT INTO hub.relay_grant (grant_id, session_id, executor_id, boot_key, sealed, created_at)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            (uuid7(), session, executor.id, bytes(32), base64.urlsafe_b64decode(SEALED + "=="), now),
        )
        monkeypatch.setattr(scheduler_settings, "access", lambda: None)
        with pytest.raises(HubError):  # the hub's configuration is not bound yet
            handlers.session_of(from_executor, session)  # type: ignore[arg-type]
        assert not handlers.relayed_elsewhere(pushed, session)  # type: ignore[arg-type]
        monkeypatch.setattr(scheduler_settings, "access", lambda: SimpleNamespace(root_key=root_public()))
        assert handlers.session_of(from_executor, session) == owner  # type: ignore[arg-type]
        # the session runs through the relay: only its executor's observations count, never its runner's
        assert handlers.relayed_elsewhere(pushed, session)  # type: ignore[arg-type]
        assert not handlers.relayed_elsewhere(from_executor, session)  # type: ignore[arg-type]
        from agent_hub.outbox.bodies import AccessObservationBody  # noqa: PLC0415

        seen = AccessObservationBody.model_validate({"session_id": session, "seq": 9, "status": "401", "at": ahead})
        handlers.access_observation(pushed, seen)  # type: ignore[arg-type] # no effect: no order 9 is even looked up
        with pytest.raises(HubError) as raised:  # the executor's report is taken (and finds no order 9)
            handlers.access_observation(from_executor, seen)  # type: ignore[arg-type]
        assert raised.value.code == "not_found"
        other, _ = desk.fleet.platform_device()
        stranger = SimpleNamespace(connection=connection, device=UUID(other.id), now=now, push=window)
        with pytest.raises(HubError) as raised:
            handlers.session_of(stranger, session)  # type: ignore[arg-type]
        assert raised.value.code == "forbidden"
        with pytest.raises(HubError) as raised:
            handlers.session_of(from_executor, uuid7())  # type: ignore[arg-type]
        assert raised.value.code == "not_found"


def test_the_relay_serves_only_the_sessions_of_its_grants(desk: Desk, two: tuple[Actor, Actor]) -> None:
    runner, executor = two
    session = session_on(desk, runner)
    executor_ready(desk, executor, runner)

    def served(device: Actor, wanted: str = session) -> bool:
        with desk.hub.pool.connection() as connection:
            return relay.session_served(connection, UUID(device.id), root_public(), wanted, online(desk))

    def relayed(wanted: str = session) -> bool:
        with desk.hub.pool.connection() as connection:
            return relay.relayed(connection, root_public(), wanted, online(desk))

    assert (served(executor), relayed()) == (False, False)
    report_key(desk, runner, session, KEY)
    assert (served(executor), relayed()) == (False, False)  # listed, but no grant yet
    store(desk, executor, [item(session)])
    assert (served(executor), relayed()) == (True, True)
    assert not served(runner)
    assert (served(executor, "not-a-uuid"), relayed("not-a-uuid")) == (False, False)
    assert not served(executor, uuid7())
    # a new key of the session: its grant is for the old one
    report_key(desk, runner, session, NEW_KEY, later=1)
    assert (served(executor), relayed()) == (False, False)
    # the executor stops announcing the relay: it serves nothing, the session is no longer relayed
    store(desk, executor, [item(session, NEW_KEY)])
    assert served(executor)
    features(desk, executor)
    assert (served(executor), relayed()) == (False, False)
    # a key reported by another device than the session's
    report_key(desk, executor, session, KEY, later=2)
    assert not relayed()


@pytest.fixture
def three(desk: Desk) -> tuple[Actor, Actor, Actor]:
    found = [desk.fleet.platform_device()[0] for _ in range(3)]
    return found[0], found[1], found[2]


def test_each_session_has_one_executor_and_a_failed_one_strands_none(
    desk: Desk, three: tuple[Actor, Actor, Actor]
) -> None:
    runner, first, second = three
    executor_ready(desk, first, runner)
    executor_ready(desk, second, runner)
    session = session_on(desk, runner)
    report_key(desk, runner, session, KEY)

    def listing(executor: Actor) -> list[Json]:
        with desk.hub.pool.connection() as connection:
            return relay.listed(connection, UUID(executor.id), root_public(), online(desk))

    # both may issue while no grant exists
    assert [entry["grant_id"] for entry in listing(first)] == [None]
    assert [entry["grant_id"] for entry in listing(second)] == [None]
    grant = item(session)
    store(desk, first, [grant])
    # the session belongs to the first: listed to it with its grant, not listed to the second, which cannot store
    assert [entry["grant_id"] for entry in listing(first)] == [grant["grant_id"]]
    assert listing(second) == []
    assert store(desk, second, [item(session)])["refused"][0]["reason"] == relay.NOT_LISTED
    with desk.hub.pool.connection() as connection:
        assert set(relay.grants_for(connection, UUID(runner.id), [session], root_public(), online(desk))) == {session}
        # only the executor of the grant reports for the session, not the other valid one
        assert relay.session_served(connection, UUID(first.id), root_public(), session, online(desk))
        assert not relay.session_served(connection, UUID(second.id), root_public(), session, online(desk))
    # the first stops serving (no longer announces the relay): the second gets the session without a grant, the
    # runner gets no grant of the failed executor any more, and the second's new grant takes over
    features(desk, first)
    assert [entry["grant_id"] for entry in listing(second)] == [None]
    with desk.hub.pool.connection() as connection:
        assert relay.grants_for(connection, UUID(runner.id), [session], root_public(), online(desk)) == {}
    taken = item(session)
    desk.hub.clock.advance(1)  # a later grant: the newest per session and key counts
    assert store(desk, second, [taken])["stored"] == [taken["grant_id"]]
    assert [entry["grant_id"] for entry in listing(second)] == [taken["grant_id"]]
    with desk.hub.pool.connection() as connection:
        found = relay.grants_for(connection, UUID(runner.id), [session], root_public(), online(desk))
    assert found[session]["grant_id"] == taken["grant_id"]
    # the first comes back: the session stays with the second and is not listed to the first
    features(desk, first, "central.relay")
    assert listing(first) == []


def test_every_live_session_is_listed(desk: Desk, two: tuple[Actor, Actor], monkeypatch: pytest.MonkeyPatch) -> None:
    runner, executor = two
    executor_ready(desk, executor, runner)
    sessions = sorted(session_on(desk, runner) for _ in range(5))
    for session in sessions:
        report_key(desk, runner, session, KEY)
    monkeypatch.setattr(relay, "PAGE", 2)  # three pages, the last one short
    with desk.hub.pool.connection() as connection:
        listed = relay.listed(connection, UUID(executor.id), root_public(), online(desk))
    assert [entry["session_id"] for entry in listed] == sessions
    monkeypatch.setattr(relay, "PAGE", 5)  # a full last page, then an empty one
    with desk.hub.pool.connection() as connection:
        listed = relay.listed(connection, UUID(executor.id), root_public(), online(desk))
    assert [entry["session_id"] for entry in listed] == sessions


def test_a_crashed_executor_strands_no_session(desk: Desk, three: tuple[Actor, Actor, Actor]) -> None:
    """ADR-538 sections 1 and 3a step 2: an executor that crashed or lost its connection keeps its certificate and its
    announced features, but serves nothing - its session is listed to the next online executor, the runner gets no
    grant of it any more, and its reports are no longer taken (the online check of `store.route_operation`)."""
    runner, first, second = three
    executor_ready(desk, first, runner)
    executor_ready(desk, second, runner)
    session = session_on(desk, runner)
    report_key(desk, runner, session, KEY)

    def state() -> tuple[list[Any], list[Any], set[str], bool, bool]:
        with desk.hub.pool.connection() as connection:
            return (
                [entry["grant_id"] for entry in relay.listed(connection, UUID(first.id), root_public(), online(desk))],
                [entry["grant_id"] for entry in relay.listed(connection, UUID(second.id), root_public(), online(desk))],
                set(relay.grants_for(connection, UUID(runner.id), [session], root_public(), online(desk))),
                relay.session_served(connection, UUID(first.id), root_public(), session, online(desk)),
                relay.relayed(connection, root_public(), session, online(desk)),
            )

    grant = item(session)
    store(desk, first, [grant])
    assert state() == ([grant["grant_id"]], [], {session}, True, True)
    # the first's heartbeat goes stale (a crash: its connection is never ended), certificate and features unchanged
    presence(desk, first, seen_ago=ONLINE_SECONDS)
    assert state() == ([], [None], set(), False, False)
    assert store(desk, first, [item(session)])["refused"][0]["reason"] == relay.NOT_CENTRAL
    # a heartbeat within the window: the first serves again
    presence(desk, first, seen_ago=ONLINE_SECONDS - 1)
    assert state() == ([grant["grant_id"]], [], {session}, True, True)
    # the first's connection ended (disconnected) with a fresh heartbeat: it serves nothing either
    presence(desk, first, disconnected=True)
    assert state() == ([], [None], set(), False, False)
    # the second takes the session over
    taken = item(session)
    desk.hub.clock.advance(1)
    presence(desk, second)
    assert store(desk, second, [taken])["stored"] == [taken["grant_id"]]
    with desk.hub.pool.connection() as connection:
        found = relay.grants_for(connection, UUID(runner.id), [session], root_public(), online(desk))
    assert found[session]["grant_id"] == taken["grant_id"]


def test_the_central_store_has_one_online_check(desk: Desk, two: tuple[Actor, Actor]) -> None:
    """`store.online` is the presence rule of the scheduler (`stream.presence.online_devices`), in the input order."""
    from agent_hub.central import store as central_store  # noqa: PLC0415

    first, second = two
    presence(desk, first)
    presence(desk, second, seen_ago=ONLINE_SECONDS)
    now = desk.hub.clock()
    with desk.hub.pool.connection() as connection:
        found = central_store.online(
            connection, [UUID(second.id), UUID(first.id)], now=now, online_seconds=ONLINE_SECONDS
        )
        assert found == [UUID(first.id)]
        assert central_store.online(connection, [], now=now, online_seconds=ONLINE_SECONDS) == []


def test_the_relay_is_named_only_while_an_executor_that_serves_it_is_online(
    desk: Desk, three: tuple[Actor, Actor, Actor]
) -> None:
    """Review 1 at 2b70f8de, defect 4: `relay` leaves `central.functions` when the only executor that announced
    `central.relay` crashes (certificate and features unchanged), so the runners provision directly instead of waiting
    for a grant nobody issues; it returns once an executor is online again (`store.online`)."""
    runner, first, second = three
    executor_ready(desk, first, runner)

    def named() -> bool:
        return "relay" in central_state(desk, runner)["functions"]

    assert named()
    presence(desk, first, seen_ago=ONLINE_SECONDS)  # crashed: the heartbeat is stale
    assert not named()
    presence(desk, first, disconnected=True)  # its connection ended
    assert not named()
    presence(desk, first)
    assert named()
    # one of two executors offline: still named while the other serves
    executor_ready(desk, second, runner)
    presence(desk, first, seen_ago=ONLINE_SECONDS)
    assert named()
    presence(desk, second, seen_ago=ONLINE_SECONDS)
    assert not named()
    # online but without a valid certificate or the feature: not named
    features(desk, first)
    presence(desk, first)
    assert not named()


def test_a_new_boot_key_tells_the_online_executors_that_serve_the_relay(
    desk: Desk, three: tuple[Actor, Actor, Actor], published: Any
) -> None:
    """Review 2, defect 3: a stored `relay_key` with a new key of the session hints `reconcile` (after the commit) to
    the online executors that serve the relay, so they seal its grant at once instead of at their next pass; the same
    key again, an offline executor and one that serves no relay are not told."""
    from agent_hub.models import outbox as handlers  # noqa: PLC0415
    from agent_hub.outbox.bodies import RelayKeyBody  # noqa: PLC0415

    runner, first, second = three
    executor_ready(desk, first, runner)
    post(desk, certificate(desk, second))
    presence(desk, second)  # certified and online, but it serves no relay (no `central.relay`)
    session = session_on(desk, runner)

    def push(key: str, *, later: int = 0) -> set[str]:
        published.clear()
        now = desk.hub.clock() + timedelta(seconds=later)
        window = SimpleNamespace(online_seconds=ONLINE_SECONDS, root_key=root_public())
        with desk.hub.pool.connection() as connection, connection.transaction():
            pushed = SimpleNamespace(connection=connection, device=UUID(runner.id), now=now, push=window, after=[])
            handlers.relay_key(pushed, RelayKeyBody(session_id=session, boot_key=key, at=format_time(now)))  # type: ignore[arg-type]
            assert published.items() == []  # nothing before the commit
        for call in pushed.after:
            call()
        return {str(found.audience.id) for found in published.items() if found.frame == "reconcile"}

    assert push(KEY) == {first.id}  # the session's first key
    assert push(KEY, later=1) == set()  # the same key again: nothing new to seal
    assert push(NEW_KEY, later=2) == {first.id}  # a new key of the session
    presence(desk, first, seen_ago=ONLINE_SECONDS)  # the executor crashed
    assert push(KEY, later=3) == set()
    presence(desk, first)
    executor_ready(desk, second, runner)
    assert push(NEW_KEY, later=4) == {first.id, second.id}
