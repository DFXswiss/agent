"""U-HUB-automerge (timing, ADR-1759 section 3, ADR-1191): the statement that decides again auto-merge's refusals for
the missing permission `workflows` at each pass whose verification shows the grant (`automerge.granted._REFUSED`; it
runs at every such pass, Review 2 of #4187 at 3a67f86b), measured on every single call,
also the first cold one after the seed, on a real PostgreSQL, over the volume of the hub decision's own timing
test (`test_hubdecide_timing.py`: 50 repositories with 1,000 open pull requests each and about 303,000 task links), with
an auto-merge state for every link, every 50th of them waiting `refused` (about 6,000, far more than ever wait at once),
the hub's refused request of each, half of them for the missing permission, 100,000 merged requests of the past, and
20,000 refusals for the missing permission decided before (no link waits with their facts), and 5,000 of an account
with none waiting: sparse pages (Review 2 of #4101, finding 5). The seed is the same at every run: the decided
refusals have fixed keys after every waiting one in the order of the index (`AFTER_WAITING`, Review 2 of #4187).

Timed around the hub's own call: the statement that changes exactly `PER_STATEMENT` states, rolled back each time so
every call finds as many; the statement for an account without a refusal; the statement of a page of refusals of
another account; the statement of a page of decided refusals; the statement while another transaction holds
`HELD_STATES` states of the first page locked (contention, Review 2 of #4187 at 515e2272: they are skipped, never
waited for); and then
the job's real runs (`granted.decide_again`), each statement of them timed until no refusal is left: of the seed's
account and of the account with only decided refusals, each statement reading at most `PER_STATEMENT` rows of the
partial index, whatever account they belong to. No
test judges a time (ADR-3753): every figure goes to `tests/platform/hub/measured.py` as the row `WORK
granted.decide_again`, which the list of the response times holds to the maximum, and a measuring run holds every hub
statement of the test to the maximum (`tests/platform/hub/statement_budget.py`); the maximum, 99th percentile and median
are printed only as an aid for reports. The plan reads the refusals by the partial index
`merge_request_workflows_refused` and the link of each by `auto_merge_state_ordered`, with no sequential scan."""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.automerge import granted
from agent_hub.merging.policy import WORKFLOWS_REFUSED
from tests.platform.hub.autofix.test_autofix_timing import figures
from tests.platform.hub.automerge.test_hubdecide_timing import FINISHED, SEEDED
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.measured import measured as figure
from tests.platform.hub.pulls.routes.test_pulls_read_timing import SEED
from tests.platform.hub.quiet import quiet

