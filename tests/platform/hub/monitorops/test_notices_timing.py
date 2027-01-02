"""U-HUB-notices (timing, ADR-1191, ADR-1316 P4): `GET /v1/device/notices` and every path of
`POST /v1/device/notices/{id}` answer each call within the maximum in the hub's process, on a real PostgreSQL, over a
`hub.monitor_notice` of 200,000 delivered notices of other owners and 20,000 delivered ones of the measured owner, with
the newest undelivered notice of each of 100 monitor tasks of the measured owner listed (the list's maximum). The
measured device also carries production's volume of sessions: 200,000 ended main sessions of other tasks and 2,000
ended ones of the owner's hosted orchestrator, beside 2,000 hosted orchestrators of other users. A second run adds the
dead-man messages of ADR-1495 at the same volume (200,000 delivered of other owners, 20,000 delivered and 20 open of
the measured owner, listed with its notices), and `POST /v1/me/telegram/test` is measured on it. The section `monitor`
of `GET /v1/device/state` of that device, which read the notices before P4, is measured at the same volume. The branch
of `POST /v1/me/telegram/test` that places the owner's ended orchestrator session again and a run that lists open
restart prompts of ADR-1495 section 1 (channel `session`) and reports one of them are measured on this volume by
`test_notices_restarts_timing.py`, a file of its own so each fits a run of its own.


Each call is measured as ADR-1191 section 2 says, by the timer around the hub app's whole ASGI stack of the auto-fix
timing test (`Timer`): from the hand-over of the request to the app to the hand-over of the answer's last byte. Every
one of the `CALLS` measured calls of each route stays below the maximum; the 99th percentile and the median are printed
as an aid for reports. `delivered` is measured from undelivered notices each time: the reset sets them undelivered again
through the owner's connection, outside the timer.

Every test run (ADR-3753): `test_one_prompt_takes_the_oldest_open_items_up_to_the_list_s_maximum` proves what one prompt
covers and the answers to its outcomes, on a small scene with a small maximum and without a time."""

from __future__ import annotations

import gc
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.device import state as device_state
from agent_hub.device.state import Section, StateRequest
from agent_hub.http import limits
from agent_hub.monitorops import notices
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, CALLS, WARM, Timer, figures, ok
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitor.test_monitor import _now, _on
from tests.platform.hub.monitorops.test_notices import _insert, _listed, _orchestrator, _put
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.quiet import quiet

TASKS = 100
ENDED_SESSIONS, ORCHESTRATOR_SESSIONS, HOSTED = 200_000, 2_000, 2_000
SESSIONS_SQL = (
    "INSERT INTO hub.session SELECT r.* FROM hub.session s, generate_series(1, %s) g,"
    " LATERAL jsonb_populate_record(NULL::hub.session, to_jsonb(s) || jsonb_build_object('id', gen_random_uuid(),"
    " 'task_id', CASE WHEN %s THEN s.task_id ELSE gen_random_uuid() END, 'state', 'stopped',"
    " 'created_at', s.created_at - make_interval(secs => g))) r WHERE s.id = %s"
)
"""Copies of a session row (one `jsonb_populate_record` per row: `(f(...)).*` would call it once per column)."""
HOSTED_SQL = (
    "INSERT INTO hub.task SELECT r.* FROM hub.task t, generate_series(1, %s) g,"
    " LATERAL jsonb_populate_record(NULL::hub.task, to_jsonb(t) || jsonb_build_object("
    "'id', gen_random_uuid(), 'number', t.number + 100000 + g, 'rank', t.rank || g::text || 'z')) r"
    " WHERE t.id = (SELECT task_id FROM hub.session WHERE id = %s)"
)
OTHER_HOSTED_SQL = (
    "INSERT INTO hub.hosted_orchestrator_task (task_id, user_id, created_at, number)"
    " SELECT t.id, gen_random_uuid(), now(), 1 FROM hub.task t WHERE t.number > 100000 AND t.org_id ="
    " (SELECT org_id FROM hub.session WHERE id = %s)"
)
SEEDED = ("monitor_notice", "monitor_message", "session", "task", "hosted_orchestrator_task")
"""The tables of schema `hub` `_seed` fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""
OTHERS, OWN = 200_000, 20_000
OTHERS_SQL = (
    "INSERT INTO hub.monitor_notice (id, task_id, owner_id, event, ordered_at, delivered_at, delivered_by)"
    " SELECT gen_random_uuid(), %s, gen_random_uuid(), 'stale', %s, %s, %s FROM generate_series(1, %s)"
)
OWN_SQL = (
    "INSERT INTO hub.monitor_notice (id, task_id, owner_id, event, ordered_at, delivered_at, delivered_by)"
    " SELECT gen_random_uuid(), %s, %s, 'stale', %s - interval '1 day', %s, %s FROM generate_series(1, %s)"
)
MESSAGES = 20
"""Open dead-man messages of the measured owner (ADR-1495), older than its notices: the list's maximum takes the
oldest 100 of the owner's 120 items, so one prompt mixes both."""
MESSAGES_SQL = (
    "INSERT INTO hub.monitor_message (id, task_id, owner_id, channel, event, text, ordered_at, outcome, outcome_at,"
    " outcome_by) SELECT gen_random_uuid(), %s, COALESCE(%s, gen_random_uuid()), 'orchestrator', 'down',"
    " 'Monitor #1 läuft seit 10:33 nicht mehr: die Sitzung hängt. Neustart läuft.', %s - interval '1 day', 'delivered',"
    " %s, %s FROM generate_series(1, %s)"
)
"""Delivered dead-man messages of other owners (owner NULL) or of the measured owner."""


