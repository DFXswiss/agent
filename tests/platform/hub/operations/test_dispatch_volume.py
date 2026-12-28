"""E-87 / ADR-1191 for check H4c of `POST /v1/device/operations` (ADR-1259 section 3): the lookup of the task's
links in `hub.pr_link` probes the primary key once per tag, whatever the number of links, and each registration gets
its decision beside them.

`hub.pr_link` is seeded with `ROWS` links: the registering session's workgroup holds `WG_LINKS` of them, only
`OWN_LINKS` (10) of its own task, so a lookup that read the workgroup's links instead of probing per tag would show in
its plan; the other links lie in workgroups of `PER_WG`. Judged:

- the plan of the statement of `agent_hub.operations.dispatch.matched` (`dispatch.PROBE`) with 20 tags (the contract's
  most): it probes `pr_link_pkey` with the tag in the index condition, for a matching set of tags, a set of unknown
  tags and a set of the workgroup's links of another task alike; a filter drops at most the one row a probe found;
- the route: a new registration of a `github.comment` (no check H4c), a dispatch accepted with the matched tag, one
  refused because no tag is a link of the task, and the repetition of an accepted one;
- ADR-1478: the light check's lookup of the task's mode row (`dispatch.COORDINATED`, on an index of `hub.task_mode`),
  and the route for a light dispatch refused without the mode, one accepted with it, and the repetition of an accepted
  one.

No test here judges a time (ADR-3753). `HubTime`, `figures` and `timed` are the measuring helpers of
`test_readying_volume.py`.
"""

from __future__ import annotations

import re
import statistics
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import pytest
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from agent_hub.operations import dispatch
from tests.platform.hub import statement_budget
from tests.platform.hub.budget_classes import Seen, check, classify
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.operations.support import Ops, tag
from tests.platform.hub.operations.test_dispatch import body, link
from tests.platform.hub.quiet import quiet

ROWS = 3_000
WG_LINKS = 1_000
PER_WG = 1_000
OWN_LINKS = 10
RUNS = 200
BOUND_S = 0.100
OWN = tag("own-pull")
ROUTE = "/v1/device/operations"
REMOVED_RE = re.compile(r"Rows Removed by Filter: (\d+)")
SEEDED = ("hub.pr_link",)
"""The table `seed` fills, vacuumed and analyzed before its plans are read (`tests/platform/hub/quiet.py`)."""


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


@dataclass(frozen=True)
class Volume:
    """The seeded links (`seed`) and what the test reads of them: the task and session that register, the session's
    workgroup and 19 links of the workgroup of the other task."""

    task: str
    session: str
    wg: UUID
    workgroup: list[str]


@pytest.fixture
def volume(ops: Ops, migrated_db: HubDatabase) -> Volume:
    """The volume of the module docstring, loaded as the fixture's setup (`statement_budget.
    fixture_setup`): its bulk insert and the reads that check it are the test's own SQL, reported with the test; the
    requests of the hub that make the sessions and the link stay counted."""
    with statement_budget.fixture_setup("volume"):
        task, session = ops.session()
        other, other_session = ops.session()
        seed(ops, task, session, other, other_session, rows=ROWS, wg_links=WG_LINKS)
        wg = UUID(ops.scene.sessions[session][1])
        assert ops.desk.rows("SELECT count(*) FROM hub.pr_link") == [(ROWS,)]
        assert ops.desk.rows("SELECT count(*) FROM hub.pr_link WHERE wg_id = %s", wg) == [(WG_LINKS,)]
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
    quiet(migrated_db, *SEEDED)  # fresh statistics for the plans, whenever autovacuum comes
    return Volume(task, session, wg, workgroup)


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


def light_cases(ops: Ops, task: str, session: str, named: dict[str, Any]) -> None:
    """ADR-1478: the light check's lookup of the task's mode row (`dispatch.COORDINATED`, the primary key of
    `hub.task_mode`) and the registration of a light dispatch - refused for a task without the mode, accepted for one
    with it, and the repetition of an accepted one."""
    with ops.hub.pool.connection() as connection:
        plan = connection.execute("EXPLAIN (ANALYZE, BUFFERS) " + dispatch.COORDINATED, (UUID(task),)).fetchall()
        text = "\n".join(str(line[0]) for line in plan)
        print(f"plan of the light check:\n{text}")
        # an index scan (the primary key, or the partial index of the rows that are on), never a scan of the table
        assert "Index" in text, text
        assert "Seq Scan" not in text, text
    lit = {**named, "light": True}
    answer = ops.register(body(ops, session, lit)).json()
    assert answer["dispatch_pull"] == {"refused": dispatch.LIGHT}
    assert ops.scene.writer.browser.put(f"/v1/tasks/{task}/modes/coordinator", json={}).status_code == 200
    accepted = body(ops, session, lit)
    for _registration in ("new", "repeated"):
        assert ops.register(accepted).json()["dispatch_pull"] == {"tag": OWN}


def test_the_seed_is_fixture_setup_and_the_hub_stays_counted(
    classified: list[Seen], volume: Volume, ops: Ops
) -> None:
    """The statement budget reports the seed of `volume` and its checking reads as the fixture's setup, and counts every
    statement of the hub: the requests in the setup and the lookup of check H4c in the call (`budget_classes`)."""
    facts = dispatch.DispatchFacts(epoch=1, tags=[OWN], workflow="same")
    with ops.hub.pool.connection() as connection:
        assert dispatch.matched(connection, facts, wg_id=volume.wg, task_id=UUID(volume.task)) == OWN
    check(classified, "volume", ("INSERT INTO hub.pr_link", "SELECT tag FROM hub.pr_link", "SELECT count(*)"))
    assert any(entry.hub and not entry.in_call for entry in classified), classified  # the requests of the setup


def test_check_h4c_probes_the_links_by_tag_and_decides_each_registration(ops: Ops, volume: Volume) -> None:
    task, session, wg, workgroup = volume.task, volume.session, volume.wg, volume.workgroup
    others = [tag(f"other-{n}") for n in range(dispatch.MAX_TAGS - 1)]
    facts = dispatch.DispatchFacts(epoch=1, tags=[*others, OWN], workflow="same")

    with ops.hub.pool.connection() as connection:
        # the tag is part of every probe, for a matching set, a set of unknown tags and one of the workgroup's links of
        # another task alike: no row of the workgroup is read and dropped
        for tags in (facts.tags, others, [*workgroup, OWN]):
            text = probe_plan(connection, tags, wg, task)
            conditions = [line for line in text.splitlines() if "Index Cond" in line]
            assert conditions, text
            assert all("tag = given.tag" in line for line in conditions), text
            assert "pr_link_pkey" in text
            # at most the one row a probe found, when it is another task's link (a filter value is per loop)
            assert all(int(n) <= 1 for n in REMOVED_RE.findall(text)), text
            assert "Seq Scan on pr_link" not in text
            assert "Hash" not in text
        assert dispatch.matched(connection, facts, wg_id=wg, task_id=UUID(task)) == OWN

    named = {"epoch": 1, "tags": facts.tags, "workflow": "same"}
    assert ops.register(ops.request(session, "github.comment")).json() == {"state": "accepted"}
    accepted = body(ops, session, named)
    for _registration in ("new", "repeated"):
        assert ops.register(accepted).json()["dispatch_pull"] == {"tag": OWN}
    refused = ops.register(body(ops, session, {**named, "tags": others}))
    assert refused.json()["dispatch_pull"] == {"refused": "not_own"}
    light_cases(ops, task, session, named)
