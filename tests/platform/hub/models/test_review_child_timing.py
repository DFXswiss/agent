"""U-HUB-models (timing, rule E-87, ADR-1191 section 6): the calls ADR-1882 changes answer within the maximum each at a
volume like production's.

The changed calls: the registration of a `subagent.request` (H4b with `review_child.decide`, the child's placement on a
device that runs the program, its own combination and its access decision), the registration of an operation of a
review child (bounded by its `review` profile alone, like any review subagent), the device state
(`GET /v1/device/state`: the own combination joined, `review2_models`), the access facts of a session
(`access.SESSION` with the own combination joined) and the outside check of a production-log query
(`loki.service.OUTSIDE`). The volume is the one of `test_program_limits_timing.volume` (sessions of many owners,
most of them ended, a long log of decisions, limits and observations, many stored records) with 20 000 review children
of their own combination and 50 000 production-log queries of other tasks added; it is an estimate of production's: no
production row was read. The device's report that it refused a child and the reschedule sweep are measured on this
volume by `test_review_child_refusal_timing.py`, a file of its own so each fits a run of its own.


The \"before\" figures of ADR-1191 section 6 are taken by this same file on the base branch's source with
`AGENT_HUB_E87_BEFORE=1`: there only the calls the base has run (`AFTER_ONLY` marks the others). CI never sets it.

The bound is judged only by a measuring run (ADR-3753). That the outside check of a log query looks its rows up by key
(`_keyed_lookups`) is judged in every test run as well, over fewer rows
(`test_the_outside_check_of_a_log_query_scans_no_session_and_no_combination`)."""

from __future__ import annotations

import logging
import os
import re
import time
from collections.abc import Callable, Iterator
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.agents.combinations import LOG_PROVIDERS
from agent_hub.device.features import CAPACITY_MOVE, MODEL_ACCESS_ORDER
from agent_hub.http import maximum, timing
from agent_hub.loki import service as loki_service
from agent_hub.models import access
from agent_hub.notifications import signals as notifications
from agent_hub.operations import placement
from agent_hub.scheduler import settings
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase, real_decisions
from tests.platform.hub.contract_checks import contracts_after
from tests.platform.hub.device.support import CAPACITY
from tests.platform.hub.images.occupancy_switch import Switched
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_pinned import CLAUDE_LOGIN, _desk, _obeying, _pooled
from tests.platform.hub.models.test_program_limits import _pinned, _record
from tests.platform.hub.models.test_program_limits_timing import (
    _COMBINATIONS,
    _SESSION,
    _TASK,
    SEEDED,
    _estate,
    _plan,
    clone,
)
from tests.platform.hub.operations.support import CHILD_NEED
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.quiet import quiet

BEFORE = os.environ.get("AGENT_HUB_E87_BEFORE") == "1"
HUB_LINE = re.compile(
    r"hub\.request method=GET route=/v1/device/state kind=plain status=\d+ ms=([0-9.]+) max_ms=[0-9.]+"
    r" budget=(?P<budget>\w+) statements=(\d+) db_ms=([0-9.]+)"
)
"""The hub's line of one request of the device state (`agent_hub.http.timing.RequestClock`); `budget` is `ok` or
`over`."""
BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every call within the maximum, each single one."""
TRIES = 20
CHILDREN = 20_000
LOG_QUERIES = 50_000
RUNTIME = "agent.codex-app-server"
ROOM = {
    **CAPACITY,
    "vm_memory_budget_mib": 128 * CHILD_NEED,
    "memory_free_mib": 128 * CHILD_NEED,
}
"""The capacity of the other device: room for every child the tests place there (`placement.room` books each one)."""

_CHILDREN = """
INSERT INTO hub.session_combination (session_id, agent_program, provider_family, access_kind, model_id, created_at)
SELECT s.id, 'codex-app-server', 'openai', 'subscription', 'gpt-6.3-astra', s.created_at
FROM hub.session s WHERE s.depth = 0 AND s.state = 'stopped' ORDER BY s.id LIMIT %(count)s
"""
_LOG_QUERIES = """
INSERT INTO hub.log_query (operation_id, attempt, org_id, wg_id, task_id, session_id, owner_id, device_id, logql,
  range_start, range_end, row_limit, direction, outcome, entries, started_at, finished_at)