def _message(ops: Ops, task: str, at: Any) -> str:
    """An open dead-man message of the writer about `task` ordered at `at` (as `messages.order_orchestrator` writes
    it)."""
    message = str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.monitor_message (id, task_id, owner_id, channel, event, text, ordered_at)"
        " VALUES (%s, %s, %s, 'orchestrator', 'down', %s, %s)",
        message,
        task,
        ops.scene.writer.id,
        "Monitor #1 läuft seit 10:33 nicht mehr: die Sitzung hängt. Neustart läuft.",
        at,
    )
    return message


def _seed(
    ops: Ops, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch, *, messages: bool = False
) -> tuple[str, list[str]]:
    """The module docstring's volume: the owner's hosted orchestrator session and the notices listed for it; with
    `messages` also the owner's open dead-man messages (listed first, the oldest) and the delivered ones of every
    owner, at the notices' volume."""
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    now = _now(ops)
    tasks = [_on(ops)[0] for _ in range(TASKS)]
    session = _orchestrator(ops)
    early = now - timedelta(hours=1)
    listed = [_message(ops, tasks[index], early + timedelta(seconds=index)) for index in range(MESSAGES * messages)]
    listed += [
        _insert(ops, task, "degraded", now - timedelta(seconds=TASKS - index)) for index, task in enumerate(tasks)
    ]
    listed = listed[:TASKS]  # the list's maximum: the oldest 100
    # the bulk rows of the seed go through the test's own owner connection, as its sessions below: they are the test's
    # SQL, no statement of the hub, so they never run on the hub's timed pool (tests/platform/hub/statement_budget.py)
    owner.execute(OTHERS_SQL, (tasks[0], now, now, ops.device.id, OTHERS))
    owner.execute(OWN_SQL, (tasks[0], ops.scene.writer.id, now, now, ops.device.id, OWN))
    if messages:
        owner.execute(MESSAGES_SQL, (tasks[0], None, now, now, ops.device.id, OTHERS))
        owner.execute(MESSAGES_SQL, (tasks[0], ops.scene.writer.id, now, now, ops.device.id, OWN))
    # the seed's sessions are copies of a main session of the hub's own (a main session has no agent path)
    owner.execute("ALTER TABLE hub.session DISABLE TRIGGER session_agent_path")
    owner.execute(SESSIONS_SQL, (ENDED_SESSIONS, False, session))
    owner.execute(SESSIONS_SQL, (ORCHESTRATOR_SESSIONS, True, session))
    owner.execute("ALTER TABLE hub.session ENABLE TRIGGER session_agent_path")
    owner.execute(HOSTED_SQL, (HOSTED, session))
    owner.execute(OTHER_HOSTED_SQL, (session,))
    for table in SEEDED:
        owner.execute(f"ANALYZE hub.{table}")
    return session, listed


