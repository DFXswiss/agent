"""U-HUB-models (timing, rule E-87, ADR-1191 sections 2 and 6, ADR-1963): the two requests whose session gets its model
access decided over the organization's candidates - the creation of a task with its main session (`POST /v1/tasks`,
decided since #2763 by the scheduler's worker right after the answer, `agent_hub.sessions.lifecycle.place`) and the
registration of a child session (`POST /v1/device/operations` with `subagent.request`, decided in the request,
`agent_hub.operations.children.create_child`) - at 1,000 candidates of one organization (further subscriptions released
for it, each with a complete reading, of one owner and of ten owners), with the organization's prepared candidate list
(`agent_hub.models.candidate_rows`). Each request is timed by the hub itself as section 2 measures it
(`agent_hub.http.timing`, the line `hub.request ... ms=`: from the hand-over of the request to the last byte of its
answer) and by the client, every single request; the client does not wait for the worker
(`tests/platform/hub/scheduler_hold.held`). The worker's placement and its hold of the audit lock are measured, warm
and after a restart, by `test_the_placement_after_the_answer_at_a_thousand_candidates` of
`test_access_candidates_timing.py`.

Three series per request (`STATES`): warm; right after a restart, before the job `access.candidate_rows` has run (the
hub's process caches emptied and the pool's connections replaced by new ones, `_restart`, as #1942's timing test
defines the restart: the stored rows are what a restarted hub finds; then the signature checks made again, as the hub
makes them before it serves, `_started`); and right after a restart once that job has run.
The rows are built before the first timed request by the job (`candidate_rows.rebuild`), as a running hub has them.

**The verdict.** Every request of every series fails the test when the hub or the client measures it at the maximum or
more (`BOUND`): strict, every single request, no retry, no percentile, no listed exception. Every statement stays
within the budget (`statement_budget`). Each request decided over every candidate (`_decided`), and in the warm and
restarted series no verdict was judged in the request (`_judged`: no signature check of a record, every candidate's
verdict came from its row).

The bound is judged only by a measuring run (ADR-3753). That each request decides over every candidate and judges no
verdict and reads no release, also right after a restart, is judged in every test run as well, over the sizes of
`SMALL` (`test_the_requests_that_decide_an_access_judge_no_verdict_also_after_a_restart`)."""

from __future__ import annotations

import logging
import re
import sys
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from agent_hub.agents import review_child
from agent_hub.db.pool import configure_warm, transaction
from agent_hub.http import maximum, pipeline, timing
from agent_hub.models import candidate_rows
from agent_hub.orgs import logs
from agent_hub.scheduler import settings
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.sessions import review2
from agent_hub.subscriptions import shared, verdict
from tests.platform.hub import scheduler_hold, statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import CAPACITY
from tests.platform.hub.models.candidate_support import key_of, owners, seed
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _settings
from tests.platform.hub.models.test_pinned import _desk, _obeying
from tests.platform.hub.quiet import quiet

BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every call within the maximum, each single one."""
CANDIDATES = 1_000
TRIES = 20
SMALL = {"CANDIDATES": 6, "TRIES": 2}
"""The sizes above for the test that judges no time (`small`)."""
STATES = ("warm", "after a restart before the job", "after a restart and the job")
WARM, BEFORE, AFTER = STATES
SEEDED = (
    "hub.credential",
    "hub.subscription_use",
    "hub.subscription_quota",
    "hub.scope_epoch",
    "hub.org_member",
    "hub.access_candidate",
    "hub.access_candidate_list",
)
"""The tables the seed fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""
HUB_LINE = re.compile(r"hub\.request method=POST route=(\S+) kind=\w+ status=(\d+) ms=([0-9.]+)")
"""The hub's line of one request (`agent_hub.http.timing.RequestClock`)."""
ROOM = {
    **CAPACITY,
    "vm_memory_budget_mib": 1_048_576,
    "memory_free_mib": 1_048_576,
}
"""Room for every session the series place on the scene's device; without free RAM for its VM a child waits, with the
hub switch `child_anywhere` on, and its request decides no access (as `test_access_candidates_timing.ROOM`)."""
KEPT: tuple[dict[Any, Any], ...] = (review_child._PREFERRED, review2._DECIDED, pipeline._QUERY_NAMES)
"""Further results the hub keeps per process and a restart starts without (`_restart`)."""


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def _build(keys: Keys) -> int:
    """The job `access.candidate_rows` once (`candidate_rows.rebuild`); the number of lists it read."""
    config = keys.hub.config
    return candidate_rows.rebuild(
        lambda: transaction(keys.hub.pool), config.platform_root_key, key_of(keys), keys.hub.clock()
    )


