"""U-HUB-models (KONZEPT E-73, ADR-818 sections 5 to 7): the access order on the wire. The hub tells the runner its
choice as `sessions[].access` of `GET /v1/device/state` (`subscriptions.api` 6) and, for a child that starts before
the next device state lists it, as `child_access` of the registration answer of `subagent.request` - only to a runner
that announced `model.access_order`. An order for such a runner is a placement that counts, an order for any other
runner is recorded as not applied. A runner whose own check refuses an order reports `access_refused`: the hub keeps
the refusal for that device and decides again at once. Nothing is deleted."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.device.features import MODEL_ACCESS_ORDER, TASK_MODEL, VM_CPUS, VM_NAMED, announced
from agent_hub.models import access, limits
from agent_hub.models.access import SHARED, Order
from agent_hub.operations import placement
from agent_hub.scheduler import settings
from agent_hub.sessions.effects import Effects
from agent_hub.stream import presence
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.device.support import CAPACITY
from tests.platform.hub.events.support import Json
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import (
    DEEPSEEK,
    FABLE,
    LATER,
    OPUS,
    _candidates,
    _child,
    _current,
    _decide,
    _further,
    _kind,
    _log,
    _obeys,
    _session,
    _settings,
    _task,
)
from tests.platform.hub.models.test_choice import _record
from tests.platform.hub.orgs.support import Actor, new_id


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    """The configuration the decisions of the registration, the outbox handlers and the connection need, bound."""
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def _now(keys: Keys) -> datetime:
    found: datetime = keys.hub.clock()
    return found


def _wait(keys: Keys, seconds: float) -> datetime:
    keys.hub.clock.advance(seconds)
    return _now(keys)


def _placed(keys: Keys, device: Actor | None = None, applied: bool = True) -> tuple[str, Order]:
    """A session on `device`, decided now; its device's runner obeys the orders unless `applied` is false."""
    session = _session(keys, device)
    order = _decide(keys, session, _now(keys), applied=applied)
    assert order is not None
    return session, order


def _measured(keys: Keys, owner: str, used: float) -> str:
    """A further subscription of `owner` released for the organization, read five minutes before the hub's time."""
    return _further(keys, owner, used, fetched=_now(keys) - timedelta(minutes=5))


def _listed(keys: Keys, device: Actor) -> dict[str, Json | None]:
    """`access` of every session `GET /v1/device/state` lists for the device (None: the entry has none)."""
    return {item["session_id"]: item.get("access") for item in keys.state(device)["sessions"]}


def _refuse(keys: Keys, session: str, reason: str, seq: int = 1, device: Actor | None = None) -> Any:
    """Push one refusal a second later; `(status, error)` of its receipt."""
    _wait(keys, 1)
    body = {"session_id": session, "seq": seq, "reason": reason}
    return keys.status("access_refused", body, device or keys.device)


def _refusals(keys: Keys, key: str) -> list[tuple[Any, ...]]:
    """`(reason, device, until, identity)` of every refusal kept for an access, oldest first."""
    rows = keys.rows(
        "SELECT reason, device_id::text, until, identity FROM hub.access_limit WHERE access_key = %s"
        " AND kind = 'runner_refused' ORDER BY created_at, id",
        key,
    )
    return [tuple(row) for row in rows]


def _reconciled(published: MemoryPublisher) -> list[str]:
    """The devices that got the hint `reconcile`, in order."""
    return [str(entry.audience.id) for entry in published.items() if entry.frame == "reconcile"]


# --- the order in the device state ---


def test_the_device_state_carries_the_order_of_every_session(keys: Keys) -> None:
    writer = keys.bill.scene.writer.id
    device = keys.bill.platform(keys.device)
    _settings(keys, "subscription")
    record = _further(keys, writer, 10)  # 90 free
    shared, order = _placed(keys, device)
    assert order == Order("subscription", SHARED, record)
    # an order of before 2026-12-27 on a token file, which stands until the hub decides again for the session
    on_file = _session(keys, device)
    keys.execute(
        "INSERT INTO hub.session_access (session_id, seq, kind, source, key, cause, applied, decided_at)"
        " VALUES (%s, 1, 'subscription', 'file', 'operator:max-01', %s::jsonb, true, %s)",
        on_file,
        json.dumps({"trigger": "start", "reason": None}),
        _now(keys),
    )
    # the owner's own record, DFX access, no access at all, and a session the hub never decided for
    _record(keys, writer, "claude_subscription")
    own, _order = _placed(keys, device)
    _settings(keys, "platform")
    platform, _order = _placed(keys, device)
    _settings(keys, "api_key")
    none, order = _placed(keys, device)
    assert order == Order(reason=access.UNAVAILABLE)
    undecided = _session(keys, device)
    state = keys.state(device)
    assert state["subscriptions"]["api"] >= 6
    found = {item["session_id"]: item.get("access") for item in state["sessions"]}
    start = {"trigger": "start", "reason": None}
    assert found == {
        shared: {
            "seq": 1,
            "kind": "subscription",
            "source": "shared",
            "subscription_id": record,
            "wait": None,
            "cause": start,
        },
        on_file: {"seq": 1, "kind": "subscription", "source": "file", "file": "max-01", "wait": None, "cause": start},
        own: {"seq": 1, "kind": "subscription", "source": "own", "wait": None, "cause": start},
        platform: {"seq": 1, "kind": "platform", "wait": None, "cause": start},
        none: {"seq": 1, "kind": None, "wait": None, "cause": {"trigger": "start", "reason": access.UNAVAILABLE}},
        undecided: None,
    }
    # a session that waits on a used-up access: the order names the access it starts on and the wait
    keys.execute("DELETE FROM hub.credential WHERE owner_id = %s AND is_primary", writer)
    _settings(keys, "subscription")
    full = _further(keys, writer, 100)
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", record)
    waiting, order = _placed(keys, device)
    assert order == Order("subscription", SHARED, full, LATER, False)
    assert _listed(keys, device)[waiting] == {
        "seq": 1,
        "kind": "subscription",
        "source": "shared",
        "subscription_id": full,
        "wait": {"until": format_time(LATER), "dfx_choice": False},
        "cause": start,
    }
    # a new order of a session raises its `seq`; the state lists the newest one only
    assert _decide(keys, shared, _now(keys)) == Order("subscription", SHARED, full, LATER, False)
    again = _listed(keys, device)[shared]
    assert again is not None
    assert (again["seq"], again["subscription_id"]) == (2, full)
    with keys.hub.pool.connection() as connection:
        assert access.orders(connection, []) == {}
        assert set(access.orders(connection, [UUID(shared), new_id()])) == {shared}


