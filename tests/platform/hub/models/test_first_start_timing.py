"""U-HUB-models (timing, ADR-1191): the first start of a child on another device than its parent's, beside an idle and
beside a filled queue of `hub.access_pending`."""

from __future__ import annotations

import logging
import time
from collections.abc import Iterator
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.device.features import CAPACITY_MOVE, MODEL_ACCESS_ORDER
from agent_hub.http import timing
from agent_hub.models import access, pending
from agent_hub.operations import children
from agent_hub.scheduler import settings
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.sessions import child_retry
from agent_hub.sessions.effects import Effects
from tests.platform.hub import scheduler_hold, statement_budget
from tests.platform.hub.conftest import HubDatabase, real_decisions
from tests.platform.hub.models.candidate_support import owners, seed
from tests.platform.hub.models.pending_support import open_count
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import FABLE, _settings
from tests.platform.hub.models.test_access_candidate_rows_timing import HUB_LINE, ROOM, SEEDED, _build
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


def _former_drain(context: Any, *, older_than: float | None = None) -> int:
    """The drain as it was before #4724: a batch at a time, every session decided under the locks."""
    assert older_than is None
    settings.bind(context.config)
    verified, total = access.platform_once(context.config.platform_root_key), 0
    with context.pool.connection() as connection:
        while True:
            with connection.transaction():
                rows = pending.open_rows(connection, None, context.clock())
            for row in rows:
                now = max(row.requested_at, context.clock() - timedelta(seconds=pending.GRACE_SECONDS))
                with connection.transaction():
                    found = pending.asked(connection, row, now, context.config, verified)
                for session in found:
                    effects, notices = Effects(), list[Any]()
                    with connection.transaction():
                        access.decide_again(
                            connection,
                            [session],
                            now,
                            trigger=row.trigger,
                            effects=effects,
                            notices=notices,
                            verified=verified,
                            after_answer=True,
                        )
                    effects.flush()
                with connection.transaction():
                    connection.execute(pending._DECIDED, (context.clock(), row.pos))
            total += len(rows)
            if len(rows) < pending.BATCH:
                return total


def _queued(monkeypatch: pytest.MonkeyPatch) -> None:
    """The start as it was before #4724: the registration only leaves a row with the trigger `child`, and the queue
    carries it out in its turn. The registration then writes neither the decision nor the frame nor the derivation."""
    monkeypatch.setattr(pending, "drain", _former_drain)

    def left(connection: Any, child: UUID, now: Any, *, trigger: str, effects: Effects) -> None:
        pending.sessions(connection, effects, [child], trigger, now)

    real = access.decide_again

    def decided(connection: Any, sessions: Any, now: Any, **options: Any) -> list[UUID]:
        if options["trigger"] != access.CHILD:
            return real(connection, sessions, now, **options)
        child_retry.begin(connection, sessions[0], now, options["effects"])
        return list(sessions)

    monkeypatch.setattr(children, "access", SimpleNamespace(CHILD=access.CHILD, decide_placed=left))
    monkeypatch.setattr(children, "rows", SimpleNamespace(session_frame=lambda *_args: {}))
    monkeypatch.setattr(children, "refresh_task", lambda *_args: None)
    monkeypatch.setattr(pending, "_OPEN", pending._OPEN.replace(" AND trigger <> 'child'", ""))
    monkeypatch.setattr(access, "decide_again", decided)


def _registered(keys: Keys, parent: str, caplog: pytest.LogCaptureFixture) -> tuple[float, float]:
    """`(hub ms of the registration, seconds from the registration's begin to the child's order)`."""
    ops = keys.bill.meter.ops
    scheduler_signals.wait()
    caplog.clear()
    body = {**ops.request(parent, "subagent.request"), "child_model": FABLE}
    with scheduler_hold.held():
        started = time.perf_counter()
        response = ops.register(body)
        assert response.status_code == 200, response.text
        child = response.json()["child_session_id"]
        assert response.json().get("child_elsewhere") is True, response.json()
        while not (found := keys.rows("SELECT kind FROM hub.session_access WHERE session_id = %s", child)):
            assert time.perf_counter() - started < 600
            time.sleep(0.005)
        until = time.perf_counter() - started
    assert found[0][0] == "subscription", found
    lines = [line for record in caplog.records if (line := HUB_LINE.search(record.getMessage())) is not None]
    assert len(lines) == 1
    slow = [record.getMessage()[:300] for record in caplog.records if record.getMessage().startswith("hub.statement")]
    if slow:
        print(f"\nslow statements: {len(slow)}; first {slow[0]}")
    return float(lines[0].group(3)), until


@pytest.mark.timing
@pytest.mark.timeout(3600)
@pytest.mark.parametrize("variant", ["through the queue", "in the registration"])
def test_the_first_start_of_a_child_elsewhere_beside_a_filled_queue(
    keys: Keys, parent: str, variant: str, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    if variant == "through the queue":
        _queued(monkeypatch)
    idle = [_registered(keys, parent, caplog) for _ in range(TRIES)]
    filled: list[tuple[float, float]] = []
    left: list[int] = []
    drains: list[float] = []
    for _ in range(FILLED_TRIES):
        with real_decisions(keys.hub):
            begun = time.perf_counter()
            _fill(keys, parent)
            time.sleep(0.2)
            filled.append(_registered(keys, parent, caplog))
            left.append(open_count(keys))
        drains.append(time.perf_counter() - begun)
    rows = keys.rows("SELECT count(*) FROM hub.access_pending WHERE trigger = 'child'")[0][0]
    assert rows == (TRIES + FILLED_TRIES if variant == "through the queue" else 0), "another path was measured"
    for name, found in (("idle queue", idle), ("filled queue", filled)):
        print(
            f"\nfirst start, {variant}, {name}: registration hub ms {[ms for ms, _ in found]},"
            f" registration to order ms {[round(until * 1000, 1) for _, until in found]}"
        )
    print(f"\nopen rows once the order stood: {left}; whole drain s {[round(value, 1) for value in drains]}")
    if variant == "in the registration":
        slowest = max(ms for ms, _until in [*idle, *filled])
        assert slowest <= MAXIMUM_MS, f"a registration took {slowest} ms"
        assert min(left) > 0, "the queue was empty before the order stood, so nothing was measured beside it"