SELECT gen_random_uuid(), 1, s.org_id, s.wg_id, s.task_id, s.id, s.owner_id, s.device_id, '{app="api"}',
  %(now)s - interval '2 hours', %(now)s - interval '1 hour', 100, 'backward', 'ok', 3,
  %(now)s - s.i * interval '1 minute', %(now)s - s.i * interval '1 minute'
FROM (SELECT x.*, row_number() OVER (ORDER BY x.id) AS i FROM hub.session x WHERE x.state = 'stopped'
  ORDER BY x.id DESC LIMIT %(count)s) s
"""


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    """The hub's settings bound, and the work a call leaves for after its answer on the real notification worker
    (`real_decisions`), as in production, not inline in the call as the test hub's default runs it."""
    settings.bind(keys.hub.config)
    with real_decisions(keys.hub):
        yield
    settings.unbind()


def _other_device(keys: Keys, *features: str) -> None:
    """The second program runs on both devices and both take remote children; the other device (`keys.issuer`) is
    online with room: the parent's runner did not announce that it starts a child of another program beside its parent
    (`child.program`, ADR-1882 as amended on 2026-12-29), so the review child goes there, as in
    `test_review_child._main`."""
    desk = _desk(keys)
    keys.execute(
        "UPDATE hub.device SET features = %s WHERE id = %s", [*features, CAPACITY_MOVE, RUNTIME], keys.issuer.id
    )
    desk.online(keys.issuer, ROOM)
    desk.set_capacity(keys.issuer, ROOM)


def _slowest(call: Callable[[], object]) -> list[float]:
    """The durations of `TRIES` calls in seconds, each measured on its own (ADR-1191 section 2: every single call); the
    work a call left for after its answer is done before the next one starts, outside the measure."""
    found = []
    for _ in range(TRIES):
        with contracts_after():
            started = time.perf_counter()
            call()
            found.append(time.perf_counter() - started)
        notifications.wait()
    return found


@pytest.fixture
def estate(keys: Keys, owner: psycopg.Connection[Any], migrated_db: HubDatabase) -> None:
    """The volume (module docstring), loaded as the fixture's setup (`statement_budget.fixture_setup`): its bulk loads
    are test data, never a call of the hub."""
    with statement_budget.fixture_setup("estate"):
        _load(keys, owner, migrated_db)


def _load(keys: Keys, owner: psycopg.Connection[Any], migrated_db: HubDatabase) -> None:
    _record(keys, "subscription")
    _estate(keys, owner, _pinned(keys, "subscription"))
    with keys.hub.pool.connection() as connection, connection.transaction():
        if not BEFORE:
            connection.execute(_CHILDREN, {"count": CHILDREN})
        connection.execute(_LOG_QUERIES, {"count": LOG_QUERIES, "now": keys.hub.clock()})
        # the live sessions of the volume run on a third device, never online (a device holds tens of sessions, not
        # thousands); the device states measured are the scene devices' with the sessions of this test - the parent's
        # and the other device's, where its review children run (`_other_device`)
        parked = new_id()
        connection.execute(
            "INSERT INTO hub.principal (id, kind, created_at) VALUES (%s, 'device', %s)", (parked, keys.hub.clock())
        )
        connection.execute(
            "INSERT INTO hub.device SELECT (jsonb_populate_record(NULL::hub.device,"
            " to_jsonb(d) || jsonb_build_object('id', %s::text))).* FROM hub.device d WHERE d.id = %s",
            (parked, keys.issuer.id),
        )
        connection.execute(
            "UPDATE hub.session SET device_id = %s WHERE device_id IN (%s, %s) AND state NOT IN ('stopped', 'failed')",
            (parked, keys.device.id, keys.issuer.id),
        )
    owner.execute("ANALYZE hub.log_query")
    if not BEFORE:
        owner.execute("ANALYZE hub.session_combination")
    quiet(migrated_db, *SEEDED, "hub.log_query")


