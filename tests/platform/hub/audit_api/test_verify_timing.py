"""U-HUB-audit (timing, rule E-87, ADR-1191 sections 2 and 6): `GET /v1/orgs/{org}/audit/verify` and every statement
behind it answer within the maximum each over a long audit chain (`ROWS`), while the stored verification is behind the
head and once it caught up, also beside a long table of reads that waited for their place in the chain (`WAIT_CHAINED`,
`WAIT_OPEN`, the answer's `reads_waiting`); and one step of the job `audit.verify` holds its connection and lock for
less than the maximum. The answer reads the head (by the primary key backwards, which the plan check asserts), the
stored row and the checkpoint by their keys and recomputes no hash, so its time does not grow with the chain: the same
test with `ROWS` at 12 million (production held about 11.8 million rows on 2026-12-14) measured, as the slowest single
call of two runs, 16.3 ms for the route and 35.8 ms for a step of `STEP_ROWS` (500) rows (pull request #1312), but its
insert alone takes nearly as long as a test may run (180 s, `pytest.ini`).

The rows of the long chain are written by SQL with stand-in hashes (each links to the one before, but the hashes are no
audit hashes): the route reads no row but the head and the checkpoint's, and the job's steps are measured on valid rows
appended after them, from a stored tail at the end of the stand-ins."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import pytest

from agent_hub.audit import readwait, verification
from agent_hub.audit.chain import AuditRow, append_audits
from agent_hub.audit.checkpoint import write_checkpoint
from agent_hub.audit.verification import read_verification, stored_verification, verify_step
from agent_hub.http import maximum
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.quiet import quiet

BOUND = maximum.of_seconds("GET /v1/orgs/{org}/audit/verify")
"""ADR-1191 section 1: every call within the maximum, each single one."""
TRIES = 20
ROWS = 2_000_000
"""The stand-in rows of the chain (module docstring)."""
APPENDED = 2_500
"""Valid rows after them, which the job's steps verify (five steps of `STEP_ROWS`)."""
WAIT_CHAINED = 2_000_000
"""Rows of `hub.audit_read_wait` already chained: reads whose first row once waited for the audit lock (ADR-063
section 3 amendment of 2026-12-18); the table keeps them (E-66), so it only grows."""
WAIT_OPEN = 50_000
"""Rows of `hub.audit_read_wait` that still wait: a backlog of five times `readwait.STATUS_LIMIT`, as many as the read
log's bound of open windows (`MAX_KEYS`), of an action this release does not know, so the hub's own sweeper leaves it
waiting while the test measures; `reads_waiting` counts up to the limit and says that more wait."""
SEEDED = ("hub.audit", "hub.audit_verify", "hub.audit_read_wait")
"""The tables `_chain` and the appended rows fill, quieted before the first timed call (`tests/platform/hub/quiet.py`,
CONTRIBUTING)."""

_CHAIN = """
INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, detail, prev_hash, hash)
SELECT %(head)s + i, %(at)s + i * interval '1 millisecond', 'user', 'read.org.audit', 'ok', %(org)s, '{}'::jsonb,
  CASE WHEN i = 1 THEN %(hash)s ELSE encode(sha256(convert_to((%(head)s + i - 1)::text, 'UTF8')), 'hex') END,
  encode(sha256(convert_to((%(head)s + i)::text, 'UTF8')), 'hex')
FROM generate_series(1, %(count)s) i
"""


_WAITING = """
INSERT INTO hub.audit_read_wait (at, actor_kind, action, result, org_id, detail, chained_seq)
SELECT %(at)s + i * interval '1 millisecond', 'user',
  CASE WHEN i <= %(chained)s THEN 'read.org.audit' ELSE 'read.of_a_newer_release' END, 'ok', %(org)s, '{}'::jsonb,
  CASE WHEN i <= %(chained)s THEN i END
FROM generate_series(1, %(count)s) i
"""


def _waiting(watch: Watch) -> None:
    """`WAIT_CHAINED` chained and `WAIT_OPEN` waiting rows of `hub.audit_read_wait` (`readwait.status` reads them)."""
    with watch.hub.pool.connection() as connection, connection.transaction():
        values = {"at": watch.now(), "org": watch.mine.id, "chained": WAIT_CHAINED, "count": WAIT_CHAINED + WAIT_OPEN}
        connection.execute(_WAITING, values)


def _chain(watch: Watch) -> int:
    """`ROWS` stand-in rows after the head, the verification stored up to their end and its sweep done; the new head."""
    with watch.hub.pool.connection() as connection, connection.transaction():
        found = connection.execute("SELECT seq, hash, at FROM hub.audit ORDER BY seq DESC LIMIT 1").fetchone()
        assert found is not None
        head, digest, at = int(found[0]), str(found[1]), found[2]
        values = {"head": head, "hash": digest, "at": at, "org": watch.mine.id, "count": ROWS}
        connection.execute(_CHAIN, values)
        last = connection.execute("SELECT hash FROM hub.audit WHERE seq = %s", (head + ROWS,)).fetchone()
        assert last is not None
        now = watch.now()
        connection.execute(
            "INSERT INTO hub.audit_verify (id, seq, hash, checked_at, sweep_started_at, sweep_seq, sweep_hash,"
            " swept_started_at, swept_seq) VALUES (1, %s, %s, %s, %s, %s, %s, %s, %s)",
            (head + ROWS, last[0], now, now, head + ROWS, last[0], now, head + ROWS),
        )
    with watch.hub.pool.connection() as connection:
        connection.autocommit = True
        connection.execute("ANALYZE hub.audit")
    return head + ROWS