@pytest.fixture
def small(monkeypatch: pytest.MonkeyPatch) -> None:
    """The scene of the test at the sizes of `SMALL`, not quieted, as nothing is measured; requested ahead of the scene
    (`usefixtures`)."""
    for name, value in {**SMALL, "quiet": lambda *_: None}.items():
        monkeypatch.setitem(globals(), name, value)


@pytest.fixture(params=[1, 10], ids=["one owner", "ten owners"])
def estate(request: pytest.FixtureRequest, keys: Keys, migrated_db: HubDatabase) -> None:
    """The volume (module docstring) with the candidates of one or of ten owners, loaded as the fixture's setup
    (`statement_budget.fixture_setup`), with the prepared lists the job builds."""
    with statement_budget.fixture_setup("estate"):
        _settings(keys, "subscription")
        seed(keys, owners(keys, request.param), CANDIDATES)
        _obeying(keys)
        assert _build(keys) >= 1
        assert _stored(keys) == CANDIDATES
        with keys.hub.pool.connection() as connection:
            connection.execute("ANALYZE " + ", ".join(SEEDED))
        quiet(migrated_db, *SEEDED)


def _stored(keys: Keys) -> int:
    """The rows of the scene's organization without the platform state, each with a verified verdict."""
    return int(
        keys.rows(
            "SELECT count(*) FROM hub.access_candidate WHERE org_id = %s AND NOT platform AND verdict = 'verified'",
            keys.org,
        )[0][0]
    )


def _restart(keys: Keys) -> None:
    """The process state a restart of the hub starts without, emptied in this test process, as #1942's timing test
    defines the restart (a new process per restart is not feasible here: the scene's clients, its device and the hub
    context belong to the fixtures of one process): every `functools` cache of the hub's modules, the verified
    organization logs (`orgs.logs.ORG_LOGS`), the verified platform states (`orgs.logs.PLATFORM_LOGS`), the kept
    signature checks (`verdict._SIGNED`), the hub's other kept results (`KEPT`) and the shapes the request timing has
    seen; then every connection of the pool is replaced by a new one, warmed as the served hub warms its own, with the
    registration's reads prepared and no other plan (`_new_connections`). What stays warm: the imported modules, the hub
    context with its app, routes and configuration and the bindings made at its start (which a start makes again
    before it serves: `settings.bind` derives the MAC key again, `verdict_key.derive`'s cache is emptied with the
    others), and the database server's buffers and the machine's file cache (the server is not restarted). The stored
    rows stay: they are in the database."""
    for name, module in list(sys.modules.items()):
        if name != "agent_hub" and not name.startswith("agent_hub."):
            continue
        for value in list(vars(module).values()):
            if callable(getattr(value, "cache_clear", None)) and getattr(value, "__module__", None) == name:
                value.cache_clear()
    logs.ORG_LOGS.clear()
    logs.PLATFORM_LOGS.clear()
    with verdict._SIGNED_LOCK:
        verdict._SIGNED.clear()
    for kept in KEPT:
        kept.clear()
    with timing._SHAPES_LOCK:
        timing._SHAPES.clear()
        timing._COMPOSED.clear()
        timing._COMMAND_SEEN.clear()
    _new_connections(keys)


