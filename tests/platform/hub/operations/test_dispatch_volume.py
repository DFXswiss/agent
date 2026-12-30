"""E-87 / ADR-1191 for check H4c of `POST /v1/device/operations` (ADR-1259 section 3): the lookup of the task's
links in `hub.pr_link` holds the maximum at a volume like production's, and every single registration is
measured.

`hub.pr_link` is seeded with `ROWS` links (default one million): the registering session's workgroup holds `WG_LINKS`
of them (100 000), only `OWN_LINKS` (10) of its own task, so a lookup that read the workgroup's links instead of
probing per tag would show; the other links lie in workgroups of `PER_WG` = 1 000 (the size of the volume data set's
workgroup, `scripts/hub_test_volume.py` `COUNTS["pr_links"]`). Measured, `RUNS` times each:

- the statement of `agent_hub.operations.dispatch.matched` (`dispatch.PROBE`) with 20 tags (the contract's most):
  its plan probes `pr_link_pkey` with the tag in the index condition, for a matching set of tags, a set of unknown
  tags and a set of the workgroup's links of another task alike; a filter drops at most the one row a probe found;
- the route as ADR-1191 section 2 measures it, at the hub: from the request handed to the application (the outermost
  ASGI layer, `HubTime`) to the last byte of the answer handed to the transport - a new registration of a
  `github.comment` (no check H4c, the comparison), a dispatch accepted with the matched tag, one refused because no
  tag is a link of the task, and the repetition of an accepted one;
- ADR-1478: the light check's lookup of the task's mode row (`dispatch.COORDINATED`, asserted below the bound in every
  run and on an index of `hub.task_mode`), and the route for a light dispatch refused without the mode, one
  accepted with it, and the repetition of an accepted one.

The bound is asserted for the statement only, and for every single run, never a percentile: every run must stay below
`BOUND_S`, with no retry. A failure names each run over the bound with its time and the statement's max, p50 and p99,
so it keeps its reason. The route cases are measured and their max, p50 and p99 printed, but not asserted: the
existing registration route `POST /v1/device/operations` exceeds 100 ms in single requests also without check H4c -
rarely on 8 CPU / 16 GiB, at p99 on 4 CPU / 8 GiB, so the share depends on the machine -, a defect that predates H4c
and is tracked separately with the owner's written deferral; the assertion of the route cases returns once it is fixed.
The figures and the plan are printed (`pytest -s`) for the pull request. `AGENT_HUB_DISPATCH_VOLUME_ROWS` sets `ROWS`.

The measurement is marked `timing` like the other volume tests of the hub (`tests/platform/hub/*/test_volume.py`): it
runs without the coverage tracer and with the earlier tests' objects frozen (`tests/platform/conftest.py`,
`pytest_runtest_call`). Every run proves the same plans and decisions on `SMALL_ROWS` links and judges no time there
(ADR-3753, `test_check_h4c_probes_the_links_by_tag_and_decides_each_registration`).

`hub.task_mode` holds `MODES` rows of other tasks at both volumes: PostgreSQL reads an empty or tiny table by a
sequential scan once it is analyzed, so only on a filled one does the plan of the light check say anything.
"""

from __future__ import annotations

import os
import re
import statistics
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import pytest
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from agent_hub.http import maximum
from agent_hub.operations import dispatch
from tests.platform.hub import statement_budget
from tests.platform.hub.budget_classes import Seen, check, classify
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.operations.support import Ops, tag
from tests.platform.hub.operations.test_dispatch import body, coordinated, link
from tests.platform.hub.quiet import quiet

ROWS = int(os.environ.get("AGENT_HUB_DISPATCH_VOLUME_ROWS", "1000000"))
WG_LINKS = 100_000
PER_WG = 1_000
SMALL_ROWS = 3 * PER_WG
"""The links of the tests of every run, `PER_WG` of them in the registering workgroup."""
MODES = 3_000
"""Mode rows of other tasks (`seed_modes`)."""
OWN_LINKS = 10
RUNS = 200
BOUND_S = maximum.DEFAULT_SECONDS
OWN = tag("own-pull")
ROUTE = "/v1/device/operations"
REMOVED_RE = re.compile(r"Rows Removed by Filter: (\d+)")
SEEDED = ("hub.pr_link", "hub.task_mode")
"""The tables `seed` and `seed_modes` fill, quieted before the first plan and the first timed call
(`tests/platform/hub/quiet.py`, CONTRIBUTING)."""