KEYED = {"session": "task_id", "task_combination": "task_id", "session_combination": "session_id"}
"""The tables the outside check of a log query reads, each with the key it looks its rows up by."""


def _keyed_lookups(connection: Any, task: str) -> None:
    """The plan of `loki.service.OUTSIDE` reads the task's sessions by its index and the two combinations by their
    primary keys: it reads each of the three tables, and every read has the key of `KEYED` in its index condition, so
    none is a sequential scan or an index read whole (ADR-1191 section 6, #2271)."""
    params = {
        "task": UUID(task),
        "ended": list(loki_service.ENDED),
        "resuming": loki_service.RESUMING,
        "kinds": list(loki_service.PERMITTED_ACCESS),
        "families": sorted(LOG_PROVIDERS),
    }
    nodes = _plan(connection, loki_service.OUTSIDE, params)
    for table, key in KEYED.items():
        reads = [node for node in nodes if node.get("Relation Name") == table]
        assert reads, (table, nodes)
        for node in reads:
            # a bitmap heap scan carries the condition of its index scan as its recheck condition
            assert f".{key} = " in str(node.get("Index Cond") or node.get("Recheck Cond")), node


def test_the_outside_check_of_a_log_query_scans_no_session_and_no_combination(
    keys: Keys, owner: psycopg.Connection[Any]
) -> None:
    """`_keyed_lookups` in every test run, for a task pinned to the second program beside 1,000 other pinned tasks,
    20,000 sessions and 2,000 review children of their own combination."""
    _record(keys, "subscription")
    session = _pinned(keys, "subscription")
    [(task,)] = keys.rows("SELECT task_id::text FROM hub.session WHERE id = %s", session)
    tasks = 1_000
    with keys.hub.pool.connection() as connection, connection.transaction():
        clone(connection, "task", task, tasks, _TASK)
        connection.execute(_COMBINATIONS, {"now": keys.hub.clock()})
        clone(connection, "session", session, 20_000, _SESSION, live=200, owners=1_000, tasks=tasks)
        connection.execute(_CHILDREN, {"count": 2_000})
    owner.execute("ANALYZE hub.session, hub.task_combination, hub.session_combination")
    with keys.hub.pool.connection() as connection:
        _keyed_lookups(connection, task)