def _new_connections(keys: Keys) -> None:
    """Every connection of the pool closed and replaced by a new one, as after a restart: a closed connection given
    back is discarded and the pool opens another (psycopg_pool). Each new one is warmed before it is lent, as the
    served hub warms every connection of its lanes before it serves (`open_served_pool`, `configure_warm`; the pool of
    the scene opens them cold): the catalog caches know the tables of `hub`, and of all statements only the
    registration's reads are prepared (`agent_hub.operations.rehearsal`)."""
    pool = keys.hub.pool
    held = [pool.getconn() for _ in range(int(pool.get_stats().get("pool_size", 1)))]
    for connection in held:
        connection.close()
        pool.putconn(connection)
    pool.wait()
    opened = [pool.getconn() for _ in held]
    for connection in opened:
        configure_warm(connection)
    for connection in opened:
        pool.putconn(connection)


def _started(keys: Keys) -> None:
    """`_restart` with what a start of the hub does before it serves its first request: the bindings, and the signature
    checks of the stored records (`subscriptions.warm_signatures`, a job `at_start`, `verdict.warm`). The placement
    judges the released records by these kept checks (`agent_hub.scheduler.reach._verified`, ADR-1963 section 1b)."""
    _restart(keys)
    settings.bind(keys.hub.config)
    assert verdict.warm(lambda: transaction(keys.hub.pool), keys.hub.config.platform_root_key) >= CANDIDATES


def _decided(keys: Keys) -> int:
    """How many decisions the log holds that looked at every candidate."""
    return int(
        keys.rows("SELECT count(*) FROM hub.access_decision WHERE jsonb_array_length(candidates) >= %s", CANDIDATES)[0][
            0
        ]
    )


