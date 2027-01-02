"""U-HUB-merging (timing, ADR-1191 section 6, ADR-1660 section 4): the statements with which every pass of the job
`merging.execute` settles the requests that wait for the hub's facts (`executor._settle_waiting`) and takes back the
leases that ran out (`executor._EXPIRED`) stay below the maximum on every call over a backlog of 300,000 ordinary queued
requests, and read only the waiting ones (Review 2 of #4445 at 3f45d4e5, finding 1: the pass of the stopped requests
grouped the whole ordinary backlog before its limit, on every pass, also when nothing was stopped).

The volume: 300,000 ordinary queued requests of one organization - 200,000 on one base of one repository, the rest on
100 further bases - 50 of whose bases a running request with a live lease holds; 1,000 ended ones; 25 requests that wait
for the hub's facts after a refusal that may hide a merge (`executor.WAITING`), 20 on bases of their own, 5 on the base
of the 200,000, every other one stopped by a cancel; 20 running requests whose lease ran out, every fourth marked by a
cancel; 20 queued requests with an attempt (`executor.TRIED`, follow-up of #4452). The plan of each
statement of `_settle_waiting` must use the partial index `merge_request_waiting` and never read `hub.merge_request`
whole (`Seq Scan`), so its cost follows the number of waiting requests and not the backlog; each of `CALLS` calls of
every statement stays below the maximum (ADR-1191 section 1), the 99th percentile and the median printed only as an
aid."""

from __future__ import annotations

import time
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest

from agent_hub.merging import executor, requests
from agent_hub.personacts import settle
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.quiet import quiet

V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
ORG = UUID("01a2c47a-0000-7000-8000-00000000a001")
NOW = datetime(2026, 12, 30, 12, tzinfo=UTC)
BACKLOG = 300_000
CALLS = 50
_COLUMNS = (
    "id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id, origin, grant_id, policy_version,"
    " idempotency_key, state"
)
VOLUME = f"""
INSERT INTO hub.merge_request ({_COLUMNS}, created_at, updated_at)
SELECT {V7}, %(org)s, {V7}, 'dfxswiss/backlog', n, CASE WHEN n <= 200000 THEN 'develop' ELSE 'b-' || (n %% 100) END,
  repeat('a', 40), 'user', {V7}, 'api', {V7}, 'v1', 'backlog-' || n, 'queued',
  %(now)s - make_interval(secs => n), %(now)s FROM generate_series(1, {BACKLOG}) n;
INSERT INTO hub.merge_request ({_COLUMNS}, lease_until, claim_id, created_at, updated_at)
SELECT {V7}, %(org)s, {V7}, 'dfxswiss/backlog', 400000 + n, 'b-' || n, repeat('a', 40), 'user', {V7}, 'api', {V7},
  'v1', 'running-' || n, 'running', %(now)s + interval '1 minute', {V7}, %(now)s, %(now)s
  FROM generate_series(0, 49) n;
INSERT INTO hub.merge_request ({_COLUMNS}, reason, cancel_requested, lease_until, claim_id, created_at, updated_at)
SELECT {V7}, %(org)s, {V7}, 'dfxswiss/expired', n, 'e-' || n, repeat('a', 40), 'user', {V7}, 'api', {V7}, 'v1',
  'expired-' || n, 'running', CASE WHEN n %% 2 = 0 THEN 'merge_unconfirmed' END, n %% 4 = 1,
  %(now)s - interval '1 minute', {V7}, %(now)s, %(now)s FROM generate_series(1, 20) n;
INSERT INTO hub.merge_request ({_COLUMNS}, reason, attempts, created_at, updated_at)
SELECT {V7}, %(org)s, {V7}, 'dfxswiss/tried', n, 't-' || n, repeat('a', 40), 'user', {V7}, 'api', {V7}, 'v1',
  'tried-key-' || n, 'queued', 'lease_expired', 1, %(now)s - make_interval(secs => 3000 + n), %(now)s
  FROM generate_series(1, 20) n;
INSERT INTO hub.merge_request ({_COLUMNS}, merge_sha, created_at, updated_at, ended_at)
SELECT {V7}, %(org)s, {V7}, 'dfxswiss/ended', n, 'develop', repeat('a', 40), 'user', {V7}, 'api', {V7}, 'v1',
  'merged-' || n, 'merged', repeat('c', 40), %(now)s, %(now)s, %(now)s FROM generate_series(1, 1000) n;
INSERT INTO hub.merge_request ({_COLUMNS}, reason, cancel_requested, unconfirmed_at, created_at, updated_at)
SELECT {V7}, %(org)s, {V7}, 'dfxswiss/waiting', n, 'w-' || n, repeat('a', 40), 'user', {V7}, 'api', {V7}, 'v1',
  'waiting-' || n, 'queued', 'merge_unconfirmed', n %% 2 = 0, %(now)s - interval '5 minutes',
  %(now)s - make_interval(secs => 1000 + n), %(now)s FROM generate_series(1, 20) n;
INSERT INTO hub.merge_request ({_COLUMNS}, reason, cancel_requested, unconfirmed_at, created_at, updated_at)
SELECT {V7}, %(org)s, {V7}, 'dfxswiss/backlog', 500000 + n, 'develop', repeat('a', 40), 'user', {V7}, 'api', {V7},
  'v1', 'waiting-backlog-' || n, 'queued', 'merge_unconfirmed_workflows', n %% 2 = 0, %(now)s - interval '5 minutes',
  %(now)s - make_interval(secs => 2000 + n), %(now)s FROM generate_series(1, 5) n
"""