@pytest.mark.timing
@pytest.mark.usefixtures("estate")
def test_the_calls_of_a_review_child_answer_within_the_maximum_at_production_volume(
    keys: Keys,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    migrated_db: HubDatabase,
    central_images: Switched,
) -> None:
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    desk = _desk(keys)
    _pooled(keys)
    _obeying(keys, CAPACITY_MOVE, RUNTIME)
    task, session = desk.started(program=CLAUDE_LOGIN)  # a review of its own program is one of a first-program task
    desk.walk(session, "vm_assigning", "prompt_delivering", "working")
    keys.bill.scene.sessions[session] = (task, desk.wg)
    _other_device(keys, MODEL_ACCESS_ORDER)
    central_images.seed(migrated_db)  # ML-05: the run with the switch on counts the live image builds too
    ops = keys.bill.meter.ops
    figures: dict[str, list[float]] = {}

    def register(who: str, op_type: str, device: Any = None, **extra: Any) -> None:
        body = {**ops.request(who, op_type, device=device), **extra}  # from the device the session runs on
        response = ops.register(body, device)
        assert response.status_code == 200, response.text

    figures["POST /v1/device/operations subagent.request (ordinary)"] = _slowest(
        lambda: register(session, "subagent.request", child_model="claude-fable-5-2")
    )
    figures["POST /v1/device/operations github.get_pull_request"] = _slowest(
        lambda: register(session, "github.get_pull_request")
    )
    figures["GET /v1/device/state"] = _slowest(lambda: keys.bill.meter.state(keys.device))
    now = keys.hub.clock()
    with keys.hub.pool.connection() as connection:
        figures["access.facts_of (main session)"] = _slowest(
            lambda: access.facts_of(connection, session, now, keys.hub.config.platform_root_key)
        )
        figures["loki OUTSIDE (task of the main session)"] = _slowest(
            lambda: loki_service.outside_permitted(connection, UUID(task))
        )
        # ADR-775 section 3 as amended on 2026-12-23 (#2271): the families of the task's pin and of a session's own
        # combination are compared with the closed list (`OTHER_PROVIDER`), each by its primary key
        [(pinned_task,)] = keys.rows(
            "SELECT task_id::text FROM hub.task_combination WHERE provider_family = 'openai' LIMIT 1"
        )
        figures["loki OUTSIDE (task pinned to the second program)"] = _slowest(
            lambda: loki_service.outside_permitted(connection, UUID(pinned_task))
        )
        _keyed_lookups(connection, pinned_task)
    if not BEFORE:  # the calls of this change (module docstring)
        from agent_hub.agents import acceptance  # noqa: PLC0415 - a module of this change (module docstring)
        from agent_hub.automerge.rules import policy  # noqa: PLC0415 - as above

        monkeypatch.setattr(acceptance, "accepted", lambda program: program == "codex-app-server")
        monkeypatch.setattr(policy, "gates_take_decision", lambda: True)  # every gate-work device takes it (ADR-1932)
        figures["POST /v1/device/operations subagent.request (review child)"] = _slowest(
            lambda: register(session, "subagent.request", child_model="gpt-6.3-astra", child_profile="review")
        )
        [(child, placed)] = keys.rows(
            "SELECT c.session_id::text, s.device_id::text FROM hub.session_combination c"
            " JOIN hub.session s ON s.id = c.session_id WHERE s.parent_session_id = %s ORDER BY c.created_at LIMIT 1",
            session,
        )
        assert placed == keys.issuer.id  # its parent's runner does not name its program (ADR-1882)
        keys.bill.scene.sessions[child] = (task, _desk(keys).wg)
        _desk(keys).walk(child, "vm_assigning", "prompt_delivering", "working", device=keys.issuer)
        figures["POST /v1/device/operations dfx.debug (review child, by its profile)"] = _slowest(
            lambda: register(child, "dfx.debug", keys.issuer)
        )
        figures["GET /v1/device/state (with review children)"] = _slowest(lambda: keys.bill.meter.state(keys.issuer))
        with keys.hub.pool.connection() as connection:
            figures["access.facts_of (review child)"] = _slowest(
                lambda: access.facts_of(connection, child, now, keys.hub.config.platform_root_key)
            )
            figures["loki OUTSIDE (task with a review child)"] = _slowest(
                lambda: loki_service.outside_permitted(connection, UUID(task))
            )
    print(
        "".join(
            f"\nE-87 {name}: {max(found) * 1000:.1f} ms; every call ms {[round(value * 1000, 1) for value in found]}"
            for name, found in figures.items()
        )
    )
    # the hub's own measure (ADR-1191 section 2, `agent_hub.http.timing`): every request of the device state as the hub
    # timed it, with its statements' share, and its slowest statements
    lines = [line for record in caplog.records if (line := HUB_LINE.search(record.getMessage())) is not None]
    hub = [(float(line.group(1)), int(line.group(3)), float(line.group(4))) for line in lines]
    print(
        f"\nE-87 hub GET /v1/device/state: {max(item[0] for item in hub):.1f} ms;"
        f" every call (ms, statements, db ms) {hub}"
    )
    owned = [item for item in timing.TIMINGS.snapshot().statements if "device/state" in item.owner]
    for item in sorted(owned, key=lambda found: -found.largest)[:6]:
        print(f"\nE-87 statement {item.largest * 1000:.1f} ms x{item.count}: {item.shape.text[:150]}")
    assert [line["budget"] for line in lines] == ["ok"] * len(lines), [line.group(0) for line in lines]
    assert all(max(found) < BOUND for found in figures.values()), figures
    central_images.check()  # switch on: one `IMAGE_BUILDS` per occupancy count; off: none
