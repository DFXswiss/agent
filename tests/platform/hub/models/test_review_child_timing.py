"""U-HUB-models (timing, rule E-87, ADR-1191 section 6): the calls ADR-1882 changes answer within 100 ms each at a
volume like production's.

The changed calls: the registration of a `subagent.request` (H4b with `review_child.decide`, the child's placement on a
device that runs the program, its own combination and its access decision), the registration of an operation of a
review child (bounded by its `review` profile alone, like any review subagent), the device state
(`GET /v1/device/state`: the own combination joined, `review2_models`), the access facts of a session
(`access.SESSION` with the own combination joined) and the outside check of a production-log query
(`loki.service.OUTSIDE`). The volume is the one of `test_program_limits_timing.volume` (sessions of many owners,
most of them ended, a long log of decisions, limits and observations, many stored records) with 20 000 review children
of their own combination and 50 000 production-log queries of other tasks added; it is an estimate of production's: no
production row was read.

The \"before\" figures of ADR-1191 section 6 are taken by this same file on the base branch's source with
`AGENT_HUB_E87_BEFORE=1`: there only the calls the base has run (`AFTER_ONLY` marks the others). CI never sets it."""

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
from agent_hub.device.features import CAPACITY_MOVE, MODEL_ACCESS_ORDER, SUBAGENT_RETRY
from agent_hub.http import timing
from agent_hub.loki import service as loki_service
from agent_hub.models import access
from agent_hub.operations import placement
from agent_hub.scheduler import jobs, settings
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contract_checks import contracts_after
from tests.platform.hub.device.support import CAPACITY
from tests.platform.hub.images.occupancy_switch import Switched, central_images  # noqa: F401 - its fixture
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_pinned import _desk, _obeying, _pooled
from tests.platform.hub.models.test_program_limits import _pinned, _record
from tests.platform.hub.models.test_program_limits_timing import SEEDED, _estate, _plan
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.quiet import quiet

pytestmark = pytest.mark.timing