MANY = f"""
INSERT INTO hub.merge_request ({_COLUMNS}, reason, unconfirmed_at, created_at, updated_at)
SELECT {V7}, %(org)s, {V7}, 'dfxswiss/many', n, 'develop', repeat('a', 40), 'user', {V7}, 'api', {V7}, 'v1',
  'many-waiting-' || n, 'queued', 'merge_unconfirmed', %(now)s, %(now)s - make_interval(secs => n), %(now)s
  FROM generate_series(1, {executor.WAITING_PER_BASE}) n
"""
"""As many waiting requests of one base as one claim looks at, none of which the hub's facts settle."""


def _looks(owner: psycopg.Connection[Any], writer: psycopg.Connection[Any]) -> list[float]:
    """The time of each transaction of a claim over `MANY` (`executor._claim_next`), of 20 claims in a row: it holds the
    rows it looked at until its end, so a cancel of one of them waits for it at most (follow-up of #5402)."""
    owner.execute(MANY, {"org": ORG, "now": NOW})
    pool = cast(Any, SimpleNamespace(connection=lambda: nullcontext(writer)))
    durations: list[float] = []
    for call in range(20):
        now = NOW + timedelta(seconds=(executor.FACTS_RECHECK_SECONDS + 1) * call)
        keys: dict[str, Any] = {"org": ORG, "repo": "dfxswiss/many", "base": "develop"}
        keys["recheck"] = now - timedelta(seconds=executor.RECHECK_SECONDS)
        full, more = 0, True
        while more:
            started = time.perf_counter()
            found = executor._claim_next(pool, now, keys, executor.LOOKS, waiting=True)
            durations.append(time.perf_counter() - started)
            assert isinstance(found, bool), found  # none is taken: no fact settles one
            full, more = full + found, found
        assert full == executor.WAITING_PER_BASE // executor.LOOKS
    return durations


def _nodes(plan: dict[str, Any]) -> list[dict[str, Any]]:
    """Every node of an `EXPLAIN (FORMAT JSON)` plan."""
    return [plan, *(node for child in plan.get("Plans", ()) for node in _nodes(child))]


def _plan(connection: psycopg.Connection[Any], sql: str, params: Any) -> list[dict[str, Any]]:
    with connection.transaction(force_rollback=True):
        [(found,)] = connection.execute(f"EXPLAIN (FORMAT JSON) {sql}", params).fetchall()
    return _nodes(found[0]["Plan"])