def test_simultaneous_starts_on_two_devices_spread_through_the_device_state(keys: Keys) -> None:
    """ADR-818 amendment of 2026-12-31: the second start waits for the first one's placement and counts it - 75 %
    for one session beat 80 % for two, so the two runners are ordered different subscriptions."""
    writer = keys.bill.scene.writer.id
    first, second = _measured(keys, writer, 20), _measured(keys, writer, 25)  # 80 and 75 free
    devices = [keys.device, keys.issuer]
    sessions = [_session(keys, device) for device in devices]
    for session in sessions:
        _obeys(keys, session)
    hub = keys.hub
    decided, go = threading.Event(), threading.Event()

    def start(n: int) -> None:
        with hub.pool.connection() as connection, connection.transaction():
            access.decide_placed(connection, sessions[n], _now(keys), trigger=access.START)
            if n == 0:
                decided.set()
                assert go.wait(30)  # the placement is not committed yet

    threads = [threading.Thread(target=start, args=(n,)) for n in (0, 1)]
    threads[0].start()
    assert decided.wait(30)
    threads[1].start()
    until_waiting(hub.pool, what="the second start")  # not a fixed sleep (`lock_waits`)
    assert threads[1].is_alive()  # the second start waits for the first one's placement
    assert keys.rows("SELECT count(*) FROM hub.session_access") == [(0,)]
    go.set()
    for thread in threads:
        thread.join(30)
    orders = [_listed(keys, device)[session] for device, session in zip(devices, sessions, strict=True)]
    assert [None if order is None else order["subscription_id"] for order in orders] == [first, second]
    assert [_current(keys, session)[6] for session in sessions] == [True, True]
    assert _candidates(keys, sessions[1])[first]["placements"] == 1
    assert _candidates(keys, sessions[1])[second]["rank"] == 75.0


# --- applied or not, and a runner that announces the feature ---


def test_an_order_counts_only_for_a_runner_that_obeys(keys: Keys, caplog: pytest.LogCaptureFixture) -> None:
    writer = keys.bill.scene.writer.id
    first, second = _measured(keys, writer, 20), _measured(keys, writer, 25)  # 80 and 75 free
    # a runner without the feature still chooses itself: its order is recorded as not applied and counts for nothing
    old, order = _placed(keys, applied=False)
    assert order == Order("subscription", SHARED, first)
    assert (_current(keys, old)[6], _log(keys, old)[0][7]) == (False, False)
    other, order = _placed(keys, keys.issuer)
    assert order == Order("subscription", SHARED, first)
    assert _candidates(keys, other)[first]["placements"] == 0
    assert (_current(keys, other)[6], _log(keys, other)[0][7]) == (True, True)
    with caplog.at_level("INFO", logger="agent_hub.scheduler"):
        third, order = _placed(keys, keys.issuer)
    assert order == Order("subscription", SHARED, second)  # 75 for one session beat 80 for two
    assert _candidates(keys, third)[first]["placements"] == 1  # the applied order counts, the other one does not
    assert f"session={third}" in caplog.text
    assert "applied=yes" in caplog.text
    # an order without an access is no placement, also for a runner that obeys
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = ANY(%s::uuid[])", [first, second])
    none, order = _placed(keys, keys.issuer)
    assert order == Order(reason=access.UNAVAILABLE)
    assert _current(keys, none)[6] is False
    with keys.hub.pool.connection() as connection:
        assert announced(connection, keys.issuer.id, MODEL_ACCESS_ORDER) is True
        assert announced(connection, keys.issuer.id, "other.feature") is False
        assert announced(connection, new_id(), MODEL_ACCESS_ORDER) is False


def _connect(keys: Keys, device: Actor, *features: str) -> bool | None:
    with keys.hub.pool.connection() as connection, connection.transaction():
        return presence.connect(connection, UUID(device.id), "test", _now(keys), 30, features=features)


def test_a_runner_that_announces_the_feature_gets_orders_that_count(
    keys: Keys, caplog: pytest.LogCaptureFixture
) -> None:
    writer = keys.bill.scene.writer.id
    first, second = _measured(keys, writer, 20), _measured(keys, writer, 25)  # 80 and 75 free
    device = keys.device
    old, order = _placed(keys, applied=False)
    assert order == Order("subscription", SHARED, first)
    undecided = _session(keys)
    ended = _session(keys, state="stopped")
    # a session without an access: nothing to carry out, so nothing to adopt
    nothing = _session(keys)
    keys.execute(
        "INSERT INTO hub.session_access (session_id, seq, kind, cause, applied, decided_at)"
        " VALUES (%s, 1, NULL, '{}', false, %s)",
        nothing,
        _now(keys),
    )
    # a connection without the feature changes nothing
    assert _connect(keys, device, "vm.choice") is not None
    assert (_current(keys, old)[0], _current(keys, old)[6]) == (1, False)
    # the runner announces that it obeys: its live sessions get orders that count, each keeping what it runs on
    _wait(keys, 1)
    assert _connect(keys, device, "vm.choice", MODEL_ACCESS_ORDER) is not None
    assert _current(keys, old)[:7] == (
        2,
        "subscription",
        SHARED,
        first,
        None,
        {"trigger": "runner", "reason": None},
        True,
    )
    # the session without an order is decided for the first time, after the adopted one counts: 75 against 80 for two
    assert _current(keys, undecided)[:4] == (1, "subscription", SHARED, second)
    assert _candidates(keys, undecided)[second]["rank"] == 75.0
    assert _current(keys, undecided)[6] is True
    assert _current(keys, nothing)[0] == 1
    assert keys.rows("SELECT count(*) FROM hub.session_access WHERE session_id = %s", ended) == [(0,)]
    # the next connection of the runner decides nothing again
    _wait(keys, 1)
    assert _connect(keys, device, MODEL_ACCESS_ORDER) is not None
    assert (_current(keys, old)[0], _current(keys, undecided)[0]) == (2, 1)
    # a device that is not active is not connected, and nothing is decided for it
    _obeys(keys, old, False)
    keys.execute("UPDATE hub.device SET state = 'decertified' WHERE id = %s", device.id)
    assert _connect(keys, device, MODEL_ACCESS_ORDER) is None
    assert _current(keys, old)[0] == 2
    # before the configuration is bound nothing is decided: the log says so, and the next connection adopts
    waiting = _session(keys, keys.issuer)
    settings.unbind()
    assert _connect(keys, keys.issuer, MODEL_ACCESS_ORDER) is not None
    assert f"access.undecided session={waiting} trigger=runner reason=unbound" in caplog.text
    assert keys.rows("SELECT count(*) FROM hub.session_access WHERE session_id = %s", waiting) == [(0,)]