BEFORE = os.environ.get("AGENT_HUB_E87_BEFORE") == "1"
HUB_LINE = re.compile(
    r"hub\.request method=GET route=/v1/device/state kind=plain status=\d+ ms=([0-9.]+) budget=\w+"
    r" statements=(\d+) db_ms=([0-9.]+)"
)
"""The hub's line of one request of the device state (`agent_hub.http.timing.RequestClock`)."""
BOUND = 0.1
"""ADR-1191 section 1: every call within 100 ms, each single one."""
TRIES = 20
CHILDREN = 20_000
LOG_QUERIES = 50_000
RUNTIME = "agent.codex-app-server"
ROOM = {
    **CAPACITY,
    "vm_slots_total": 128,
    "vm_slots_free": 128,
    "vm_memory_budget_mib": 128 * placement.CHILD_MIB,
    "memory_free_mib": 128 * placement.CHILD_MIB,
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
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def _other_device(keys: Keys, *features: str) -> None:
    """The second program runs on both devices and both take remote children; the other device (`keys.issuer`) is
    online with room: a review child never stays on its parent's device (ADR-1882, amendment "the reviewer never starts
    on its parent's device" of 2026-12-21; the deviation from rule E-92 is ADR-1774 section 5 gap (d)), so it goes
    there, as in `test_review_child._main`."""
    desk = _desk(keys)
    keys.execute(
        "UPDATE hub.device SET features = %s WHERE id = %s", [*features, CAPACITY_MOVE, RUNTIME], keys.issuer.id
    )
    desk.online(keys.issuer, ROOM)
    desk.set_capacity(keys.issuer, ROOM)


def _slowest(call: Callable[[], object]) -> list[float]:
    """The durations of `TRIES` calls in seconds, each measured on its own (ADR-1191 section 2: every single call)."""
    found = []
    for _ in range(TRIES):
        with contracts_after():
            started = time.perf_counter()
            call()
            found.append(time.perf_counter() - started)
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


def _keyed_lookups(connection: Any, task: str) -> None:
    """The plan of `loki.service.OUTSIDE` reads the task's sessions by its index and the two combinations by their
    primary keys: no sequential scan of `hub.session`, `hub.task_combination` or `hub.session_combination` (ADR-1191
    section 6, #2271)."""
    params = {
        "task": UUID(task),
        "ended": list(loki_service.ENDED),
        "resuming": loki_service.RESUMING,
        "kinds": list(loki_service.PERMITTED_ACCESS),
        "families": sorted(LOG_PROVIDERS),
    }
    scanned = [
        node.get("Relation Name")
        for node in _plan(connection, loki_service.OUTSIDE, params)
        if node.get("Node Type") == "Seq Scan"
        and node.get("Relation Name") in ("session", "task_combination", "session_combination")
    ]
    assert scanned == [], scanned


@pytest.mark.usefixtures("estate")
def test_the_calls_of_a_review_child_answer_within_100_ms_at_production_volume(
    keys: Keys,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    migrated_db: HubDatabase,
    central_images: Switched,  # noqa: F811 - the fixture of `occupancy_switch`
) -> None:
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    desk = _desk(keys)
    _pooled(keys)
    _obeying(keys, CAPACITY_MOVE, RUNTIME)
    task, session = desk.started()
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
        assert placed == keys.issuer.id  # never on its parent's device (ADR-1882)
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
    hub = [
        (float(found.group(1)), int(found.group(2)), float(found.group(3)))
        for record in caplog.records
        if (found := HUB_LINE.search(record.getMessage())) is not None
    ]
    print(
        f"\nE-87 hub GET /v1/device/state: {max(item[0] for item in hub):.1f} ms;"
        f" every call (ms, statements, db ms) {hub}"
    )
    owned = [item for item in timing.TIMINGS.snapshot().statements if "device/state" in item.owner]
    for item in sorted(owned, key=lambda found: -found.largest)[:6]:
        print(f"\nE-87 statement {item.largest * 1000:.1f} ms x{item.count}: {item.shape.text[:150]}")
    assert all(max(found) < BOUND for found in figures.values()), figures
    central_images.check()  # switch on: one `IMAGE_BUILDS` per occupancy count; off: none


@pytest.mark.usefixtures("estate")
def test_the_refusal_of_a_child_and_the_sweep_answer_within_100_ms_at_production_volume(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1882 (ADR-1191 section 6): the device's report that it refused a child for lack of capacity
    (`capacity_exhausted`, `agent_hub.sessions.child_retry.planned` with the child's own combination and the task's
    production-log read, the attempt with its combination, `device_for`) for an ordinary child and for a review child,
    each single report timed, and the reschedule sweep of the attempts that wait for a device that runs the program
    (`child_retry.candidates`)."""
    from agent_hub.agents import acceptance  # noqa: PLC0415 - a module of the change of #1882 (module docstring)
    from agent_hub.automerge.rules import policy  # noqa: PLC0415 - as above

    monkeypatch.setattr(policy, "gates_take_decision", lambda: True)  # every gate-work device takes it (ADR-1932)
    desk = _desk(keys)
    _pooled(keys)
    features = [MODEL_ACCESS_ORDER, SUBAGENT_RETRY]
    _obeying(keys, SUBAGENT_RETRY, CAPACITY_MOVE, RUNTIME)
    task, session = desk.started()
    desk.walk(session, "vm_assigning", "prompt_delivering", "working")
    keys.bill.scene.sessions[session] = (task, desk.wg)
    monkeypatch.setattr(acceptance, "accepted", lambda program: program == "codex-app-server")
    # the review children go to the other device (never their parent's); once it refused them, their attempts wait
    # for a device that runs the program other than their parent's and the refusing one (`child_retry.candidates`)
    _other_device(keys, *features)
    desk.set_capacity(keys.device, ROOM)  # the parent's device takes every ordinary child of the test
    devices = {keys.device.id: keys.device, keys.issuer.id: keys.issuer}
    ops = keys.bill.meter.ops
    figures: dict[str, list[float]] = {}
    # the review children first: once the other device refused children of the task, it takes none of the task for a
    # while, so the ordinary children that follow are placed on the parent's device and refused there
    for kind, extra in (
        ("review", {"child_model": "gpt-6.3-astra", "child_profile": "review"}),
        ("ordinary", {"child_model": "claude-fable-5-2"}),
    ):
        children: list[tuple[str, Any]] = []
        for _ in range(TRIES):
            response = ops.register({**ops.request(session, "subagent.request"), **extra})
            assert response.status_code == 200, response.text
            created = keys.rows(
                "SELECT id::text, device_id::text FROM hub.session WHERE parent_session_id = %s"
                " AND retry_of IS NULL AND state = 'requested' ORDER BY created_at DESC, id DESC LIMIT 1",
                session,
            )
            assert len(created) == 1, (kind, len(children), response.text)
            [(child, placed)] = created
            if kind == "review":
                assert placed == keys.issuer.id  # never on its parent's device (ADR-1882)
            keys.bill.scene.sessions[child] = (task, desk.wg)
            desk.walk(child, "vm_assigning", device=devices[placed])
            children.append((child, devices[placed]))
        found = []
        for child, runs_on in children:
            with contracts_after():
                started = time.perf_counter()
                desk.transition(child, "failed", "capacity_exhausted", device=runs_on)
                found.append(time.perf_counter() - started)
        figures[f"refusal capacity_exhausted ({kind} child)"] = found
    waiting = keys.rows(
        "SELECT count(*) FROM hub.session WHERE retry_of IS NOT NULL AND device_id IS NULL AND state = 'requested'"
    )[0][0]
    sweeps = []
    for _ in range(TRIES):
        started = time.perf_counter()
        jobs.sweep(keys.hub.app.state.hub)
        sweeps.append(time.perf_counter() - started)
    figures[f"reschedule sweep ({waiting} waiting attempts, whole sweep)"] = sweeps
    print(
        "".join(
            f"\nE-87 {name}: {max(found) * 1000:.1f} ms; every call ms {[round(value * 1000, 1) for value in found]}"
            for name, found in figures.items()
        )
    )
    # every statement of these calls stays within the budget: `statement_budget` fails the test otherwise (ADR-1191)
    assert all(max(found) < BOUND for name, found in figures.items() if name.startswith("refusal")), figures