def _append(watch: Watch) -> None:
    """`APPENDED` valid rows after the stand-ins and their checkpoint: test data, no call this test measures. Appended
    in steps, since one insert of all of them took over 100 ms. The largest fixed bound of one append of the hub is 500
    rows (`agent_hub.events.store._store` and `agent_hub.outbox.process._audit_rejected`, a push of `MAX_ITEMS`); the
    appends without a fixed bound are named in the text of pull request #2770. One transaction, so no other row comes
    between them; its commit is the test's own and writes all `APPENDED` rows at once, as no call of the hub does. The
    hub's own statements in it (`append_audits`, `write_checkpoint`) still fail the test over the maximum."""
    rows = [AuditRow(at=watch.now(), actor_kind="hub", action="read.me", result="ok")] * APPENDED
    with watch.hub.pool.connection() as connection:
        with connection.transaction():
            for start in range(0, APPENDED, readwait.BATCH):
                append_audits(connection, rows[start : start + readwait.BATCH])
        write_checkpoint(connection, watch.hub.config.signer(), watch.now())


def assert_bounded_status_plan(plan: str) -> None:
    """`readwait._STATUS` reads its at most `STATUS_LIMIT` + 1 waiting rows in `id` order through the partial index
    `audit_read_wait_open` and stops at the limit: no sort of every waiting row, so its work does not grow with the
    backlog (`readwait.status`)."""
    assert "audit_read_wait_open" in plan, plan
    assert "Sort" not in plan, plan
    assert "Limit" in plan, plan


def _slowest(call: Callable[[], object]) -> float:
    """The slowest of `TRIES` calls, each measured on its own (ADR-1191 section 2: every single call, no percentile)."""
    slowest = 0.0
    for _ in range(TRIES):
        started = time.perf_counter()
        call()
        slowest = max(slowest, time.perf_counter() - started)
    return slowest


def _ok(response: Any) -> dict[str, Any]:
    assert response.status_code == 200, response.text
    return dict(response.json())


@pytest.fixture
def stand_ins(watch: Watch) -> int:
    """The long chain, the table of waiting reads and the valid rows after the chain (`_append`), seeded before the
    test's call as marked fixture setup (`tests/platform/hub/statement_budget.py`): their bulk inserts and commits are
    the test's own SQL, reported with the test, not hub work; the head of the stand-ins."""
    with statement_budget.fixture_setup("stand_ins"):
        head = _chain(watch)
        _waiting(watch)
        _append(watch)
    return head


@pytest.mark.timing
def test_the_verification_answers_within_the_maximum_at_production_length(
    watch: Watch, migrated_db: HubDatabase, stand_ins: int
) -> None:
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    with watch.hub.pool.connection() as connection:
        plan = "\n".join(
            str(row[0])
            for row in connection.execute("EXPLAIN SELECT seq, hash FROM hub.audit ORDER BY seq DESC LIMIT 1")
        )
    assert "Index Scan Backward using audit_pkey" in plan, plan
    with watch.hub.pool.connection() as connection:
        status_plan = "\n".join(
            str(row[0]) for row in connection.execute(f"EXPLAIN {readwait._STATUS}", (readwait.STATUS_LIMIT + 1,))
        )
    assert_bounded_status_plan(status_plan)  # with five times the bound waiting
    signer = watch.hub.config.signer()
    path = f"/v1/orgs/{watch.mine.id}/audit/verify"
    body = _ok(watch.admin.browser.get(path))
    assert body["verified"]["seq"] == stand_ins
    assert body["unverified"] >= APPENDED
    assert (body["reads_waiting"]["waiting"], body["reads_waiting"]["more"]) == (readwait.STATUS_LIMIT, True)
    figures: dict[str, float] = {}
    with watch.hub.pool.connection() as connection:
        connection.autocommit = True  # each statement on its own, as `stored_verification` needs no open transaction
        figures["head"] = _slowest(
            lambda: connection.execute("SELECT seq, hash FROM hub.audit ORDER BY seq DESC LIMIT 1").fetchone()
        )
        figures["stored row"] = _slowest(lambda: read_verification(connection))
        figures["reads waiting"] = _slowest(lambda: readwait.status(connection))
        figures["stored_verification"] = _slowest(
            lambda: stored_verification(connection, signer.key_id, signer.public_key)
        )
    figures["GET /v1/orgs/{org}/audit/verify (behind the head)"] = _slowest(lambda: _ok(watch.admin.browser.get(path)))
    # the job's steps on the valid rows after the stand-ins: each holds its connection and lock below the bound
    steps: list[float] = []
    while True:
        with watch.hub.pool.connection() as connection:
            started = time.perf_counter()
            moved = verify_step(connection, watch.now())
            steps.append(time.perf_counter() - started)
        if not moved:
            break
    assert len(steps) >= APPENDED // verification.STEP_ROWS
    figures["one step of audit.verify"] = max(steps)
    body = _ok(watch.admin.browser.get(path))
    assert (body["ok"], body["broken_seq"]) == (True, None)
    assert body["verified"]["seq"] >= stand_ins + APPENDED
    figures["GET /v1/orgs/{org}/audit/verify (caught up)"] = _slowest(lambda: _ok(watch.admin.browser.get(path)))
    print("\n".join(f"E-87 {name}: {seconds * 1000:.1f} ms" for name, seconds in figures.items()))
    assert all(seconds < BOUND for seconds in figures.values()), figures