@pytest.mark.timing
def test_the_waiting_requests_are_settled_by_their_index_below_the_maximum_over_a_large_backlog(
    owner: psycopg.Connection[Any], writer: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    for statement in VOLUME.split(";"):
        owner.execute(statement, {"org": ORG, "now": NOW})
    quiet(migrated_db, "hub.merge_request")
    recheck = NOW - timedelta(seconds=executor.RECHECK_SECONDS)
    [(waiting,)] = owner.execute(
        "SELECT id FROM hub.merge_request WHERE repo = 'dfxswiss/waiting' AND number = 2"
    ).fetchall()
    [(tried,)] = owner.execute(
        "SELECT id FROM hub.merge_request WHERE repo = 'dfxswiss/tried' AND number = 2"
    ).fetchall()
    window = [row[0] for row in owner.execute("SELECT id FROM hub.merge_request WHERE repo = 'dfxswiss/tried'")]
    start = {"at": executor._TRIED_START[0], "id": executor._TRIED_START[1], "window": executor.TRIED_WINDOW}
    settled: dict[str, tuple[str, Any]] = {
        "executor._WAITING_BASES": (executor._WAITING_BASES, {"limit": executor.BASES_PER_PASS, "recheck": recheck}),
        "executor._OLDEST_WAITING (base of 200,000 queued)": (
            executor._OLDEST_WAITING,
            {"org": ORG, "repo": "dfxswiss/backlog", "base": "develop", "recheck": recheck},
        ),
        "executor._OLDEST_WAITING (base of its own)": (
            executor._OLDEST_WAITING,
            {"org": ORG, "repo": "dfxswiss/waiting", "base": "w-2", "recheck": recheck},
        ),
    }
    with writer.transaction(force_rollback=True):  # what the pass finds: the oldest of the 21 waiting bases first
        bases = writer.execute(*settled["executor._WAITING_BASES"]).fetchall()
        assert len(bases) == executor.BASES_PER_PASS == 20, bases
        assert (bases[0][1], bases[0][2]) == ("dfxswiss/backlog", "develop"), bases
        oldest = writer.execute(*settled["executor._OLDEST_WAITING (base of 200,000 queued)"]).fetchone()
        assert oldest is not None
        assert (oldest[executor.REASON], oldest[executor.NUMBER]) == ("merge_unconfirmed_workflows", 500005)
    for name, (sql, params) in settled.items():
        nodes = _plan(writer, sql, params)
        indexes = {node.get("Index Name") for node in nodes}
        scans = [node for node in nodes if node["Node Type"] == "Seq Scan"]
        whole = [node for node in scans if node.get("Relation Name") == "merge_request"]
        assert "merge_request_waiting" in indexes, (name, nodes)
        assert whole == [], (name, nodes)
    statements: dict[str, tuple[str, Any]] = {
        **settled,
        "executor._EXPIRED (20 leases ran out)": (executor._EXPIRED, {"now": NOW}),
        # the ends of a waiting request of a person's own account by its primary key (`settle.withdrawn`,
        # `requests._end_refused`), on the volume above
        "personacts.settle._CANCELLED": (settle._CANCELLED, (NOW, NOW, waiting)),
        "requests._SUPERSEDED_NOW": (requests._SUPERSEDED_NOW, (NOW, NOW, waiting)),
        "requests._GIVES_WAY": (requests._GIVES_WAY, (waiting,)),
        # Review 2 of #4452: the waiting request a person's own act finds proven merged by the facts and its end
        # (`requests._end_proven`, findings 2 and 5), the cancel of a request an earlier write of which may have merged
        # (`requests._tried`, finding 3), each of a pull request of the base of 200,000 queued requests
        "requests._PROVEN_WAITING": (requests._PROVEN_WAITING, (ORG, "dfxswiss/backlog", 500002)),
        "requests._REFUSED_WAITING": (requests._REFUSED_WAITING, (ORG, "dfxswiss/backlog", 500002)),
        "requests._PROVEN_NOW": (requests._PROVEN_NOW, ("c" * 40, NOW, NOW, waiting)),
        "requests._STOP_TRIED": (requests._STOP_TRIED, (NOW, NOW, waiting)),
        # follow-up of #4452: the window of requests with an attempt, read by `merge_request_tried`, and those of it
        # whose merge the facts prove (`executor._settle_tried`, point 2), the claim of one of them, and the lock and
        # record a person's own act takes before it decides (`requests._LIVE_LOCK`, `requests._MERGED_AT`, point 1)
        "executor._TRIED_AFTER": (executor._TRIED_AFTER, start),
        # whether a request with an attempt, or one that waits for the hub's facts, is left (`executor._settle_overdue`)
        "executor._ANY_TRIED": (executor._ANY_TRIED, None),
        "executor._ANY_WAITING": (executor._ANY_WAITING, None),
        "executor._TRIED_PROVEN": (executor._TRIED_PROVEN, {"ids": window, "limit": executor.BASES_PER_PASS}),
        "executor._TRIED_ONE": (executor._TRIED_ONE, (tried,)),
        "requests._LIVE_LOCK": (requests._LIVE_LOCK, (ORG, "dfxswiss/backlog", 500002)),
        "requests._MERGED_AT": (requests._MERGED_AT, (ORG, "dfxswiss/ended", 7, "a" * 40)),
    }
    tried_reads = ("executor._TRIED_AFTER", "executor._TRIED_PROVEN", "executor._TRIED_ONE", "executor._ANY_TRIED")
    for name in (*tried_reads, "executor._ANY_WAITING"):
        nodes = _plan(writer, *statements[name])
        scans = [node for node in nodes if node["Node Type"] == "Seq Scan"]
        assert [node for node in scans if node.get("Relation Name") == "merge_request"] == [], (name, nodes)
    measured: dict[str, list[float]] = {}
    for name, (sql, params) in statements.items():
        durations = []
        for _ in range(CALLS):
            with writer.transaction(force_rollback=True):
                started = time.perf_counter()
                writer.execute(sql, params).fetchall()
                durations.append(time.perf_counter() - started)
        measured[name] = durations
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    with writer.transaction(force_rollback=True):  # the measured expiry changed every lease that ran out
        assert len(writer.execute(executor._EXPIRED, {"now": NOW}).fetchall()) == 20
    looks = measured["executor._claim_next (one of 50 waiting)"] = _looks(owner, writer)
    print("ms max/p99/median executor._claim_next", [round(value, 1) for value in figures(looks)])
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), {name: found for name, found in over.items() if found}