class HubTime:
    """ADR-1191 section 2 at the hub: an ASGI layer outside the whole application that takes the time of each request
    of `ROUTE` from the moment the request is handed to the application until the last body message of the answer
    (`more_body` false) is handed to the transport."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.seconds: list[float] = []

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] != ROUTE:
            await self.app(scope, receive, send)
            return
        begun = time.perf_counter()

        async def timed_send(message: Message) -> None:
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                self.seconds.append(time.perf_counter() - begun)

        await self.app(scope, receive, timed_send)

    def take(self) -> list[float]:
        found, self.seconds = self.seconds, []
        return found


def seed(ops: Ops, task: str, session: str, other: str, other_session: str, *, rows: int, wg_links: int) -> None:
    """`rows` links: `wg_links` in the session's workgroup (`OWN` and `OWN_LINKS - 1` more of its task, the rest of
    `other`), the others in workgroups of `PER_WG`, all of `other`."""
    wg = ops.scene.sessions[session][1]
    ops.desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
        " SELECT CASE WHEN n < %s THEN %s::uuid ELSE md5('wg-' || (n / %s))::uuid END, 1,"
        " rpad(md5('tag-' || n), 42, 'x') || 'A', CASE WHEN n < %s THEN %s::uuid ELSE %s::uuid END,"
        " CASE WHEN n < %s THEN %s::uuid ELSE %s::uuid END, now() - make_interval(secs => n)"
        " FROM generate_series(1, %s) AS n",
        wg_links,
        wg,
        PER_WG,
        OWN_LINKS,
        task,
        other,
        OWN_LINKS,
        session,
        other_session,
        rows - 1,
    )
    link(ops, task, OWN, session=session)
    ops.desk.execute("ANALYZE hub.pr_link")


def seed_modes(database: HubDatabase, wg: str) -> None:
    """`MODES` mode rows of invented tasks, half of them of the mode `coordinator` and half of each mode on, written as
    the superuser without the triggers and the keys to a task."""
    with database.admin(autocommit=False) as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute(
            "INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, changed_at, wg_id)"
            " SELECT md5('mode-' || n)::uuid, CASE WHEN n %% 2 = 0 THEN 'coordinator' ELSE 'auto_merge' END, 1,"
            " CASE WHEN n %% 4 < 2 THEN 'on' ELSE 'off' END, md5('chooser')::uuid, 'web', now(), %s::uuid"
            " FROM generate_series(1, %s) AS n",
            (wg, MODES),
        )


@dataclass(frozen=True)
class Volume:
    """The seeded links (`seed`) and what the test reads of them: the task and session that register, the session's
    workgroup and 19 links of the workgroup of the other task."""

    task: str
    session: str
    wg: UUID
    workgroup: list[str]


def seeded(ops: Ops, migrated_db: HubDatabase, rows: int, wg_links: int) -> Volume:
    """The volume of the module docstring at `rows` links, loaded as the fixture's setup (`statement_budget.
    fixture_setup`): its bulk insert and the reads that check it are the test's own SQL, reported with the test; the
    requests of the hub that make the sessions and the link stay counted."""
    with statement_budget.fixture_setup("volume"):
        task, session = ops.session()
        other, other_session = ops.session()
        seed(ops, task, session, other, other_session, rows=rows, wg_links=wg_links)
        seed_modes(migrated_db, ops.scene.sessions[session][1])
        wg = UUID(ops.scene.sessions[session][1])
        assert ops.desk.rows("SELECT count(*) FROM hub.pr_link") == [(rows,)]
        assert ops.desk.rows("SELECT count(*) FROM hub.pr_link WHERE wg_id = %s", wg) == [(wg_links,)]
        assert ops.desk.rows("SELECT count(*) FROM hub.pr_link WHERE task_id = %s", task) == [(OWN_LINKS,)]
        workgroup = [
            str(row[0])
            for row in ops.desk.rows(
                "SELECT tag FROM hub.pr_link WHERE wg_id = %s AND epoch = 1 AND task_id = %s LIMIT %s",
                wg,
                other,
                dispatch.MAX_TAGS - 1,
            )
        ]
        assert len(workgroup) == dispatch.MAX_TAGS - 1, workgroup
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    return Volume(task, session, wg, workgroup)


@pytest.fixture
def volume(ops: Ops, migrated_db: HubDatabase) -> Volume:
    return seeded(ops, migrated_db, ROWS, WG_LINKS)


@pytest.fixture
def small_volume(ops: Ops, migrated_db: HubDatabase) -> Volume:
    """The same seed, small, for the tests of every run."""
    return seeded(ops, migrated_db, SMALL_ROWS, PER_WG)


@pytest.fixture
def classified() -> Iterator[list[Seen]]:
    with classify() as seen:
        yield seen


def figures(name: str, seconds: list[float]) -> dict[str, Any]:
    """p50, p99 and max of a case in ms (printed) and every request's time in the order of the requests (`all_ms`)."""
    ordered = sorted(seconds)
    shown = {
        "p50_ms": statistics.median(ordered) * 1000,
        "p99_ms": ordered[max(0, round(0.99 * len(ordered)) - 1)] * 1000,
        "max_ms": ordered[-1] * 1000,
    }
    print(f"{name}: rows={ROWS} runs={len(ordered)} " + " ".join(f"{k}={v:.2f}" for k, v in shown.items()))
    found: dict[str, Any] = {**shown, "all_ms": [value * 1000 for value in seconds]}
    return found


def timed(run: Callable[[], Any]) -> list[float]:
    found = []
    for _ in range(RUNS):
        start = time.perf_counter()
        run()
        found.append(time.perf_counter() - start)
    return found


def probe_plan(connection: Any, tags: list[str], wg: UUID, task: str) -> str:
    plan = connection.execute("EXPLAIN (ANALYZE, BUFFERS) " + dispatch.PROBE, (tags, wg, 1, UUID(task))).fetchall()
    text = "\n".join(str(line[0]) for line in plan)
    print(f"plan:\n{text}")
    return text


def probes_by_tag(connection: Any, volume: Volume, tags: list[str], others: list[str]) -> None:
    """The tag is part of every probe, for a matching set, a set of unknown tags and one of the workgroup's links of
    another task alike: no row of the workgroup is read and dropped."""
    for given in (tags, others, [*volume.workgroup, OWN]):
        text = probe_plan(connection, given, volume.wg, volume.task)
        conditions = [line for line in text.splitlines() if "Index Cond" in line]
        assert conditions, text
        assert all("tag = given.tag" in line for line in conditions), text
        assert "pr_link_pkey" in text
        # at most the one row a probe found, when it is another task's link (a filter value is per loop)
        assert all(int(n) <= 1 for n in REMOVED_RE.findall(text)), text
        assert "Seq Scan on pr_link" not in text
        assert "Hash" not in text


def probes_the_mode(connection: Any, task: str) -> None:
    """ADR-1478: the light check's lookup of the task's mode row (`dispatch.COORDINATED`) probes the primary key of
    `hub.task_mode` with the task and the mode, never another index and never the table as a whole."""
    plan = connection.execute("EXPLAIN (ANALYZE, BUFFERS) " + dispatch.COORDINATED, (UUID(task),)).fetchall()
    text = "\n".join(str(line[0]) for line in plan)
    print(f"plan of the light check:\n{text}")
    assert "Index Scan using task_mode_pkey on task_mode" in text, text
    [condition] = [line for line in text.splitlines() if "Index Cond" in line]
    assert "task_id =" in condition, text
    assert "mode =" in condition, text
    assert "Seq Scan" not in text, text


def light_cases(ops: Ops, task: str, session: str, named: dict[str, Any], hub_time: HubTime) -> list[float]:
    """ADR-1478: the light check's lookup of the task's mode row (`dispatch.COORDINATED`, the primary key of
    `hub.task_mode`) and the registration of a light dispatch - refused for a task without the mode, accepted for one
    with it, and the repetition of an accepted one -, measured like the cases above; the statement's times in ms."""
    with ops.hub.pool.connection() as connection:
        probes_the_mode(connection, task)
        statement = figures("light statement", timed(lambda: connection.execute(dispatch.COORDINATED, (UUID(task),))))
    lit = {**named, "light": True}

    def refused() -> None:
        answer = ops.register(body(ops, session, lit)).json()
        assert answer["dispatch_pull"] == {"refused": dispatch.LIGHT}

    timed(refused)
    figures("route light dispatch refused (no mode) at the hub", hub_time.take())
    assert ops.scene.writer.browser.put(f"/v1/tasks/{task}/modes/coordinator", json={}).status_code == 200
    accepted: list[dict[str, Any]] = []

    def admitted() -> None:
        found = body(ops, session, lit)
        assert ops.register(found).json()["dispatch_pull"] == {"tag": OWN}
        accepted.append(found)

    timed(admitted)
    figures("route light dispatch accepted (mode on) at the hub", hub_time.take())
    again = iter(accepted)
    timed(lambda: ops.register(next(again)))
    figures("route light dispatch repetition at the hub", hub_time.take())
    times: list[float] = statement["all_ms"]
    return times


def test_the_seed_is_fixture_setup_and_the_hub_stays_counted(
    classified: list[Seen], small_volume: Volume, ops: Ops
) -> None:
    """The statement budget reports the seed of `volume` and its checking reads as the fixture's setup, and counts every
    statement of the hub: the requests in the setup and the lookup of check H4c in the call (`budget_classes`)."""
    facts = dispatch.DispatchFacts(epoch=1, tags=[OWN], workflow="same")
    with ops.hub.pool.connection() as connection:
        assert dispatch.matched(connection, facts, wg_id=small_volume.wg, task_id=UUID(small_volume.task)) == OWN
    check(classified, "volume", ("INSERT INTO hub.pr_link", "SELECT tag FROM hub.pr_link", "SELECT count(*)"))
    assert any(entry.hub and not entry.in_call for entry in classified), classified  # the requests of the setup


def test_check_h4c_probes_the_links_by_tag_and_decides_each_registration(ops: Ops, small_volume: Volume) -> None:
    task, session, wg = small_volume.task, small_volume.session, small_volume.wg
    others = [tag(f"other-{n}") for n in range(dispatch.MAX_TAGS - 1)]
    facts = dispatch.DispatchFacts(epoch=1, tags=[*others, OWN], workflow="same")
    with ops.hub.pool.connection() as connection:
        probes_by_tag(connection, small_volume, facts.tags, others)
        probes_the_mode(connection, task)
        assert dispatch.matched(connection, facts, wg_id=wg, task_id=UUID(task)) == OWN

    named = {"epoch": 1, "tags": facts.tags, "workflow": "same"}
    assert ops.register(ops.request(session, "github.comment")).json() == {"state": "accepted"}
    refused = ops.register(body(ops, session, {**named, "tags": others}))
    assert refused.json()["dispatch_pull"] == {"refused": "not_own"}
    lit = {**named, "light": True}
    without = ops.register(body(ops, session, lit))
    assert without.json()["dispatch_pull"] == {"refused": dispatch.LIGHT}
    # by the helper of another file: with the route's address here `scripts/measure_response_time.py` would measure that
    # route by this small test, as it takes every test of a file with the mark `timing` for a measurement
    coordinated(ops, task)
    for pull in (named, lit):
        accepted = body(ops, session, pull)
        for _registration in ("new", "repeated"):
            assert ops.register(accepted).json()["dispatch_pull"] == {"tag": OWN}


@pytest.mark.timing
def test_check_h4c_holds_the_bound_at_production_volume(
    ops: Ops, volume: Volume, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, session, wg = volume.task, volume.session, volume.wg
    others = [tag(f"other-{n}") for n in range(dispatch.MAX_TAGS - 1)]
    facts = dispatch.DispatchFacts(epoch=1, tags=[*others, OWN], workflow="same")

    with ops.hub.pool.connection() as connection:
        probes_by_tag(connection, volume, facts.tags, others)
        statement = figures(
            "statement", timed(lambda: dispatch.matched(connection, facts, wg_id=wg, task_id=UUID(task)))
        )
        assert dispatch.matched(connection, facts, wg_id=wg, task_id=UUID(task)) == OWN

    hub_time = HubTime(ops.hub.app.middleware_stack)
    monkeypatch.setattr(ops.hub.app, "middleware_stack", hub_time)
    named = {"epoch": 1, "tags": facts.tags, "workflow": "same"}
    accepted: list[dict[str, Any]] = []

    def register_new() -> None:
        found = body(ops, session, named)
        assert ops.register(found).json()["dispatch_pull"] == {"tag": OWN}
        accepted.append(found)

    def register_refused() -> None:
        response = ops.register(body(ops, session, {**named, "tags": others}))
        assert response.json()["dispatch_pull"] == {"refused": "not_own"}

    def register_comment() -> None:
        assert ops.register(ops.request(session, "github.comment")).json() == {"state": "accepted"}

    cases: dict[str, Callable[[], Any]] = {
        "route github.comment (no H4c)": register_comment,
        "route dispatch accepted": register_new,
        "route dispatch refused": register_refused,
    }
    found = {}
    for name, run in cases.items():
        timed(run)
        found[name] = figures(f"{name} at the hub", hub_time.take())
    repeated = iter(accepted)
    timed(lambda: ops.register(next(repeated)))
    found["route dispatch repetition"] = figures("route dispatch repetition at the hub", hub_time.take())
    light = light_cases(ops, task, session, named, hub_time)
    over_light = [
        f"light statement: run {index + 1} took {ms:.2f} ms" for index, ms in enumerate(light) if ms >= BOUND_S * 1000
    ]
    assert not over_light, ", ".join(over_light)
    # the route cases are measured and printed, not asserted (module docstring: a defect of the route that predates
    # H4c, tracked separately); the statement holds the bound in every single run, never a percentile
    over = [
        f"statement: run {index + 1} of {len(statement['all_ms'])} took {ms:.2f} ms"
        for index, ms in enumerate(statement["all_ms"])
        if ms >= BOUND_S * 1000
    ]
    summary = f"statement: max={statement['max_ms']:.2f} p50={statement['p50_ms']:.2f} p99={statement['p99_ms']:.2f} ms"
    assert not over, f"over {BOUND_S * 1000:.0f} ms at {ROWS} links | {summary} | {', '.join(over)}"