WORK = "granted.decide_again"
"""The row `WORK granted.decide_again` of the list of the response times (`measured-work.csv` names this test)."""
CALLS = 100
WARM = 10
EVERY = 50
"""Every 50th link waits `refused`."""
HISTORY = 100_000
"""The hub's merged requests of the workgroup's past: the table the refusals are read from is mostly history."""
DECIDED = 20_000
"""The hub's requests refused for the missing permission `workflows` whose links are decided already (no link waits
with their facts any more), between the waiting ones of the account in the order of the index: the sparse pages."""
SPARSE = 5_000
"""Such decided refusals of an account without one that still waits (`sparse/...`): every page of its run is sparse,
the last one too (Review 2 of #4101, finding 5)."""
AFTER_WAITING = "auto-zz-"
"""The start of the keys of the decided refusals: after every key of a waiting one (`auto-` and a UUID in lower-case
hexadecimal) in the order of the partial index, in any collation, so the seed is the same at every run and the first
page of the index is `PER_STATEMENT` waiting refusals of the seed's account, each changed by the one statement (Review 2
of #4187)."""
DECIDED_STATES = f"""
INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin, idempotency_key,
  state, reason, created_at, updated_at, ended_at)
SELECT gen_random_uuid(), %(org)s, %(wg)s, 'dfxswiss/repo-' || (g %% 50), 2000000 + g, 'develop', repeat('a', 40),
  'hub', 'auto_merge', '{AFTER_WAITING}decided-' || lpad(g::text, 6, '0'), 'refused', %(reason)s, %(earlier)s,
  %(earlier)s, %(earlier)s
FROM generate_series(1, {DECIDED}) g;
INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin, idempotency_key,
  state, reason, created_at, updated_at, ended_at)
SELECT gen_random_uuid(), %(org)s, %(wg)s, 'sparse/repo-' || (g %% 50), 3000000 + g, 'develop', repeat('a', 40),
  'hub', 'auto_merge', '{AFTER_WAITING}sparse-' || lpad(g::text, 6, '0'), 'refused', %(reason)s, %(earlier)s,
  %(earlier)s, %(earlier)s
FROM generate_series(1, {SPARSE}) g
"""
"""The decided refusals, of the seed's account and of an account with none waiting, with fixed keys that come after
every waiting one in the order of the index (`AFTER_WAITING`)."""
STATES = f"""
INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin, idempotency_key,
  state, merge_sha, created_at, updated_at, ended_at)
SELECT gen_random_uuid(), %(org)s, %(wg)s, 'dfxswiss/repo-' || (g %% 50), g, 'develop', repeat('a', 40), 'hub',
  'auto_merge', 'auto-' || gen_random_uuid()::text, 'merged', repeat('b', 40), %(earlier)s, %(earlier)s, %(earlier)s
FROM generate_series(1, {HISTORY}) g;
INSERT INTO hub.auto_merge_state (wg_id, epoch, tag, state, reason, head_key, facts_key, ordered, refusals, restarted,
  classed, updated_at)
SELECT l.wg_id, l.epoch, l.tag, 'waiting', CASE WHEN l.n %% {EVERY} = 0 THEN 'refused' ELSE 'checks' END,
  repeat('A', 43), CASE WHEN l.n %% {EVERY} = 0 THEN repeat('A', 43) END, md5(l.epoch::text || l.tag)::uuid,
  CASE WHEN l.n %% {EVERY} = 0 THEN 1 ELSE 0 END, false, false, %(now)s
FROM (SELECT wg_id, epoch, tag, row_number() OVER (ORDER BY tag) AS n FROM hub.pr_link WHERE wg_id = %(wg)s) l;
INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin, idempotency_key,
  state, reason, created_at, updated_at, ended_at)
SELECT gen_random_uuid(), %(org)s, r.wg_id, 'dfxswiss/repo-' || (r.n %% 50), r.n, 'develop', repeat('a', 40), 'hub',
  'auto_merge', 'auto-' || r.ordered::text, 'refused',
  CASE WHEN r.n %% 2 = 0 THEN %(reason)s ELSE 'github_refused' END, %(earlier)s, %(earlier)s, %(earlier)s
FROM (SELECT wg_id, ordered, row_number() OVER (ORDER BY tag) AS n FROM hub.auto_merge_state
  WHERE wg_id = %(wg)s AND reason = 'refused') r
"""
"""The hub's past requests, an auto-merge state for every link of the seed and the hub's refused request of every
waiting refusal."""
HELD_STATES = 10
"""The states of the first page another transaction holds locked while the statement is timed (`HELD`)."""
HELD = (
    "SELECT s.tag FROM hub.auto_merge_state s JOIN (SELECT m.wg_id, m.idempotency_key FROM hub.merge_request m"
    " WHERE m.wg_id = %(wg)s AND m.actor_kind = 'hub' AND m.state = 'refused' AND m.reason = %(reason)s"
    " ORDER BY m.wg_id, m.idempotency_key LIMIT %(limit)s) m"
    " ON s.wg_id = m.wg_id AND textcat('auto-', s.ordered::text) = m.idempotency_key FOR UPDATE OF s"
)
"""The states of the first `HELD_STATES` refusals of the partial index, locked as a report locks them (contention)."""


def timed(call: Any, calls: int = CALLS) -> list[float]:
    for _ in range(WARM):
        call()
    durations = []
    for _ in range(calls):
        started = time.perf_counter()
        call()
        durations.append(time.perf_counter() - started)
    return durations


def seeded(checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase) -> tuple[int, int]:
    """The seed of the module docstring: the waiting refusals for the missing permission `workflows` of the seed's
    account and all waiting refusals."""
    hub, scene_ = checkpoints.outbox.hub, checkpoints.scene
    now = hub.clock()
    values = {"org": str(scene_.org), "wg": str(scene_.wg), "user": scene_.reader.id, "now": now}
    for statement in (*SEED.split(";"), *FINISHED.split(";")):
        if statement.strip():
            owner.execute(statement, values if "%(" in statement else None)
    for statement in (*STATES.split(";"), *DECIDED_STATES.split(";")):
        owner.execute(statement, {**values, "reason": WORKFLOWS_REFUSED, "earlier": now - timedelta(hours=1)})
    quiet(migrated_db, *SEEDED, "hub.auto_merge_state", "hub.merge_request")
    counted = owner.execute(
        "SELECT count(*) FILTER (WHERE s.facts_key IS NOT NULL), count(*) FROM hub.merge_request m"
        " JOIN hub.auto_merge_state s ON s.wg_id = m.wg_id AND textcat('auto-', s.ordered::text) = m.idempotency_key"
        " WHERE m.wg_id = %s AND m.state = 'refused' AND m.reason = %s",
        (str(scene_.wg), WORKFLOWS_REFUSED),
    ).fetchone()
    assert counted is not None
    lacking = int(counted[0])
    assert lacking == int(counted[1]) > 10 * granted.PER_STATEMENT  # the job's run takes many statements
    [(refusals,)] = owner.execute(
        "SELECT count(*) FROM hub.auto_merge_state WHERE wg_id = %s AND reason = 'refused'", (str(scene_.wg),)
    ).fetchall()
    return lacking, int(refusals)