class Judged:
    """Counts the records whose verdict a request judged (`verdict.judged`) and the release statements it ran."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.verdicts = 0
        self.releases = 0
        real_judged, real_released = verdict.judged, shared.released_in

        def judged(*args: Any, **kwargs: Any) -> Any:
            self.verdicts += 1
            return real_judged(*args, **kwargs)

        def released(*args: Any, **kwargs: Any) -> Any:
            self.releases += 1
            return real_released(*args, **kwargs)

        monkeypatch.setattr(verdict, "judged", judged)
        monkeypatch.setattr(candidate_rows, "released_in", released)


def _timed(
    keys: Keys,
    call: Callable[[], object],
    before: Callable[[], object],
    caplog: pytest.LogCaptureFixture,
    judged: Judged,
) -> list[tuple[float, float]]:
    """`(hub, client)` seconds of each of `TRIES` requests: the hub's own measure of the request (module docstring)
    and the client's; `before` runs ahead of each, outside the measure. The placements a request leaves for the
    scheduler's worker (ADR-2431) are no part of its answer: the worker is held until the client has the answer
    (`scheduler_hold.held`; otherwise the test client waits for the placement inside the call) and is done before the
    next one. Each request decided over every candidate and judged no verdict and no release in the request."""
    found = []
    for _ in range(TRIES):
        scheduler_signals.wait()
        before()
        decided = _decided(keys)
        caplog.clear()
        judged.verdicts = judged.releases = 0
        with scheduler_hold.held():
            started = time.perf_counter()
            call()
            client = time.perf_counter() - started
        lines = [line for record in caplog.records if (line := HUB_LINE.search(record.getMessage())) is not None]
        assert len(lines) == 1, [record.getMessage() for record in caplog.records]
        assert _decided(keys) == decided + 1
        assert (judged.verdicts, judged.releases) == (0, 0)
        found.append((float(lines[0].group(3)) / 1000, client))
    return found


def broken_of(figures: dict[tuple[str, str], list[tuple[float, float]]]) -> list[str]:
    """The calls and states with a request the hub or the client measured at `BOUND` or more (module docstring)."""
    broken = []
    for (call, state), found in figures.items():
        count = sum(1 for item in found if max(item) >= BOUND)
        if count:
            slowest = max(max(item) for item in found) * 1000
            broken.append(f"{call}, {state}: {count} of {len(found)} at the maximum or more, slowest {slowest:.1f} ms")
    return broken


def test_broken_of_names_every_request_at_the_bound_and_nothing_below() -> None:
    figures = {
        ("POST /v1/tasks", WARM): [(0.999 * BOUND, 0.999 * BOUND), (0.05, 0.06)],
        ("POST /v1/tasks", BEFORE): [(0.05, BOUND), (1.01 * BOUND, 0.02), (0.01, 0.01)],
    }
    assert broken_of(figures) == [
        "POST /v1/tasks, after a restart before the job: 2 of 3 at the maximum or more, slowest"
        f" {1.01 * BOUND * 1000:.1f} ms"
    ]


def _requests(
    keys: Keys, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> dict[tuple[str, str], list[tuple[float, float]]]:
    """The figures of the three series of each request (module docstring), each request checked by `_timed`."""
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    desk, ops = _desk(keys), keys.bill.meter.ops
    desk.online(keys.device, ROOM)
    desk.set_capacity(keys.device, ROOM)
    task, parent = desk.started()
    desk.walk(parent, "vm_assigning", "prompt_delivering", "working")
    keys.bill.scene.sessions[parent] = (task, desk.wg)
    judged = Judged(monkeypatch)

    def main_session() -> None:
        assert desk.create(keys.bill.scene.writer).status_code == 200

    def child_session() -> None:
        body = {**ops.request(parent, "subagent.request"), "child_model": "claude-fable-5-2"}
        response = ops.register(body)
        assert response.status_code == 200, response.text

    jobs_ms: list[float] = []

    def restarted() -> None:
        _started(keys)
        begun = time.perf_counter()
        assert _build(keys) >= 1
        jobs_ms.append((time.perf_counter() - begun) * 1000)
        _new_connections(keys)  # the job used the new connections: the request gets new ones again

    def cold() -> None:
        _started(keys)
        _new_connections(keys)  # as after the job: the pass of the start used the new connections

    routes = (("POST /v1/tasks", main_session), ("POST /v1/device/operations", child_session))
    figures: dict[tuple[str, str], list[tuple[float, float]]] = {}
    for name, call in routes:
        figures[(name, WARM)] = _timed(keys, call, lambda: None, caplog, judged)
        figures[(name, BEFORE)] = _timed(keys, call, cold, caplog, judged)
        figures[(name, AFTER)] = _timed(keys, call, restarted, caplog, judged)
    assert _stored(keys) == CANDIDATES
    print(
        "".join(
            f"\nE-87 {name}{' (subagent.request)' if name == 'POST /v1/device/operations' else ''}, {state}: hub"
            f" {max(hub for hub, _client in found) * 1000:.1f} ms, client"
            f" {max(client for _hub, client in found) * 1000:.1f} ms (slowest); hub ms"
            f" {[round(hub * 1000, 1) for hub, _client in found]}"
            for (name, state), found in figures.items()
        )
        + f"\nE-87 job access.candidate_rows (outside any request): ms {[round(ms, 1) for ms in jobs_ms]}"
    )
    return figures


@pytest.mark.timing
@pytest.mark.timeout(1200)
@pytest.mark.usefixtures("estate")
def test_the_requests_that_decide_an_access_answer_within_the_maximum_at_a_thousand_candidates(
    keys: Keys, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = broken_of(_requests(keys, caplog, monkeypatch))
    assert broken == [], f"at the maximum or more: {broken}"


@pytest.mark.parametrize("estate", [2], indirect=True, ids=["two owners"])
@pytest.mark.usefixtures("small", "estate")
def test_the_requests_that_decide_an_access_judge_no_verdict_also_after_a_restart(
    keys: Keys, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`_requests` in every test run: the main session's decision after `POST /v1/tasks` and the child's inside its
    registration both look at every candidate and take each verdict from its row."""
    _requests(keys, caplog, monkeypatch)