def _served(keys: Keys, session: str, record: str, owner: str) -> None:
    """The session's runner reported a request on the subscription `record` (`hub.subscription_usage`), and the
    session runs on a subscription (`model_access`)."""
    keys.execute("UPDATE hub.session SET model_access = 'subscription' WHERE id = %s", session)
    keys.execute(
        "INSERT INTO hub.subscription_usage (credential_id, owner_id, user_id, org_id, session_id, slot, requests,"
        " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens)"
        " VALUES (%s, %s, %s, %s, %s, %s, 1, 10, 5, 0, 0)",
        record,
        owner,
        owner,
        keys.org,
        session,
        _now(keys),
    )


def _placed_at(keys: Keys, session: str) -> datetime:
    [(found,)] = keys.rows("SELECT placed_at FROM hub.session_access WHERE session_id = %s", session)
    assert isinstance(found, datetime)
    return found


def test_an_adopted_session_keeps_what_its_runner_put_it_on_not_the_guess_of_the_hub(
    keys: Keys, published: MemoryPublisher
) -> None:
    """ADR-818 section 7: while a runner chose itself, the hub's order for its session was a guess no runner carried
    out. When that runner starts to obey, the session keeps the subscription it actually runs on - the one its usage
    names -, also when the hub's guess names another one that has more free quota."""
    writer = keys.bill.scene.writer.id
    device = keys.device
    first, second = _measured(keys, writer, 20), _measured(keys, writer, 25)  # 80 and 75 free
    old, guess = _placed(keys, applied=False)
    assert guess == Order("subscription", SHARED, first)
    started = _now(keys) - timedelta(hours=1)
    keys.execute("UPDATE hub.session SET created_at = %s WHERE id = %s", started, old)
    _served(keys, old, second, writer)  # its runner put it on the other one
    # a session on a token file, as a runner of before 2026-12-27 ran it: no record serves it and its runner names no
    # file, so the hub's guess of a file is what it is taken to run on
    on_file = _session(keys)
    keys.execute("UPDATE hub.session SET model_access = 'subscription' WHERE id = %s", on_file)
    keys.execute(
        "INSERT INTO hub.session_access (session_id, seq, kind, source, key, cause, applied, decided_at)"
        " VALUES (%s, 1, 'subscription', 'file', 'operator:gone', '{}', false, %s)",
        on_file,
        _now(keys),
    )
    # a session on DFX platform access keeps its kind as well (the owner's preference allows it)
    on_platform = _session(keys)
    keys.execute("UPDATE hub.session SET model_access = 'platform' WHERE id = %s", on_platform)
    keys.bill.platform(device)
    _wait(keys, 1)
    published.clear()
    assert _connect(keys, device, MODEL_ACCESS_ORDER) is not None
    assert _current(keys, old)[:7] == (
        2,
        "subscription",
        SHARED,
        second,
        None,
        {"trigger": "runner", "reason": None},
        True,
    )
    # its placement is as old as its start, not as the runner's announcement of the feature
    assert _placed_at(keys, old) == started
    # a token file is no access any more: the session cannot stay there and gets the highest figure, `first` (80)
    assert _current(keys, on_file)[1:4] == ("subscription", SHARED, first)
    assert _current(keys, on_platform)[1:4] == ("platform", None, None)
    # the next start counts the session placed just now on `first`, which outweighs nothing: `first` again
    later = _session(keys)
    assert _decide(keys, later, _now(keys), applied=True) == Order("subscription", SHARED, first)
    assert _candidates(keys, later)[first]["placements"] == 1


def _used(keys: Keys, session: str, tokens: int, received: datetime) -> None:
    """The session's usage as its `usage` items left it (`hub.usage_counter`): its tokens, and when the hub received
    the latest item."""
    keys.execute(
        "INSERT INTO hub.usage_counter (session_id, input_tokens, cost_basis, updated_at)"
        " VALUES (%s, %s, 'provider', %s)",
        session,
        tokens,
        received,
    )


