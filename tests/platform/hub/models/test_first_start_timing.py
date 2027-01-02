"""U-HUB-models (timing, ADR-1191): the first start of a child on another device than its parent's, beside an idle and
beside a filled queue of `hub.access_pending`, and under a convoy at the lock of the audit chain. The registration
decides it in its own transaction (#4724), so the child has its order once the answer is there."""

from __future__ import annotations

import contextlib
import logging
import threading
import time
from collections.abc import Iterator
from uuid import UUID

import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.device.features import CAPACITY_MOVE, MODEL_ACCESS_ORDER
from agent_hub.http import timing
from agent_hub.models import access, limits, pending
from agent_hub.models.occasions import SUBSCRIPTION
from agent_hub.scheduler import settings
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.sessions.effects import Effects
from tests.platform.hub import scheduler_hold, statement_budget
from tests.platform.hub.conftest import HubDatabase, real_decisions
from tests.platform.hub.models.candidate_support import owners, seed
from tests.platform.hub.models.pending_support import open_count
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import FABLE, _settings
from tests.platform.hub.models.test_access_candidate_rows_timing import HUB_LINE, ROOM, SEEDED, _build
from tests.platform.hub.models.test_occasions import _mark
from tests.platform.hub.models.test_pinned import _desk, _obeying
from tests.platform.hub.models.test_program_limits_timing import clone
from tests.platform.hub.models.test_review_child import _features
from tests.platform.hub.operations.test_remote_children import _short
from tests.platform.hub.operations.test_remote_children_timing import _TASK, _v7
from tests.platform.hub.quiet import quiet

CANDIDATES = 200
LIVE = 625
"""Live sessions of the organization on the parent's device, each with an access."""
OBSERVED = 400
"""How many of them wait in the queue for an `observation`; the others for a `reading`."""
TRIES = 20
FILLED_TRIES = 4
MAXIMUM_MS = 500.0
"""The longest answer of `POST /v1/device/operations` (the default of the list of the response times)."""
ONE_SECONDS = 1.0
"""What a row may wait beside the piece before it: the start of the drain, the decision that ends the piece, its own."""
CONVOY, HOLD_SECONDS = 8, 0.005
"""Other writers at the lock of the audit chain and how long each holds it: on 2026-12-31 production showed 7 and 10
connections waiting for that lock. They hold it briefly here, so that the wait of the registration for all of them stays
under the budget of a statement; what holders of 0.1 s cost it stands in the inventory of #4724."""
HELD_SECONDS = 10.0
"""The longest hold of a task row by another transaction, far over the maximum of the endpoint."""
_LIVE = {
    "id": _v7("'live' || i"),
    "task_id": _v7("'task' || i"),
    "created_at": "t.created_at - i * interval '1 second'",
}


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


@pytest.fixture
def parent(keys: Keys, migrated_db: HubDatabase) -> str:
    """A working parent on a device short of room, another device with room, and the live sessions of the queue."""
    with statement_budget.fixture_setup("parent"):
        desk, ops = _desk(keys), keys.bill.meter.ops
        _settings(keys, "subscription")
        seed(keys, owners(keys, 10), CANDIDATES)
        _obeying(keys, CAPACITY_MOVE)
        _features(keys, keys.issuer, MODEL_ACCESS_ORDER, CAPACITY_MOVE)
        assert _build(keys) >= 1
        desk.offline(keys.issuer)
        desk.online(keys.device, ROOM)
        task, session = desk.started()
        desk.walk(session, "vm_assigning", "prompt_delivering", "working")
        keys.bill.scene.sessions[session] = (task, desk.wg)
        desk.online(keys.issuer, ROOM)
        _short(ops, keys.device)
        with keys.hub.pool.connection() as connection, connection.transaction():
            clone(connection, "task", task, LIVE, _TASK)
            clone(connection, "session", session, LIVE, _LIVE)
            columns = [
                str(row[0])
                for row in connection.execute(
                    "SELECT column_name FROM information_schema.columns WHERE table_schema = 'hub'"
                    " AND table_name = 'session_access' AND column_name <> 'session_id'"
                ).fetchall()
            ]
            connection.execute(
                f"INSERT INTO hub.session_access (session_id, {', '.join(columns)})"
                f" SELECT s.id, {', '.join('a.' + column for column in columns)}"
                " FROM hub.session_access a, hub.session s WHERE a.session_id = %s AND s.id <> a.session_id",
                (session,),
            )
            connection.execute("ANALYZE")
        quiet(migrated_db, *SEEDED, "hub.session", "hub.task", "hub.session_access")
    return str(session)


