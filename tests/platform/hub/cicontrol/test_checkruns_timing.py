"""The statements of the reports of the hub's CI controller (timing, ADR-1191): each stays within the maximum on every
single call, on a real PostgreSQL, at the volume `test_cistatus_timing._seed` makes, a multiple of the real one.

Seeded beside it: a head of the hub's queue for each of the `PULLS` open and `CLOSED` closed pull requests, with
`CHECKS` checks and `REPORTS` check runs of each name; the open ones are unsettled, one read takes `HEADS` of them, and
each of their checks waits in the queue with a reason for each of `DEVICES` devices.
The mirror holds every one of those check runs, `WAITING` entries of the light checks that wait for good, and `LEFT`
check runs a device's controller left unfinished on heads that are over; the ledger holds `GAPS` lost deliveries,
and `BACKLOG` stored ones wait for the projector.

Measured, each call and never an average: the statements of `statuses` and of `checkruns` (their `STATEMENTS`), and
those of the merge bases (`agent_hub.pulls.mergebase`) and of the download links (`store`)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.cicontrol import checkruns, statuses, store
from agent_hub.dfx_app import ci_checks, display
from agent_hub.ghmirror import cireports
from agent_hub.prflow import checkrun, cistatus
from agent_hub.pulls import mergebase
from tests.platform.hub.conftest import FixedClock, HubDatabase
from tests.platform.hub.prflow.test_cistatus_timing import CLOSED, FULL_NAME, ORG, PULLS, SEEDED, SHA, _each_call, _seed
from tests.platform.hub.quiet import quiet

HEADS = statuses.HEADS
CHECKS, REPORTS = 2, 3
WAITING = 50_000
LEFT = 200
GAPS = 20_000
BACKLOG = 50_000
DEVICES = 50
PLACED = 200
"""Checks placed on one device at once: far more than any device has cores for."""
NAMES = ("agent/check-1", "agent/check-2", "agent/ci")
HEAD_ID = "('01940000-0000-7000-8000-' || lpad(to_hex({}), 12, '0'))::uuid"
CI_TABLES = (
    "hub.ci_head",
    "hub.ci_check",
    "hub.ci_placement",
    "hub.ci_report",
    "hub.core_check",
    "hub.gh_check_run",
    "hub.gh_delivery_gap",
)


def _controller(owner: psycopg.Connection[Any], repo: UUID, clock: FixedClock) -> None:
    now, total = clock(), PULLS + CLOSED
    head = HEAD_ID.format("n")
    owner.execute("SET LOCAL session_replication_role = replica")  # the heads need no session here
    owner.execute(
        "INSERT INTO hub.ci_head (id, org_id, repo_id, number, head_sha, base, digest, wg_id, task_id, session_id,"
        f" priority, state, reason, post_after, settled_at, created_at, ended_at) SELECT {head}, %s, %s, n, "
        + SHA
        + ", 'develop', '0123456789ab', gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), 2,"
        " CASE WHEN n > %s THEN 'ended' ELSE 'open' END, CASE WHEN n > %s THEN 'closed' END, %s,"
        " CASE WHEN n > %s THEN %s::timestamptz END, %s, CASE WHEN n > %s THEN %s::timestamptz END"
        " FROM generate_series(1, %s::integer) AS n",
        (ORG, repo, PULLS, PULLS, now, PULLS, now, now, PULLS, now, total),
    )
    # `HEADS` of the open ones go on under a new definition; the head before is over
    owner.execute(
        "INSERT INTO hub.ci_head (id, org_id, repo_id, number, head_sha, base, digest, wg_id, task_id, session_id,"
        " priority, state, reason, post_after, settled_at, created_at, ended_at) SELECT gen_random_uuid(), org_id,"
        " repo_id, number, head_sha, base, 'ba9876543210', wg_id, task_id, session_id, priority, 'ended', 'definition',"
        " %s, %s, created_at, %s FROM hub.ci_head WHERE number <= %s",
        (now, now, now, HEADS),
    )
    owner.execute(
        "INSERT INTO hub.ci_check (id, head_id, org_id, name, place, command, cwd, cpus, timeout_seconds, n, attempt,"
        f" held, state, not_before, duration_ms, created_at, ended_at) SELECT gen_random_uuid(), {head}, %s,"
        " 'check-' || k, k, 'make check', '.', 1, 600, 1, 1, false, 'passed', %s, 1000, %s, %s"
        " FROM generate_series(1, %s::integer) AS n, generate_series(1, %s::integer) AS k",
        (ORG, now, now, now, total, CHECKS),
    )
    # each check of the open heads with a request that waits and the reasons of `DEVICES` devices
    waits = {
        "why": "room",
        "devices": {str(UUID(int=index)): "memory" for index in range(DEVICES)},
        "since": now.isoformat(),
        "judged": now.isoformat(),
    }
    owner.execute(
        "INSERT INTO hub.ci_placement (id, check_id, session_id, wg_id, cpus, priority, state, created_at, waits)"
        " SELECT gen_random_uuid(), c.id, h.session_id, h.wg_id, c.cpus, 2, 'requested', %s, %s"
        " FROM hub.ci_check c JOIN hub.ci_head h ON h.id = c.head_id WHERE h.state = 'open'",
        (now, Jsonb(waits)),
    )
    # the check runs of each name: the newest is unfinished on the open heads, the ones before it ended
    ident = "100000000 + n * 100 + k * 10 + r"
    owner.execute(
        "INSERT INTO hub.ci_report (id, head_id, org_id, name, n, check_run_id, phase, said, asked_at, ended_at)"
        f" SELECT gen_random_uuid(), {head}, %s, (%s::text[])[k], r, {ident},"
        " CASE WHEN r = %s AND n <= %s THEN 'in_progress' ELSE 'completed' END, 'pending [0123456789ab] running', %s,"
        " CASE WHEN r = %s AND n <= %s THEN NULL ELSE %s::timestamptz END FROM generate_series(1, %s::integer) AS n,"
        " generate_series(1, 3) AS k, generate_series(1, %s::integer) AS r",
        (ORG, list(NAMES), REPORTS, PULLS, now, REPORTS, PULLS, now, total, REPORTS),
    )
    mirrored = (
        "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, suite_id, app_id, app_slug, status,"
        " conclusion, owner, fact_digest, seq, as_of, written_at, source) SELECT "
    )
    own = display.app()[0]
    owner.execute(
        mirrored + f"{ident}, 70, " + SHA + ", (%s::text[])[k], n, %s, 'dfx-agent', CASE WHEN r = %s AND n <= %s THEN"
        " 'in_progress' ELSE 'completed' END, CASE WHEN r = %s AND n <= %s THEN NULL ELSE 'success' END,"
        " 'invented-org', sha256(n::text::bytea), 1, %s, %s, 'delivery' FROM generate_series(1, %s::integer) AS n,"
        " generate_series(1, 3) AS k, generate_series(1, %s::integer) AS r",
        (list(NAMES), own, REPORTS, PULLS, REPORTS, PULLS, now, now, total, REPORTS),
    )
    for name, first, count in ((cistatus.CONTEXT, 1_000_001, WAITING), (NAMES[0], 2_000_001, LEFT)):
        owner.execute(
            mirrored + "n, 70, " + SHA + ", %s, n, %s, 'dfx-agent', 'queued', NULL, 'invented-org',"
            " sha256(n::text::bytea), 1, %s, %s, 'delivery' FROM generate_series(%s::integer, %s::integer) AS n",
            (name, own, now - timedelta(days=1), now, first, first + count - 1),
        )
    owner.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, conclusion, github_id, read_at)"
        " SELECT gen_random_uuid(), %s, %s, " + SHA + ", 'status', (%s::text[])[k], 'completed', 'success',"
        " n * 10 + k, %s FROM generate_series(1, %s::integer) AS n, generate_series(1, 3) AS k",
        (ORG, repo, list(NAMES), now, total),
    )
    owner.execute(
        "INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at,"
        " repository_id) SELECT 'app:1', 'lost-' || n, 'check_run', 0, 'failed', %s::timestamptz - make_interval("
        "secs => n - 1), %s, 70 FROM generate_series(1, %s::integer) AS n",
        (now, now, GAPS),
    )
    owner.execute(
        "INSERT INTO hub.github_delivery_raw (seq, delivery_id, hook_id, event, repository, headers, body, size,"
        " digest, received_at) SELECT n, 'waits-' || n, gen_random_uuid(), 'check_run', 'invented-org/other', '{}',"
        " '\\x7b7d', 2, sha256('\\x7b7d'), %s FROM generate_series(1000001, 1000000 + %s::integer) AS n",
        (now, BACKLOG),
    )
    owner.execute(
        "INSERT INTO hub.gh_hook_health(hook, kind, created_at, updated_at, compared_at)"
        " VALUES ('app:1', 'app', %s, %s, %s)",
        (now, now, now),
    )


@pytest.mark.timing
def test_every_statement_of_the_reports_stays_within_the_maximum(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], clock: FixedClock, migrated_db: HubDatabase
) -> None:
    repo = _seed(owner, clock)
    with migrated_db.admin() as admin, admin.transaction():
        _controller(admin, repo, clock)
    quiet(migrated_db, *SEEDED, *CI_TABLES)
    now, timed = clock(), set()

    def fetched(statement: str, params: Any) -> list[Any]:
        timed.add(statement)
        return writer.execute(statement, params).fetchall()

    def plan(statement: str, params: Any) -> str:
        return " ".join(str(row[0]) for row in writer.execute("EXPLAIN " + statement, params).fetchall())

    # what one read takes of the most heads, from the start and behind the first page
    due = (now, *statuses.FIRST, HEADS)
    page = fetched(statuses._DUE, due)
    heads = [row[0] for row in page]
    assert len(heads) == HEADS
    _each_call("the heads that are due", lambda: fetched(statuses._DUE, due))
    behind = (now, page[-1][10], page[-1][0], HEADS)
    later = {row[0] for row in fetched(statuses._DUE, behind)}
    assert (len(later), later & set(heads)) == (HEADS, set())
    _each_call("the heads behind the first page", lambda: fetched(statuses._DUE, behind))
    said = {"why": "room", "since": now.isoformat(), "judged": now.isoformat()}  # read without the devices
    assert all(row[-1] == said for row in fetched(statuses._CHECKS, (heads,)))
    over = [row[0] for row in fetched("SELECT id FROM hub.ci_head WHERE reason = 'definition'", ())]
    timed.clear()
    timed.add(statuses._DUE)
    for label, statement, params, rows in (
        ("what a new definition names", statuses._NAMED, (over,), HEADS),
        ("their checks", statuses._CHECKS, (heads,), HEADS * CHECKS),
        ("their check runs", checkruns.RUNS, (heads,), HEADS * len(NAMES)),
        ("the statuses on them", statuses._STANDING, {"heads": heads}, HEADS * len(NAMES)),
    ):
        assert len(fetched(statement, params)) == rows
        _each_call(label, lambda statement=statement, params=params: fetched(statement, params))  # type: ignore[misc]

    asked = {
        "app": display.app()[0], "others": [*ci_checks.OTHERS, "agent/approval"], "repos": [FULL_NAME],
        "silent": now, "patient": now - checkruns.PATIENCE, "tried": [], "limit": checkruns.PAGE,
    }  # fmt: skip
    left = fetched(checkruns._LEFT, asked)
    assert (len(left), {row[4] for row in left}) == (checkruns.PAGE, {NAMES[0]})
    assert "gh_check_run_ci_open" in plan(checkruns._LEFT, asked)
    _each_call("the check runs a controller left", lambda: fetched(checkruns._LEFT, asked))
    # and none: every open one is read and is the hub's own
    none = {**asked, "tried": list(range(2_000_001, 2_000_001 + LEFT))}
    assert fetched(checkruns._LEFT, none) == []
    _each_call("no check run left", lambda: fetched(checkruns._LEFT, none))

    # behind the projector wait far more deliveries than the statement looks at, and the ledger names lost ones
    lost = {
        "head": heads[0], "app": display.app()[0], "name": NAMES[0], "since": now - cireports.SKEW,
        "phase": "completed", "conclusion": "failure",
        "sha": writer.execute("SELECT head_sha FROM hub.ci_head WHERE id = %s", (heads[0],)).fetchall()[0][0],
        **cireports.whole(now),
    }  # fmt: skip
    assert [tuple(row) for row in fetched(checkruns._FIND, lost)] == [(None, False, now)]
    used = plan(checkruns._FIND, lost)
    assert all(key in used for key in ("gh_check_run_head", "gh_delivery_gap_lost", "github_delivery_raw_pkey")), used
    _each_call("the check run of an unanswered creation", lambda: fetched(checkruns._FIND, lost))

    counter = iter(range(REPORTS + 1, 10_000))

    def reported() -> None:
        """A creation stored before it is sent, sent again and answered."""
        timed.update((checkruns._ASK, checkruns._ASK_AGAIN, checkruns._KEEP))
        n = next(counter)
        said = {"id": UUID(int=n), "head": heads[0], "org": ORG, "name": NAMES[0], "n": n, "phase": "queued"}
        said |= {"said": "pending [0123456789ab] queued", "now": now, "failure": checkrun.SENDING}
        for statement in (checkruns._ASK, checkruns._ASK_AGAIN):
            with writer.transaction():
                assert writer.execute(statement, said).fetchone() is not None
        with writer.transaction():
            writer.execute(checkruns._KEEP, {**said, "ident": n, "ended": None, "failure": None})

    _each_call("the three stores of a creation", reported)
    assert timed == {*statuses.STATEMENTS, *checkruns.STATEMENTS}


@pytest.mark.timing
def test_every_statement_of_the_merge_bases_and_links_stays_within_the_maximum(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], clock: FixedClock, migrated_db: HubDatabase
) -> None:
    """The same volume, where every open head lacks its merge base and all their checks wait; `PLACED` checks stand on
    one device. The read of its orders is the one of `GET /v1/device/state`."""
    repo = _seed(owner, clock)
    device, now = UUID(int=1), clock()
    with migrated_db.admin() as admin, admin.transaction():
        _controller(admin, repo, clock)
        admin.execute(
            "UPDATE hub.ci_check c SET state = 'queued', duration_ms = NULL, ended_at = NULL FROM hub.ci_head h"
            " WHERE h.id = c.head_id AND h.state = 'open'"
        )
        admin.execute(
            "UPDATE hub.ci_placement SET state = 'placed', target_id = %s, placed_at = %s, memory_mib = 2048,"
            " waits = NULL"
            " WHERE id IN (SELECT id FROM hub.ci_placement ORDER BY id LIMIT %s)",
            (device, now, PLACED),
        )
    quiet(migrated_db, *SEEDED, *CI_TABLES)

    found = mergebase.due(writer, [repo])
    assert len(found) == PULLS
    _each_call("the heads without a merge base", lambda: mergebase.due(writer, [repo]))
    heads = iter(found)
    _each_call("the merge base of a head", lambda: mergebase.keep(writer, next(heads).id, "b" * 40))
    writer.execute(
        "UPDATE hub.ci_head h SET base_sha = %s FROM hub.ci_check c JOIN hub.ci_placement p ON p.check_id = c.id"
        " WHERE c.head_id = h.id AND p.state = 'placed' AND h.base_sha IS NULL",
        ("b" * 40,),
    )
    unlinked = store.without_link(writer, now)
    assert len(unlinked) == PLACED
    assert {item.base for item in unlinked} == {"b" * 40}
    _each_call("the placed checks without a link", lambda: store.without_link(writer, now))
    checks, links = iter(unlinked), store.Links("https://head.invented.example", "https://base.invented.example")
    _each_call("the links of a check", lambda: store.keep_link(writer, next(checks), links, now))
    assert len(store.device_orders(writer, device)) == PLACED
    _each_call("the orders of a device", lambda: store.device_orders(writer, device))
    again = iter(found)
    _each_call("the merge base given up for a new read", lambda: store._renew_base(writer, next(again).id, now))

    # the same checks with the link of their head alone, as a hub from before the merge base left them
    writer.execute(
        "UPDATE hub.ci_check c SET url = %s, url_at = %s, base_url = NULL FROM hub.ci_placement p"
        " WHERE p.check_id = c.id AND p.state = 'placed'",
        (links.url, now),
    )
    lacking = store.without_link(writer, now)
    assert len(lacking) > PLACED // 2
    waiting = iter(lacking)

    def released() -> None:
        check = next(waiting).check
        assert store.give_up_link(writer, check, now, now) == str(device)
        rows = writer.execute("SELECT state, reason FROM hub.ci_placement WHERE check_id = %s", (check,)).fetchall()
        assert [tuple(row) for row in rows] == [("gone", store.NO_LINK)]

    _each_call("a check without a link released from its device", released)
    _each_call("the orders from before the merge base replaced", lambda: store.replace_former(writer, now))
    while store.replace_former(writer, now):
        pass
    assert store.without_link(writer, now) == []
    _each_call("no order from before the merge base", lambda: store.replace_former(writer, now))