def test_a_session_its_runner_moved_from_a_record_to_a_token_file_is_not_adopted_onto_the_record(keys: Keys) -> None:
    """ADR-818 section 7: only a request on a record leaves a row that names its subscription - a request on a token
    file, which runners of before 2026-12-27 made, left none. A session such a runner moved from a record to a token
    file still has the record as the newest one that served it; the hub adopts it onto that record only while no
    later request went by without a record. A token file is no access any more, so the session gets a new choice."""
    writer = keys.bill.scene.writer.id
    device = keys.bill.platform(keys.device)
    record = _measured(keys, writer, 60)  # 40 free
    freest = _measured(keys, writer, 10)  # 90 free: what a new choice takes, also the second one (45)
    later = _now(keys) + timedelta(minutes=10)  # after the five-minute slot of the record's use

    def session(tokens: int, received: datetime, guess: str | None = None) -> str:
        """A session the record served once (15 tokens), with all its tokens and the time of its latest usage; the
        hub's own order for it, which no runner carried out, names the token file `guess`."""
        found = _session(keys, device)
        _served(keys, found, record, writer)
        _used(keys, found, tokens, received)
        if guess is not None:
            keys.execute(
                "INSERT INTO hub.session_access (session_id, seq, kind, source, key, cause, applied, decided_at)"
                " VALUES (%s, 1, 'subscription', 'file', %s, '{}', false, %s)",
                found,
                guess,
                _now(keys),
            )
        return found

    # moved to a token file: tokens without a record, the latest usage after the record's last use
    moved = session(40, later, guess="operator:max-02")
    lost = session(40, later)
    # tokens without a record, but none after the record's last use: the session moved from a file to the record
    back = session(40, _now(keys))
    # every token on the record: it never ran on anything else, whenever its latest usage was received
    only = session(15, later)
    assert _connect(keys, device, MODEL_ACCESS_ORDER) is not None
    # not the record: the file the hub guessed is no access any more, and without such a guess nothing is kept either -
    # both sessions get a new choice
    assert _current(keys, moved)[1:4] == ("subscription", SHARED, freest)
    assert _current(keys, lost)[1:4] == ("subscription", SHARED, freest)
    # the record is what these two run on: they keep it, also while another subscription has more free quota
    assert _current(keys, back)[1:4] == ("subscription", SHARED, record)
    assert _current(keys, only)[1:4] == ("subscription", SHARED, record)


def test_what_an_adopted_session_runs_on_is_read_from_what_its_runner_reported(keys: Keys) -> None:
    writer = keys.bill.scene.writer.id
    _record(keys, writer, "claude_subscription")
    _record(keys, writer, "anthropic_api_key")
    own_record = "SELECT id::text FROM hub.credential WHERE owner_id = %s AND kind = %s AND is_primary"
    [(primary,)] = keys.rows(own_record, writer, "claude_subscription")
    # on the owner's own subscription: its primary record served the session
    own = _session(keys)
    _served(keys, own, primary, writer)
    # on the owner's API key: the walk alone would put it on the own subscription, which comes first
    on_key = _session(keys)
    keys.execute("UPDATE hub.session SET model_access = 'api_key' WHERE id = %s", on_key)
    # on a subscription nothing tells which: no record served it yet and the hub guessed none - nothing is kept
    unknown = _session(keys)
    keys.execute("UPDATE hub.session SET model_access = 'subscription' WHERE id = %s", unknown)
    assert _connect(keys, keys.device, MODEL_ACCESS_ORDER) is not None
    assert _current(keys, own)[1:4] == ("subscription", "own", None)
    assert _current(keys, on_key)[1:4] == ("api_key", "own", None)
    assert _current(keys, unknown)[1:4] == ("subscription", "own", None)
    assert all(_current(keys, session)[6] is True for session in (own, on_key, unknown))


def test_the_wait_of_an_adopted_session_reaches_the_browsers(keys: Keys) -> None:
    """The hub writes the wait of a session with its order only for a runner that obeys (ADR-818 section 6). When a
    runner starts to obey, the `session` frame of that wait is recorded on the effects of the connection, which the
    stream service sends after its commit."""
    writer = keys.bill.scene.writer.id
    _settings(keys, "subscription")
    _measured(keys, writer, 100)  # the only subscription it may use is used up
    session, order = _placed(keys, applied=False)
    assert order.wait_until is not None
    assert keys.rows("SELECT wait_until FROM hub.session WHERE id = %s", session) == [(None,)]
    effects = Effects()
    hub = keys.hub
    with hub.pool.connection() as connection, connection.transaction():
        found = presence.connect(
            connection, UUID(keys.device.id), "test", _now(keys), 30, features=[MODEL_ACCESS_ORDER], effects=effects
        )
    assert found is not None
    assert keys.rows("SELECT wait_until FROM hub.session WHERE id = %s", session) == [(order.wait_until,)]
    assert "session" in [frame for _audience, frame, _data, _wg in effects.frames]


def test_a_new_order_for_the_same_subscription_is_no_new_placement(keys: Keys) -> None:
    """A session that gets a new order for the subscription it is on (a wait that ended, a change of the wait) was
    placed there before: `placed_at` keeps the time of its first placement. No count reads that time
    (`agent_hub.models.assigned`)."""
    writer = keys.bill.scene.writer.id
    first, second = _measured(keys, writer, 20), _measured(keys, writer, 25)  # 80 and 75 free
    session, order = _placed(keys)
    assert order == Order("subscription", SHARED, first)
    placed = _placed_at(keys, session)
    _wait(keys, 60)
    for record in (first, second):
        keys.execute("UPDATE hub.subscription_quota SET fetched_at = %s WHERE credential_id = %s", _now(keys), record)
    # the session gets a new order for the same subscription
    _wait(keys, 60)
    assert _decide(keys, session, _now(keys), applied=True) == order
    assert (_current(keys, session)[0], _placed_at(keys, session)) == (2, placed)
    # once it has ended the next start does not count it
    keys.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", session)
    other = _session(keys)
    assert _decide(keys, other, _now(keys), applied=True) == Order("subscription", SHARED, first)
    assert _candidates(keys, other)[first]["placements"] == 0
    keys.execute("UPDATE hub.session SET state = 'working' WHERE id = %s", session)
    # a session that moves to another subscription is placed there now
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", first)
    assert _decide(keys, session, _now(keys), applied=True) == Order("subscription", SHARED, second)
    assert _placed_at(keys, session) == _now(keys)


# --- the runner's own check refused the order ---