def planned(owner: psycopg.Connection[Any], asked: dict[str, Any], wg: str) -> None:
    """Both statements read the refusals by the partial index and the link of each by its index, with no sequential
    scan."""
    after = {"after_wg": wg, "after_key": ""}
    for statement, values in ((granted._REFUSED, asked), (granted._REFUSED_AFTER, {**asked, **after})):
        plan = "\n".join(row[0] for row in owner.execute("EXPLAIN " + statement, values).fetchall())
        print(plan)
        assert "merge_request_workflows_refused" in plan, plan
        assert "auto_merge_state_ordered" in plan, plan
        assert "Seq Scan" not in plan, plan


def run_of(
    connection: psycopg.Connection[Any], asked: dict[str, Any], accounts: list[str]
) -> tuple[list[float], int, int]:
    """The job's real run for `accounts`: every statement of it, committed, each after the last request the one before
    probed, until one probes fewer than `PER_STATEMENT` (`granted.decide_again`); its durations, the states it changed
    and the requests it probed. Every statement probes at most `PER_STATEMENT` requests."""
    run: list[float] = []
    total = probed = 0
    last: dict[str, Any] | None = None
    while True:
        started = time.perf_counter()
        with connection.transaction():
            done = granted.step(connection, {**asked, "accounts": accounts}, last)
        run.append(time.perf_counter() - started)
        total, probed = total + done.changed, probed + done.probed
        assert done.probed <= granted.PER_STATEMENT  # bounded however sparse the page
        if done.probed < granted.PER_STATEMENT or done.after is None:
            return run, total, probed
        last = done.after


@pytest.mark.timing
def test_the_statement_of_a_new_grant_stays_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    hub, wg = checkpoints.outbox.hub, str(checkpoints.scene.wg)
    lacking, refusals = seeded(checkpoints, owner, migrated_db)
    # every call names one account, paired by position with the time of its verification (`granted.decide_again`)
    asked = {"granted": [hub.clock()], "accounts": ["dfxswiss"], "limit": granted.PER_STATEMENT}
    planned(owner, asked, wg)
    measured: dict[str, list[float]] = {}
    with hub.pool.connection() as connection:

        def changed(accounts: list[str], after: dict[str, Any] | None = None) -> int:
            with connection.transaction(force_rollback=True):
                return granted.step(connection, {**asked, "accounts": accounts}, after).changed

        decided = {"after_wg": wg, "after_key": AFTER_WAITING}  # the pages of the refusals decided before
        started = time.perf_counter()
        # the first, cold call: the first page holds only waiting refusals, so it changes `PER_STATEMENT` states
        assert changed(["dfxswiss"]) == granted.PER_STATEMENT
        measured["the first call after the seed"] = [time.perf_counter() - started]
        page = f"{granted.PER_STATEMENT} states changed in one statement, of {lacking:,} waiting refusals"
        measured[page] = timed(lambda: changed(["dfxswiss"]))
        assert changed(["nobody"]) == 0
        measured["an account without a refusal"] = timed(lambda: changed(["nobody"]))
        assert changed(["sparse"]) == 0
        measured[f"a page of {granted.PER_STATEMENT} refusals of another account"] = timed(lambda: changed(["sparse"]))
        assert changed(["dfxswiss"], decided) == 0
        measured[f"a page of {granted.PER_STATEMENT} refusals decided before"] = timed(
            lambda: changed(["dfxswiss"], decided)
        )
        with owner.transaction():
            # contention (Review 2 of #4187 at 515e2272, finding 3): another transaction - a report - holds states of
            # the first page locked for every call; the statement skips them and never waits for their lock
            held = owner.execute(HELD, {"wg": wg, "reason": WORKFLOWS_REFUSED, "limit": HELD_STATES}).fetchall()
            assert len(held) == HELD_STATES
            assert changed(["dfxswiss"]) == granted.PER_STATEMENT - HELD_STATES
            measured[f"a page with {HELD_STATES} of its states locked by another transaction"] = timed(
                lambda: changed(["dfxswiss"])
            )
        run, total, probed = run_of(connection, asked, ["dfxswiss"])
        measured[f"the job's run, {len(run)} statements"] = run
        # every refusal for the missing permission probed once: the decided ones and those of other accounts too
        assert probed == lacking + DECIDED + SPARSE
        sparse, none, probed = run_of(connection, asked, ["sparse"])
        measured[f"the run of an account with only decided refusals, {len(sparse)} statements"] = sparse
        assert (none, probed) == (0, lacking + DECIDED + SPARSE)
    assert total == lacking
    left = owner.execute(
        "SELECT count(*) FILTER (WHERE facts_key IS NULL), count(*) FROM hub.auto_merge_state"
        " WHERE wg_id = %s AND reason = 'refused'",
        (wg,),
    ).fetchone()
    assert left == (lacking, refusals)  # the other refusals keep their facts key
    for name, durations in measured.items():
        shown = figures(durations) if len(durations) > 1 else (durations[0] * 1000,) * 3
        print("ms max/p99/median", name, [round(value, 1) for value in shown])
        for duration in durations:  # the row `WORK granted.decide_again` takes the slowest; no test judges it
            figure(WORK, duration, name)