def _fill(keys: Keys, parent: str) -> None:
    """The queue as a push of the devices leaves it, handed to the worker after the commit."""
    live = [UUID(str(row[0])) for row in keys.rows("SELECT session_id FROM hub.session_access ORDER BY 1")]
    live = [found for found in live if str(found) != parent][:LIVE]
    effects = Effects()
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.sessions(connection, effects, live[:OBSERVED], access.OBSERVATION, keys.hub.clock())
        pending.sessions(connection, effects, live[OBSERVED:], access.READING, keys.hub.clock())
    effects.flush()


def _registered(keys: Keys, parent: str, caplog: pytest.LogCaptureFixture) -> float:
    """The hub's ms of the registration of a child on the other device; its order stands with the answer."""
    ops = keys.bill.meter.ops
    scheduler_signals.wait()
    caplog.clear()
    body = {**ops.request(parent, "subagent.request"), "child_model": FABLE}
    with scheduler_hold.held():
        response = ops.register(body)
        assert response.status_code == 200, response.text
        answer = response.json()
        assert answer.get("child_elsewhere") is True, answer
        assert answer["child_access"]["kind"] == "subscription", answer
        found = keys.rows("SELECT kind FROM hub.session_access WHERE session_id = %s", answer["child_session_id"])
        assert found == [("subscription",)]
    [line] = [line for record in caplog.records if (line := HUB_LINE.search(record.getMessage())) is not None]
    return float(line.group(3))