def test_the_hub_decides_again_without_the_access_a_runner_refused(keys: Keys, published: MemoryPublisher) -> None:
    writer = keys.bill.scene.writer.id
    first, second = _measured(keys, writer, 20), _measured(keys, writer, 25)  # 80 and 75 free
    session, order = _placed(keys)
    assert order == Order("subscription", SHARED, first)
    published.clear()
    assert _refuse(keys, session, "sealed_use") == ("ok", None)
    until = _now(keys) + timedelta(seconds=300)
    assert _refusals(keys, first) == [("sealed_use", keys.device.id, until, "1")]
    # the new order is made at once, without the refused subscription, and announced to the device
    assert _current(keys, session)[:7] == (
        2,
        "subscription",
        SHARED,
        second,
        None,
        # the order names what the session ran on and why it leaves it (ADR-818 section 6)
        {"trigger": "refusal", "reason": None, "former": {"access": "operator", "why": "unusable", "until": None}},
        True,
    )
    assert _candidates(keys, session)[first]["reason"] == "runner_refused"
    assert _reconciled(published) == [keys.device.id]
    # the refusal holds for every session on that device, and for no other device: it is nobody else's state
    assert _placed(keys)[1] == Order("subscription", SHARED, second)
    assert _placed(keys, keys.issuer)[1] == Order("subscription", SHARED, first)
    with keys.hub.pool.connection() as connection:
        assert limits.of(connection, first, _now(keys)) is None
        assert limits.refused(connection, first, UUID(keys.device.id), _now(keys)) == until
        assert limits.refused(connection, first, UUID(keys.issuer.id), _now(keys)) is None
    # a refusal of an order the hub replaced meanwhile is kept, and moves nobody who is not on that access
    published.clear()
    assert _refuse(keys, session, "token_expired") == ("ok", None)
    assert [row[0] for row in _refusals(keys, first)] == ["sealed_use", "token_expired"]
    assert _current(keys, session)[0] == 2
    assert _reconciled(published) == []
    # the refusal ends by its time: the subscription is a choice on that device again, nothing was deleted
    _wait(keys, 301)
    again, order = _placed(keys)
    assert order == Order("subscription", SHARED, first)
    assert len(_refusals(keys, first)) == 2
    # a new version of the record (a new login) ends a refusal at once
    assert _refuse(keys, again, "record_invalid") == ("ok", None)
    assert _current(keys, again)[3] == second
    keys.execute("UPDATE hub.credential SET version = 2 WHERE id = %s", first)
    assert _placed(keys)[1] == Order("subscription", SHARED, first)


def test_a_refused_own_record_and_a_refused_dfx_access(keys: Keys) -> None:
    writer = keys.bill.scene.writer.id
    device = keys.bill.platform(keys.device)
    _record(keys, writer, "claude_subscription")
    _record(keys, writer, "anthropic_api_key")
    _settings(keys, "auto", own_to_dfx=True)
    session, order = _placed(keys, device)
    assert order == Order("subscription", "own")
    # the own subscription does not open on the device: the own API key follows
    assert _refuse(keys, session, "unreadable") == ("ok", None)
    assert [row[0] for row in _refusals(keys, limits.own_key(writer))] == ["unreadable"]
    assert _current(keys, session)[:3] == (2, "api_key", "own")
    # the API key neither: nothing of the session's provider family is left. Its first order bound it to the Claude
    # family (ADR-791, ADR-818 section 11), so DFX access, which the owner's setting allows, is not its next access:
    # it waits for the first refusal's end
    assert _refuse(keys, session, "missing", seq=2) == ("ok", None)
    assert [row[0] for row in _refusals(keys, limits.own_api_key(writer))] == ["missing"]
    current = _current(keys, session)
    former = {"access": "api_key", "why": "unusable", "until": None}
    cause = {"trigger": "refusal", "reason": access.UNAVAILABLE, "former": former}
    assert (current[0], current[1], current[5]) == (3, None, cause)
    assert current[4] is not None
    # an order without an access names nothing to refuse: the refusal is taken, no limit is made
    limits_before = keys.rows("SELECT count(*) FROM hub.access_limit")
    assert _refuse(keys, session, "order_invalid", seq=3) == ("ok", None)
    assert keys.rows("SELECT count(*) FROM hub.access_limit") == limits_before
    assert _current(keys, session)[0] == 3
    # a new session of the owner is bound to nothing yet: while the own records are refused on the device, DFX access
    # serves it
    fresh, order = _placed(keys, device)
    assert order == Order("platform")
    # the platform key of the device cannot be read: nothing is left, and the session waits for the first refusal's end
    assert _refuse(keys, fresh, "unreadable") == ("ok", None)
    assert [row[0] for row in _refusals(keys, limits.platform_key(device.id))] == ["unreadable"]
    current = _current(keys, fresh)
    former = {"access": "platform", "why": "unusable", "until": None}
    cause = {"trigger": "refusal", "reason": access.UNAVAILABLE, "former": former}
    assert (current[0], current[1], current[5]) == (2, None, cause)
    assert current[4] is not None
    # the per-device DFX key of an org device
    _kind(keys, keys.issuer, "org")
    _settings(keys, "platform")
    keys.execute(
        "INSERT INTO hub.session_access (session_id, seq, kind, cause, applied, decided_at)"
        " VALUES (%s, 1, 'platform', '{}', true, %s)",
        other := _session(keys, keys.issuer),
        _now(keys),
    )
    keys.execute(
        "INSERT INTO hub.access_decision (id, session_id, seq, org_id, device_id, trigger, kind, candidates, applied,"
        " decided_at) VALUES (%s, %s, 1, %s, %s, 'start', 'platform', '[]', true, %s)",
        new_id(),
        other,
        keys.org,
        keys.issuer.id,
        _now(keys),
    )
    _obeys(keys, other)
    assert _refuse(keys, other, "missing", device=keys.issuer) == ("ok", None)
    assert [row[0] for row in _refusals(keys, limits.dfx_key(keys.issuer.id))] == ["missing"]
    assert _current(keys, other)[1] is None