def _measure(
    ops: Ops,
    monkeypatch: pytest.MonkeyPatch,
    routes: dict[str, tuple[Callable[[], Any], Callable[[], Any]]],
    trace: Callable[[], str] | None = None,
) -> None:
    """Every route's `CALLS` calls below the bound, each after its reset (module docstring). `trace` says what the hub
    did since it was asked last: asked before and after each measured call, outside the timer, its answer is printed for
    the slowest call of each route and named with every call over the bound."""
    timer = Timer(ops.hub.app.middleware_stack)
    monkeypatch.setattr(ops.hub.app, "middleware_stack", timer)
    measured: dict[str, list[float]] = {}
    told: dict[str, list[str]] = {name: [] for name in routes}
    for name, (call, reset) in routes.items():
        for _ in range(WARM):
            reset()
            call()
        gc.collect()
        found = []
        for _ in range(CALLS):
            reset()
            if trace is not None:
                trace()
            before = len(timer.seen)
            call()
            assert len(timer.seen) == before + 1, name
            found.append(timer.seen[-1])
            told[name].append(trace() if trace is not None else "")
        measured[name] = found
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
        if trace is not None:
            print("  slowest call:", told[name][durations.index(max(durations))])
    over = {
        name: [
            f"{spent * 1000:.1f} {said}".strip()
            for spent, said in zip(durations, told[name], strict=True)
            if spent >= BOUND_SECONDS
        ]
        for name, durations in measured.items()
    }
    assert not any(over.values()), {name: found for name, found in over.items() if found}


@pytest.mark.parametrize("messages", [False, True], ids=["notices", "with-messages"])
def test_one_prompt_takes_the_oldest_open_items_up_to_the_list_s_maximum(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, messages: bool
) -> None:
    """The orchestrator's prompt covers the oldest `notices.LIST_MAX` of the owner's open items, oldest first, and its
    key is the newest of them; with `messages` dead-man messages (ADR-1495) and notices take turns in it. An outcome
    that delivers nothing leaves the list as it is; the delivered one makes room for the items that waited, and its
    repeated report changes nothing."""
    monkeypatch.setattr(notices, "LIST_MAX", 4)
    now = _now(ops)
    tasks = [_on(ops)[0] for _ in range(6)]
    _orchestrator(ops)
    found = []
    for index, task in enumerate(tasks):  # written newest first, so the order of the list is the one of their time
        at = now - timedelta(seconds=index)
        found.append(_message(ops, task, at) if messages and index % 2 else _insert(ops, task, "degraded", at))
    ordered = found[::-1]
    first, waiting = ordered[:4], ordered[4:]

    def covered() -> list[tuple[str, list[str]]]:
        return [(item["id"], item["covers"]) for item in _listed(ops)]

    assert covered() == [(first[-1], first)]
    for outcome, state, left in (
        ("held", "open", first),
        ("refused", "open", first),
        ("delivered", "delivered", waiting),
        ("delivered", "delivered", waiting),
    ):
        assert ok(_put(ops, first[-1], first, outcome=outcome)) == {"state": state}
        assert covered() == [(left[-1], left)]


@pytest.mark.timing
@pytest.mark.parametrize("messages", [False, True], ids=["notices", "with-messages"])
def test_the_notice_routes_stay_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, messages: bool
) -> None:
    """With `messages` the owner's prompt also carries its open dead-man messages (ADR-1495), at the same volume."""
    session, listed = _seed(ops, owner, monkeypatch, messages=messages)
    quiet(migrated_db, *(f"hub.{table}" for table in SEEDED))
    device = ops.fleet.client(ops.device)
    [notice] = ok(device.get("/v1/device/notices"))["notices"]
    assert (notice["id"], notice["covers"]) == (listed[-1], listed)
    path = f"/v1/device/notices/{notice['id']}"

    def post(outcome: str, state: str) -> Callable[[], Any]:
        def call() -> None:
            body = {"kind": "monitor", "outcome": outcome, "session_id": session, "covers": notice["covers"]}
            assert ok(device.post(path, json=body)) == {"state": state}

        return call

    def undelivered() -> None:
        ops.desk.execute(
            "UPDATE hub.monitor_notice SET delivered_at = NULL, delivered_by = NULL WHERE id = ANY(%s::uuid[])", listed
        )
        ops.desk.execute(
            "UPDATE hub.monitor_message SET outcome = NULL, outcome_at = NULL, outcome_by = NULL"
            " WHERE id = ANY(%s::uuid[])",
            listed,
        )

    routes: dict[str, tuple[Callable[[], Any], Callable[[], Any]]] = {
        "GET /v1/device/notices": (lambda: ok(device.get("/v1/device/notices")), lambda: None),
        "POST /v1/device/notices/{id} held": (post("held", "open"), lambda: None),
        "POST /v1/device/notices/{id} refused": (post("refused", "open"), lambda: None),
        "POST /v1/device/notices/{id} delivered": (post("delivered", "delivered"), undelivered),
        "POST /v1/device/notices/{id} delivered (repeated)": (post("delivered", "delivered"), lambda: None),
    }
    _measure(ops, monkeypatch, routes)