@pytest.mark.timing
@pytest.mark.timeout(3600)
def test_the_first_start_of_a_child_elsewhere_beside_a_filled_queue(
    keys: Keys, parent: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Every registration stays within the maximum of its endpoint and decides the child, also while the queue's worker
    works through hundreds of open rows and holds the locks in turns with it."""
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    idle = [_registered(keys, parent, caplog) for _ in range(TRIES)]
    filled: list[float] = []
    left: list[int] = []
    for _ in range(FILLED_TRIES):
        with real_decisions(keys.hub):
            _fill(keys, parent)
            time.sleep(0.2)
            filled.append(_registered(keys, parent, caplog))
            left.append(open_count(keys))
    print(f"\nregistration of a child elsewhere, hub ms: idle queue {idle}, filled queue {filled}; open rows {left}")
    assert max([*idle, *filled]) <= MAXIMUM_MS
    assert min(left) > 0, "the queue was empty before the order stood, so nothing was measured beside it"
    assert keys.rows("SELECT count(*) FROM hub.access_pending WHERE trigger = 'child'") == [(0,)]


def _stored_again(
    keys: Keys, parent: str, caplog: pytest.LogCaptureFixture, *, own: bool = False
) -> tuple[float, float, float]:
    """A further subscription of the owner of all live sessions is stored again (`own`: the own login), which changes
    none of them, and a report on a session of another person stands behind it: the seconds until the report's row and
    until the subscription's row were closed, and the hub's ms of a child's registration made between the two."""
    [(owner,)] = keys.rows("SELECT owner_id::text FROM hub.session WHERE id = %s", parent)
    [(record,)] = keys.rows(
        "SELECT c.id::text FROM hub.credential c WHERE c.kind = %s AND NOT c.is_primary AND NOT EXISTS"
        " (SELECT 1 FROM hub.session_access a WHERE a.key = c.id::text) ORDER BY c.id LIMIT 1",
        SUBSCRIPTION,
    )
    [(behind,)] = keys.rows("SELECT id::text FROM hub.session WHERE id <> %s ORDER BY id LIMIT 1", parent)
    keys.execute("UPDATE hub.session SET owner_id = %s WHERE id = %s", keys.bill.scene.reader.id, behind)

    def closed(occasion: str) -> float:
        while keys.rows("SELECT 1 FROM hub.access_pending WHERE occasion = %s AND decided_at IS NULL", occasion):
            time.sleep(0.01)
        return time.perf_counter() - begun

    effects = Effects()
    with keys.hub.pool.connection() as connection, connection.transaction():
        named = None if own else UUID(record)
        pending.credential(connection, effects, UUID(owner), SUBSCRIPTION, keys.hub.clock(), record=named)
        pending.sessions(connection, effects, [UUID(behind)], access.READING, keys.hub.clock())
    with real_decisions(keys.hub):
        begun = time.perf_counter()
        effects.flush()
        delay = closed(pending.SESSION)
        registered = _registered(keys, parent, caplog)
        whole = closed(pending.CREDENTIAL)
    return delay, whole, registered


@pytest.mark.timing
@pytest.mark.timeout(3600)
@pytest.mark.parametrize("own", [False, True], ids=["a further subscription", "the own login"])
@pytest.mark.parametrize("busy", [False, True], ids=["alone", "behind other writers"])
def test_a_subscription_stored_again_delays_a_row_behind_it_by_one_piece(  # noqa: PLR0917 - fixtures and the case
    keys: Keys, parent: str, migrated_db: HubDatabase, caplog: pytest.LogCaptureFixture, busy: bool, own: bool
) -> None:
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    with _convoy(migrated_db) if busy else contextlib.nullcontext():
        delay, whole, registered = _stored_again(keys, parent, caplog, own=own)
    print(
        f"\nstored again, busy={busy} own={own}: row behind {delay:.2f} s, whole row {whole:.2f} s,"
        f" child {registered} ms"
    )
    assert delay <= pending.PIECE_SECONDS + ONE_SECONDS
    assert registered <= MAXIMUM_MS
    stored = [access.RELEASE, access.STORED]
    assert keys.rows("SELECT count(*) FROM hub.access_decision WHERE trigger = ANY(%s)", stored) == [(0,)]


@contextlib.contextmanager
def _held_task(database: HubDatabase, session: str) -> Iterator[threading.Event]:
    """Another transaction holds the task row of `session` until the end of the block, at most `HELD_SECONDS`, so that
    a registration that waits for it is measured and does not stand for ever; set once it is free."""
    taken, ended, free = threading.Event(), threading.Event(), threading.Event()

    def holder() -> None:
        with database.admin() as connection:
            with connection.transaction():
                connection.execute(
                    "SELECT 1 FROM hub.task WHERE id = (SELECT task_id FROM hub.session WHERE id = %s) FOR UPDATE",
                    (session,),
                )
                taken.set()
                ended.wait(HELD_SECONDS)
            free.set()

    thread = threading.Thread(target=holder)
    thread.start()
    try:
        assert taken.wait(10)
        yield free
    finally:
        ended.set()
        thread.join()


@pytest.mark.timing
@pytest.mark.timeout(3600)
@pytest.mark.parametrize("busy", [False, True], ids=["alone", "behind other writers"])
def test_a_login_that_ends_a_block_holds_no_registration_up(
    keys: Keys, parent: str, migrated_db: HubDatabase, caplog: pytest.LogCaptureFixture, busy: bool
) -> None:
    """#5159: the owner of hundreds of live sessions stores the own login again, which really ends a block, while
    another transaction holds the task row of one of these sessions. A child registered meanwhile answers within the
    maximum of the endpoint, and the worker ends the block, both before that row is free."""
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    [(owner,)] = keys.rows("SELECT owner_id::text FROM hub.session WHERE id = %s", parent)
    [(other,)] = keys.rows("SELECT id::text FROM hub.session WHERE id <> %s ORDER BY id LIMIT 1", parent)
    registered, ends = list[float](), list[float]()
    with _convoy(migrated_db) if busy else contextlib.nullcontext():
        for _ in range(FILLED_TRIES):
            _mark(keys, limits.own_key(owner), "blocked", parent)
            effects = Effects()
            with keys.hub.pool.connection() as connection, connection.transaction():
                pending.credential(connection, effects, UUID(owner), SUBSCRIPTION, keys.hub.clock())
            with _held_task(migrated_db, other) as free, real_decisions(keys.hub):
                begun = time.perf_counter()
                effects.flush()
                registered.append(_registered(keys, parent, caplog))
                while keys.rows("SELECT 1 FROM hub.access_limit WHERE kind = 'blocked' AND ended_at IS NULL"):
                    assert not free.is_set(), f"the block holds on: {registered}"
                    time.sleep(0.01)
                ends.append(round(time.perf_counter() - begun, 2))
                assert not free.is_set(), registered
    print(f"\na login that ends a block, busy={busy}: child registered meanwhile, ms: {registered}; ended s: {ends}")
    assert max(registered) <= MAXIMUM_MS


@contextlib.contextmanager
def _convoy(database: HubDatabase) -> Iterator[None]:
    """`CONVOY` other writers that take the lock of the audit chain in turns and hold it for `HOLD_SECONDS` each."""
    ended = threading.Event()

    def writer() -> None:
        with database.admin() as connection:
            while not ended.is_set():
                with connection.transaction():
                    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
                    time.sleep(HOLD_SECONDS)

    writers = [threading.Thread(target=writer) for _ in range(CONVOY)]
    for thread in writers:
        thread.start()
    try:
        time.sleep(CONVOY * HOLD_SECONDS)
        yield
    finally:
        ended.set()
        for thread in writers:
            thread.join()


@pytest.mark.timing
@pytest.mark.timeout(3600)
def test_a_child_elsewhere_behind_other_writers_stays_within_the_maximum(
    keys: Keys, parent: str, migrated_db: HubDatabase, caplog: pytest.LogCaptureFixture
) -> None:
    """Under a convoy at the lock of the audit chain the registration stands in its line once, as every registration
    does: the child's decision, frame and derivation come under the lock it holds then."""
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    with _convoy(migrated_db):
        found = [_registered(keys, parent, caplog) for _ in range(FILLED_TRIES)]
    print(f"\nregistration of a child elsewhere behind {CONVOY} writers of {HOLD_SECONDS} s, hub ms: {found}")
    assert max(found) <= MAXIMUM_MS