def test_only_the_content_of_a_refusal_refuses_it(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    record = _further(keys, keys.bill.scene.writer.id, 20)
    session, _order = _placed(keys)
    # a session the hub does not know, a session of another device, an order the hub never made
    assert _refuse(keys, new_id(), "missing") == ("rejected", "not_found")
    assert _refuse(keys, session, "missing", device=keys.issuer) == ("rejected", "forbidden")
    assert _refuse(keys, session, "missing", seq=2) == ("rejected", "not_found")
    # a body outside the contract
    body = {"session_id": session, "seq": 1}
    for wrong in (
        {**body, "reason": "busy"},
        {**body, "reason": None},
        {**body, "reason": "missing", "seq": 0},
        {**body, "reason": "missing", "at": format_time(_now(keys))},
        {"session_id": session, "reason": "missing"},
        body,
    ):
        assert keys.raw_status("access_refused", wrong, keys.device) == ("rejected", "request_invalid"), wrong
    assert _refusals(keys, record) == []
    assert [row["item_kind"] for row in keys.bill.meter.outbox.rejected_audit()] == ["access_refused"] * 9

    # in a hub process that bound no configuration yet (it placed no session) the refusal is kept and decided as
    # well: the decision after the push binds what it needs
    settings.unbind()
    assert _refuse(keys, session, "missing") == ("ok", None)
    assert [row[0] for row in _refusals(keys, record)] == ["missing"]
    assert _current(keys, session)[:2] == (2, None)  # the only subscription is refused on the device: no access
    assert _log(keys, session)[-1][1] == "refusal"

    # an error of the hub itself fails the push: the item is not acknowledged, the runner sends it again
    def broken(*_args: object, **_options: object) -> bool:
        raise RuntimeError("the hub's own state")

    monkeypatch.setattr(limits, "refuse", broken)
    failed = keys.bill.meter.push("access_refused", {**body, "reason": "missing"}, keys.device)
    assert failed.status_code == 503
    monkeypatch.undo()
    assert [row[0] for row in _refusals(keys, record)] == ["missing"]


UNSERVED, SERVED = "claude-opus-5-6", "claude-opus-5-5"
"""Two models of one family the hub's catalog serves on every kind: the runner of the device lacks the first in its
catalog (an older runner during a mixed release) and serves the second."""


def _bound(keys: Keys, model: str, device: Actor | None = None) -> str:
    """A session on `device` bound to `model` of the first program's family, decided now; its runner obeys."""
    session = _session(keys, device, model_id=model, bound_family="claude", bound_model_id=model)
    assert _decide(keys, session, _now(keys), applied=True) is not None
    return session


def _again(keys: Keys, session: str) -> tuple[Any, ...]:
    """Decide again for `session` as the periodic job does; its current order afterwards."""
    assert _decide(keys, session, _now(keys), trigger=access.TIMER, again=True, after_answer=True) is not None
    return _current(keys, session)


def test_a_refusal_of_the_model_bars_the_access_for_the_refused_session_alone(keys: Keys) -> None:
    """Second review of #2229, L1: the runner of a device whose catalog lacks the model of one session refuses its
    order (`model_not_served`). That is a fact of the model on that device, not of the organization's credential: the
    refused session leaves the access - nothing else serves it, so it gets an order without an access, which its
    runner ends visibly with `model_access_unavailable` (`agent_runner.model.ordered.attempt`) -, while another session
    bound to another model on the same access and device keeps it, a new session is placed on it, and the periodic
    job finds nothing to decide. A refusal for any other reason still holds for every session on the device, as
    before."""
    only = _measured(keys, keys.bill.scene.writer.id, 20)
    refused, kept = _bound(keys, UNSERVED), _bound(keys, SERVED)
    assert _current(keys, refused)[1:4] == _current(keys, kept)[1:4] == ("subscription", SHARED, only)
    assert _refuse(keys, refused, "model_not_served") == ("ok", None)
    until = _now(keys) + timedelta(seconds=300)
    assert _refusals(keys, only) == [("model_not_served", keys.device.id, until, "1")]
    # the refused session left the access at once: its only subscription is refused for it, so it has no access
    assert _current(keys, refused)[:2] == (2, None)
    assert _candidates(keys, refused)[only]["reason"] == "runner_refused"
    # the other session keeps its order, decided again, and a new session is placed on the same access
    assert _again(keys, kept)[:4] == (1, "subscription", SHARED, only)
    assert _placed(keys)[1] == Order("subscription", SHARED, only)
    device = UUID(keys.device.id)
    with keys.hub.pool.connection() as connection:
        assert limits.refused(connection, only, device, _now(keys), UUID(refused)) == until
        assert limits.refused(connection, only, device, _now(keys), UUID(kept)) is None
        assert limits.marks(connection, [only], _now(keys), model=SERVED, device=device, session=UUID(kept)) == {}
        assert limits.undecided(connection, _now(keys)) == []
    # the organization's subscription refused for a reason of the record: every session on the device leaves it
    assert _refuse(keys, kept, "unreadable") == ("ok", None)
    assert _current(keys, kept)[:2] == (2, None)
    assert _placed(keys)[1].kind is None


def test_a_refusal_of_the_model_keeps_the_owners_own_record_for_the_other_sessions(keys: Keys) -> None:
    """The same on the owner's own subscription of a platform device - the order a session in the relay form carries,
    whose refusal the runner reports from the session's device as on the direct path (the runner's own check runs
    before it chooses the relay form, `agent_runner.model.ordered.provide`; runner test in
    `tests/platform/runner/model/test_relay.py`); the hub takes both through the same handler. The refused session
    leaves the record on that device, the session bound to a served model keeps it, and so does a new one."""
    writer = keys.bill.scene.writer.id
    device = keys.bill.platform(keys.device)
    _record(keys, writer, "claude_subscription")
    refused, kept = _bound(keys, UNSERVED, device), _bound(keys, SERVED, device)
    assert _current(keys, refused)[1:3] == _current(keys, kept)[1:3] == ("subscription", "own")
    assert _refuse(keys, refused, "model_not_served", device=device) == ("ok", None)
    own = limits.own_key(writer)
    until = _now(keys) + timedelta(seconds=300)
    assert _refusals(keys, own) == [("model_not_served", device.id, until, None)]
    assert _current(keys, refused)[:2] == (2, None)
    assert _again(keys, kept)[:3] == (1, "subscription", "own")
    assert _placed(keys, device)[1] == Order("subscription", "own")
    with keys.hub.pool.connection() as connection:
        assert limits.refused(connection, own, UUID(device.id), _now(keys), UUID(refused)) == until
        assert limits.refused(connection, own, UUID(device.id), _now(keys), UUID(kept)) is None
        assert limits.undecided(connection, _now(keys)) == []


def test_a_refusal_of_the_model_makes_a_child_wait_and_keeps_its_parents_order(keys: Keys) -> None:
    """Second review of #2348, C2: a child whose model the runner of its device does not serve refuses its only
    subscription (`model_not_served`). The hub decides again for the child alone and answers with the order of a child
    (`access.order_of`): no access, a wait and `model_quota_exhausted`, not `model_access_unavailable`. Its parent,
    bound to a served model on the same subscription and device, keeps its order, decided again."""
    only = _measured(keys, keys.bill.scene.writer.id, 20)
    parent = _bound(keys, SERVED)
    child = _child(keys, parent, model_id=UNSERVED, bound_family="claude", bound_model_id=UNSERVED)
    assert _decide(keys, child, _now(keys), applied=True) is not None
    assert _current(keys, child)[1:4] == _current(keys, parent)[1:4] == ("subscription", SHARED, only)
    assert _refuse(keys, child, "model_not_served") == ("ok", None)
    until = _now(keys) + timedelta(seconds=300)
    # the child has no access and waits for the next try of its only subscription, spread by its own offset
    current = _current(keys, child)
    assert current[:2] == (2, None)
    assert _now(keys) < parse_time(current[4]["until"]) <= _now(keys) + limits.PROBE + access.SPREAD
    assert (current[5]["trigger"], current[5]["reason"]) == ("refusal", access.QUOTA)
    # the parent keeps its order, decided again: the refusal holds for the child alone
    assert _again(keys, parent)[:4] == (1, "subscription", SHARED, only)
    device = UUID(keys.device.id)
    with keys.hub.pool.connection() as connection:
        assert limits.refused(connection, only, device, _now(keys), UUID(child)) == until
        assert limits.refused(connection, only, device, _now(keys), UUID(parent)) is None


# --- the order of a child session ---


def test_the_registration_answers_the_order_of_the_child(keys: Keys) -> None:
    ops = keys.bill.meter.ops
    writer = keys.bill.scene.writer.id
    _record(keys, writer, "claude_subscription")
    parent = _session(keys)
    # a runner without the feature: its parser refuses unknown fields, so the answer names no order; the decision
    # for its child is recorded as not applied
    answer = ops.decide(parent, "subagent.request")[1]
    old = answer["child_session_id"]
    assert answer == {"state": "accepted", "child_session_id": old}
    assert (_current(keys, old)[1:4], _current(keys, old)[6]) == (("subscription", "own", None), False)
    # a runner that obeys: the order of the child comes with the answer, and it counts
    _obeys(keys, parent)
    answer = ops.decide(parent, "subagent.request")[1]
    child = answer["child_session_id"]
    order = {
        "seq": 1,
        "kind": "subscription",
        "source": "own",
        "wait": None,
        "cause": {"trigger": "child", "reason": None},
    }
    # ... with the model that order was decided for: neither the request, the task nor the owner names one here
    assert answer == {"state": "accepted", "child_session_id": child, "child_access": order, "child_model": NO_MODEL}
    assert _current(keys, child)[6] is True
    assert keys.rows("SELECT requested_model FROM hub.session WHERE id = %s", child) == [(None,)]
    assert _listed(keys, keys.device)[child] == order
    # room for the parent's VM and every further child, since a child without room is denied (`_listed` reports the
    # scene's default capacity again, so it is set after it)
    memory = 16 * placement.CHILD_MIB
    room = {**CAPACITY, "vm_memory_budget_mib": memory, "memory_free_mib": memory}
    keys.bill.meter.desk.set_capacity(keys.device, room)
    # the registration again answers the same order
    body = ops.request(parent, "subagent.request")
    first = ops.register(body)
    replayed = ops.register(body)
    assert replayed.json() == {**first.json(), "replayed": True}
    assert replayed.json()["child_access"]["kind"] == "subscription"
    # the model the subagent asked for decides the access: no access of the owner's serves a DFX model here
    body = {**ops.request(parent, "subagent.request"), "child_model": DEEPSEEK}
    answer = ops.register(body).json()
    asked = answer["child_session_id"]
    assert keys.rows("SELECT requested_model FROM hub.session WHERE id = %s", asked) == [(DEEPSEEK,)]
    assert answer["child_access"] == {
        "seq": 1,
        "kind": None,
        "wait": None,
        "cause": {"trigger": "child", "reason": access.UNAVAILABLE},
    }
    # ... and a model the own subscription serves runs there, as a required model
    answer = ops.register({**ops.request(parent, "subagent.request"), "child_model": OPUS}).json()
    assert answer["child_access"]["source"] == "own"
    with keys.hub.pool.connection() as connection:
        facts = access.facts_of(connection, answer["child_session_id"], _now(keys), keys.hub.config.platform_root_key)
    assert facts is not None
    assert (facts.model, facts.required, facts.obeys) == (OPUS, True, True)
    # an operation that creates no child names no order, and a denied one neither
    assert "child_access" not in ops.decide(parent)[1]
    # before the configuration is bound the hub made no decision: the answer says so with null
    settings.unbind()
    answer = ops.decide(parent, "subagent.request")[1]
    assert answer == {
        "state": "accepted",
        "child_session_id": answer["child_session_id"],
        "child_access": None,
        "child_model": NO_MODEL,
    }


def test_the_registration_names_the_size_of_the_childs_vm_only_to_a_runner_that_reads_it(keys: Keys) -> None:
    """Review 2 of #1085 (ADR-1085): the hub names the size of a new VM of every session it causes. A child starts
    before the next device state lists it with its `vm_cpus`, so the registration answer names it as `child_vm_cpus`
    (the workgroup's `session_vm_cpus`) - only to a runner that announced `vm.cpus`, whose parser takes the field."""
    ops = keys.bill.meter.ops
    parent = _session(keys)
    answer = ops.decide(parent, "subagent.request")[1]
    assert "child_vm_cpus" not in answer  # an older runner refuses unknown fields of this answer
    keys.execute(
        "UPDATE hub.device SET features = %s WHERE id = (SELECT device_id FROM hub.session WHERE id = %s)",
        [VM_CPUS],
        parent,
    )
    keys.execute(
        "UPDATE hub.wg SET session_vm_cpus = 8 WHERE id = (SELECT wg_id FROM hub.session WHERE id = %s)", parent
    )
    answer = ops.decide(parent, "subagent.request")[1]
    assert answer["child_vm_cpus"] == 8
    assert keys.rows("SELECT wg_id FROM hub.session WHERE id = %s", answer["child_session_id"]) == keys.rows(
        "SELECT wg_id FROM hub.session WHERE id = %s", parent
    )
    # the registration again answers the same size; an operation that creates no child names none
    body = ops.request(parent, "subagent.request")
    first = ops.register(body)
    assert ops.register(body).json() == {**first.json(), "replayed": True}
    assert first.json()["child_vm_cpus"] == 8
    assert "child_vm_cpus" not in ops.decide(parent)[1]


def test_the_registration_names_the_childs_vm_only_to_a_runner_that_reads_it(keys: Keys) -> None:
    """Rule E-110: a child starts before the next device state lists it, so the answer names its VM as `child_vm` in the
    form of `sessions[].vm` - only to a runner that announced `vm.named`, whose parser takes the field."""
    ops = keys.bill.meter.ops
    parent = _session(keys)
    assert "child_vm" not in ops.decide(parent, "subagent.request")[1]
    keys.execute(
        "UPDATE hub.device SET features = %s WHERE id = (SELECT device_id FROM hub.session WHERE id = %s)",
        [VM_NAMED],
        parent,
    )
    body = ops.request(parent, "subagent.request")
    answer = ops.register(body).json()
    [(named,)] = keys.rows("SELECT named_vm_id FROM hub.session WHERE id = %s", answer["child_session_id"])
    assert named is not None
    assert answer["child_vm"]["id"] == named
    assert ops.register(body).json() == {**answer, "replayed": True}
    assert "child_vm" not in ops.decide(parent)[1]
    # a VM of another device or workgroup, and a deleted one, is no order
    keys.execute(
        "INSERT INTO hub.vm (id, device_id, wg_id, state, golden_version, cpus, memory_mib, disk_gib, created_at,"
        " state_at) SELECT %s, s.device_id, s.wg_id, 'running', 'golden-1', 4, 8192, 20, s.created_at, s.created_at"
        " FROM hub.session s WHERE s.id = %s",
        named,
        answer["child_session_id"],
    )
    assert ops.register(body).json()["child_vm"] == {"id": named, "create": None}
    for change in ("device_id = gen_random_uuid()", "wg_id = gen_random_uuid()", "state = 'deleted'"):
        [(device, wg, state)] = keys.rows("SELECT device_id, wg_id, state FROM hub.vm WHERE id = %s", named)
        keys.execute(f"UPDATE hub.vm SET {change} WHERE id = %s", named)
        assert ops.register(body).json()["child_vm"] is None, change
        keys.execute("UPDATE hub.vm SET device_id = %s, wg_id = %s, state = %s WHERE id = %s", device, wg, state, named)


NO_MODEL = {"model_id": None, "required": False}
"""`child_model` of a registration answer when neither the request, the task nor the owner names a model."""


def test_the_registration_answers_the_model_the_childs_order_was_decided_for(keys: Keys) -> None:
    """ADR-641 section 2: a child that names no model runs the task's model as a required model. The hub decides its
    access for COALESCE(the request's model, the task's, the owner's default) - the first two required - and names
    exactly that with the order (`child_model` next to `child_access`), so the child's runner starts it on it."""
    ops = keys.bill.meter.ops
    _record(keys, keys.bill.scene.writer.id, "claude_subscription")
    parent = _session(keys)
    _obeys(keys, parent)
    # the parent's runner runs a task's model: its child may start with it there (ADR-641 section 2 as amended)
    _features(keys, parent, MODEL_ACCESS_ORDER, TASK_MODEL)

    def answered(**more: Any) -> tuple[Any, Any]:
        """`child_model` of the answer, and the model and its flag the decision of that child read."""
        answer = ops.register({**ops.request(parent, "subagent.request"), **more}).json()
        child = answer["child_session_id"]
        root_key = keys.hub.config.platform_root_key
        with keys.hub.pool.connection() as connection:
            facts = access.facts_of(connection, child, _now(keys), root_key)
            assert facts is not None
            assert access.model_of(connection, child) == answer["child_model"]
        return answer["child_model"], (facts.model, facts.required)

    # nothing names a model
    assert answered() == (NO_MODEL, (None, False))
    # the owner's default: a preference for the decision - which binds the child to it with its order (ADR-791,
    # ADR-818 section 11), so the answer names it as the model the child runs for its lifetime
    _settings(keys, "auto", FABLE)
    assert answered() == ({"model_id": FABLE, "required": True}, (FABLE, True))
    # the task's model: required, also for a child that names none - before the owner's default
    _task(keys, parent, model_id=OPUS)
    assert answered() == ({"model_id": OPUS, "required": True}, (OPUS, True))
    # the model the request asked for: required, before the task's
    assert answered(child_model=DEEPSEEK) == ({"model_id": DEEPSEEK, "required": True}, (DEEPSEEK, True))
    # a runner without the feature gets neither field: its parser refuses unknown fields
    _features(keys, parent, TASK_MODEL)
    assert set(ops.decide(parent, "subagent.request")[1]) == {"state", "child_session_id"}


def _features(keys: Keys, session: str, *features: str) -> None:
    """The runner of the session's device announced exactly `features`."""
    keys.execute(
        "UPDATE hub.device SET features = %s WHERE id = (SELECT device_id FROM hub.session WHERE id = %s)",
        list(features),
        session,
    )