@pytest.mark.timing
def test_the_test_message_route_stays_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`POST /v1/me/telegram/test` (ADR-1495 section 4) of the owner at the volume of `_seed` with messages: a new test
    message each time (the reset sets the open one delivered, outside the timer), and a repeat while one is open."""
    _seed(ops, owner, monkeypatch, messages=True)
    quiet(migrated_db, *(f"hub.{table}" for table in SEEDED))
    browser = ops.scene.writer.browser

    def order(ordered: bool) -> Callable[[], Any]:
        def call() -> None:
            assert ok(browser.post("/v1/me/telegram/test", json={}))["ordered"] is ordered

        return call

    def closed() -> None:
        ops.desk.execute(
            "UPDATE hub.monitor_message SET outcome = 'delivered', outcome_at = now(), outcome_by = %s"
            " WHERE event = 'test' AND outcome IS NULL",
            ops.device.id,
        )

    routes: dict[str, tuple[Callable[[], Any], Callable[[], Any]]] = {
        "POST /v1/me/telegram/test ordered": (order(True), closed),
        "POST /v1/me/telegram/test open": (order(False), lambda: None),
    }
    _measure(ops, monkeypatch, routes)


@pytest.mark.timing
def test_the_monitor_section_of_the_device_state_stays_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The section `monitor` of `GET /v1/device/state` of the device that serves the hosted orchestrator, at the same
    volume, measured inside each of `CALLS` real calls of the route: it no longer reads the notices (they moved to
    `GET /v1/device/notices`), its `turns` still read the sessions of the device. The whole route's figures are
    printed as an aid; its other sections are not this test's."""
    _seed(ops, owner, monkeypatch)
    quiet(migrated_db, *(f"hub.{table}" for table in SEEDED))
    spent: list[float] = []

    def timed(provide: Callable[[StateRequest], Any]) -> Callable[[StateRequest], Any]:
        def call(request: StateRequest) -> Any:
            start = time.perf_counter()
            try:
                return provide(request)
            finally:
                spent.append(time.perf_counter() - start)

        return call

    found = tuple(
        Section(section.fields, timed(section.provide)) if section.fields == ("monitor",) else section
        for section in device_state.sections()
    )
    assert sum(section.fields == ("monitor",) for section in found) == 1
    monkeypatch.setattr(device_state, "sections", lambda: found)
    device = ops.fleet.client(ops.device)
    assert "notices" not in ok(device.get("/v1/device/state"))["monitor"]
    timer = Timer(ops.hub.app.middleware_stack)
    monkeypatch.setattr(ops.hub.app, "middleware_stack", timer)
    for _ in range(WARM):
        ok(device.get("/v1/device/state"))
    gc.collect()
    spent.clear()
    before = len(timer.seen)
    for _ in range(CALLS):
        ok(device.get("/v1/device/state"))
    assert (len(spent), len(timer.seen)) == (CALLS, before + CALLS)
    print("ms max/p99/median section monitor", [round(value, 1) for value in figures(spent)])
    print("ms max/p99/median GET /v1/device/state", [round(value, 1) for value in figures(timer.seen[before:])])
    assert not [round(value * 1000, 1) for value in spent if value >= BOUND_SECONDS]
