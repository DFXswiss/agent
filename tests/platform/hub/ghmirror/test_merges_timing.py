"""U-HUB-ghmirror-merges (timing, ADR-1191): every statement of the synchronizer's read by event of the merge state
(`agent_hub.ghmirror.merges`) and of its figures (`agent_hub.ghmirror.merge_figures`) stays within 100 ms on each
single call, on a real PostgreSQL, at the volume of plan section 9 - 50 repositories and 50 000 pull requests.

The job runs outside every request, but each statement holds rows a request may need, so each is bounded like a
request's (plan section 9: "every statement of the projector and of the synchronizer is timed as a job's statement").
Seeded: `REPOS` listed repositories with `PULLS` pull requests of the pull reader, the first repository with every one
of its `PULLS // REPOS` pull requests open on the base `develop` (the base push that concerns the most), `RAW` stored
deliveries of which every `PUSH_EVERY`th is a push and `LARGE` pushes have bodies of 1 MiB, a queue row for every pull
request with `DUE` of them due, `PAIRS` kept answers with `COMPARE_DUE` of them due for comparison, and a year of
counts. Measured: every statement of `merges.STATEMENTS` and `merge_figures.STATEMENTS`, each call, never an average.
Every plan reads by its index or key; the tables a plan may read whole are the listed repositories (`core_repo`, a few
dozen rows), the one row of `gh_sync_position` and the running totals (`gh_sync_total`, one row per name of
`merges.NAMES`).
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.ghmirror import merge_figures, merges
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.quiet import quiet

BOUND = 0.100
CALLS = 20
REPOS = 50
PULLS = 50_000
RAW = 160_000
PUSH_EVERY = 30
LARGE = 20
DUE = 500
PAIRS = 500_000
COMPARE_DUE = 200
DAYS = 365
ORG = UUID("01a2a000-0000-7000-8000-0000000000f0")
NOW = FIXED_NOW
SHA = "lpad(to_hex(n), 40, '0')"
WHOLE = {"core_repo", "gh_sync_position", "gh_sync_total"}
"""The tables a plan may read whole (module docstring)."""
SLOWEST: dict[str, float] = {}
SEEDED = (
    "hub.core_repo",
    "hub.core_pull",
    "hub.github_delivery_raw",
    "hub.gh_merge_read",
    "hub.gh_pull_merge",
    "hub.gh_sync_count",
    "hub.gh_sync_total",
    "hub.gh_sync_position",
)


def _repo(n: str) -> str:
    return f"('01a2a000-0000-7000-8000-' || lpad(to_hex({n}), 12, '0'))::uuid"


def _seed(owner: psycopg.Connection[Any]) -> None:
    per = PULLS // REPOS
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at)"
        f" SELECT {_repo('n')}, %s, 'Invented-Org/repo-' || n, %s FROM generate_series(1, %s) n",
        (ORG, NOW, REPOS),
    )
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, labels, state, base, head,"
        " head_sha, created_at, updated_at, class, counted, merge_ready, release, read_at, written_by, mergeable,"
        " mergeable_head_sha, mergeable_base_sha, mergeable_current)"
        f" SELECT gen_random_uuid(), %s, {_repo('(n - 1) / %s + 1')}, (n - 1) %% %s + 1, 'Invented', 'dev-one', false,"
        " '{}', CASE WHEN n <= %s OR n %% 20 = 0 THEN 'open' ELSE 'merged' END, 'develop', 'feature-' || n,"
        f" {SHA}, %s, %s, 'waiting', true, false, false, %s, 'reconcile', 'clean', {SHA}, {SHA}, true"
        " FROM generate_series(1, %s) n",
        (ORG, per, per, per, NOW, NOW, NOW, PULLS),
    )
    # the stored deliveries are append-only, so the largest pushes GitHub sends - about 1 MiB of commits after the
    # ref - are written as they are inserted: the last `LARGE` pushes
    owner.execute(
        "INSERT INTO hub.github_delivery_raw (seq, delivery_id, hook_id, event, repository, headers, body, size,"
        " digest, received_at) SELECT n, 'delivery-' || n, %s,"
        " CASE WHEN n %% %s = 0 THEN 'push' ELSE 'pull_request' END, 'invented-org/repo-' || (n %% %s + 1), '{}', CASE WHEN n %% %s <> 0 THEN '{}'::bytea"
        " ELSE convert_to('{\"ref\": \"refs/heads/develop\", \"after\": \"' || lpad(to_hex(n), 40, '0') || '\"'"
        " || CASE WHEN n > %s THEN ', \"commits\": [\"' || repeat('x', 1048000) || '\"]' ELSE '' END || '}', 'UTF8')"
        " END, 2, sha256('{}'::bytea), %s::timestamptz - (%s - n) * interval '500 milliseconds'"
        " FROM generate_series(1, %s) n",
        (ORG, PUSH_EVERY, REPOS, PUSH_EVERY, RAW - PUSH_EVERY * LARGE, NOW, RAW, RAW),
    )
    owner.execute(
        "INSERT INTO hub.gh_merge_read (repo_id, number, org_id, full_name, seq, cause, round_at, due_at, outcome,"
        f" head_sha, base_sha) SELECT {_repo('(n - 1) / %s + 1')}, (n - 1) %% %s + 1, %s, 'Invented-Org/repo-1', n,"
        " 'base', %s, CASE WHEN n <= %s THEN %s::timestamptz ELSE NULL END,"
        f" CASE WHEN n <= %s THEN NULL ELSE 'answered' END, {SHA}, {SHA} FROM generate_series(1, %s) n",
        (per, per, ORG, NOW, DUE, NOW, DUE, PULLS),
    )
    owner.execute(
        "INSERT INTO hub.gh_pull_merge (repository_id, number, head_sha, base_sha, recorded_base_sha, repo_id,"
        " mergeable, seq, read_at, compare_due_at, compare_cause, compared_at)"
        f" SELECT (n - 1) / %s + 1, ((n - 1) / 10) %% %s + 1, {SHA}, {SHA}, {SHA}, {_repo('(n - 1) / %s + 1')},"
        " 'mergeable', n, %s, CASE WHEN n <= %s THEN %s::timestamptz ELSE NULL END,"
        " CASE WHEN n <= %s THEN NULL ELSE 'equal' END, CASE WHEN n <= %s THEN NULL ELSE %s::timestamptz END"
        " FROM generate_series(1, %s) n",
        (PAIRS // REPOS, PULLS // REPOS, PAIRS // REPOS, NOW, COMPARE_DUE, NOW, COMPARE_DUE, COMPARE_DUE, NOW, PAIRS),
    )
    owner.execute(
        "INSERT INTO hub.gh_sync_count (day, kind, name, count) SELECT %s::date - d, k, n, 3"
        " FROM generate_series(0, %s) d, unnest(%s::text[], %s::text[]) AS t(k, n)",
        (NOW, DAYS - 1, *_names()),
    )
    owner.execute(
        "INSERT INTO hub.gh_sync_total (kind, name, count) SELECT k, n, 3 * %s FROM unnest(%s::text[], %s::text[])"
        " AS t(k, n)",
        (DAYS, *_names()),
    )
    owner.execute("UPDATE hub.gh_sync_position SET seq = %s, moved_at = %s", (RAW - 2 * merges.WALK_MAX, NOW))
    owner.execute("ANALYZE " + ", ".join(SEEDED))


def _names() -> tuple[list[str], list[str]]:
    pairs = [(kind, name) for kind, names in merges.NAMES.items() for name in names]
    return [kind for kind, _ in pairs], [name for _, name in pairs]


def _each_call(label: str, call: Callable[[], object]) -> None:
    call()  # the first call warms the plan cache, as the job's first pass does
    for index in range(CALLS):
        started = time.perf_counter()
        call()
        took = time.perf_counter() - started
        assert took <= BOUND, f"{label} call {index} took {took * 1000:.1f} ms (ADR-1191)"
        SLOWEST[label] = max(SLOWEST.get(label, 0.0), took * 1000)


def _uses(connection: psycopg.Connection[Any], statement: str, params: Any, *indexes: str) -> None:
    """The plan of `statement` names each index and reads no table whole but those of `WHOLE`."""
    rows = connection.execute("EXPLAIN " + statement, params).fetchall()
    plan = " ".join(str(row[0]) for row in rows)
    for index in indexes:
        assert index in plan, (index, plan)
    assert set(re.findall(r"Seq Scan on (\w+)", plan)) <= WHOLE, plan


def _rolled_back(writer: psycopg.Connection[Any], statement: str, params: Any) -> Callable[[], object]:
    """One call of a writing statement in a transaction that is rolled back, so every call writes the same rows."""

    def call() -> object:
        with writer.transaction(force_rollback=True):
            return writer.execute(statement, params)

    return call


@pytest.mark.timing
def test_every_statement_of_the_merge_state_reads_stays_within_100_ms(
    owner: psycopg.Connection[Any], writer: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    _seed(owner)
    quiet(migrated_db, *SEEDED)
    position = RAW - 2 * merges.WALK_MAX
    repo_one = UUID("01a2a000-0000-7000-8000-000000000001")
    concerned = {"branch": "develop", "repository": "invented-org/repo-1"}
    found = writer.execute(merges.CONCERNED, concerned).fetchall()
    assert len(found) == PULLS // REPOS  # every pull request of the first repository is open on `develop`
    numbers = [int(row[3]) for row in found]
    queued = {
        "seq": RAW + 1,
        "now": NOW,
        "repos": [repo_one] * len(numbers),
        "numbers": numbers,
        "orgs": [ORG] * len(numbers),
        "names": ["Invented-Org/repo-1"] * len(numbers),
        "causes": ["base"] * len(numbers),
    }
    batch = numbers[: merges.PULLS_MAX]
    heads = [f"{n:040x}" for n in batch]
    settled = {
        "now": NOW,
        "repos": [repo_one] * len(batch),
        "numbers": batch,
        "seqs": batch,
        "dues": [None] * len(batch),
        "unknowns": [0] * len(batch),
        "failures": [0] * len(batch),
        "outcomes": ["answered"] * len(batch),
        "errors": [None] * len(batch),
        "heads": heads,
        "bases": heads,
    }
    pairs = ([1] * len(batch), batch, heads, heads)
    keep = {
        "now": NOW,
        "compare_at": NOW + timedelta(seconds=merges.SETTLE_SECONDS),
        "repositories": [1] * len(batch),
        "numbers": batch,
        "heads": ["f" * 40] * len(batch),
        "bases": heads,
        "recorded": heads,
        "repos": [repo_one] * len(batch),
        "answers": ["mergeable"] * len(batch),
        "seqs": batch,
    }
    compared_rows = writer.execute(merges.COMPARE_DUE, (NOW, merges.COMPARE_MAX)).fetchall()
    assert len(compared_rows) == COMPARE_DUE
    compared = {
        "now": NOW,
        "repositories": [int(row[0]) for row in compared_rows],
        "numbers": [int(row[1]) for row in compared_rows],
        "heads": [str(row[2]) for row in compared_rows],
        "bases": [str(row[3]) for row in compared_rows],
        "causes": ["equal"] * len(compared_rows),
    }
    kinds, names = _names()
    counted = {"day": NOW.date(), "kinds": kinds, "names": names, "counts": [1] * len(kinds)}
    large = RAW - PUSH_EVERY * LARGE
    calls: dict[str, tuple[str, Any, tuple[str, ...]]] = {
        "POSITION": (merges.POSITION, None, ()),
        "NEWEST": (merges.NEWEST, None, ("github_delivery_raw_pkey",)),
        "PUSHES": (merges.PUSHES, (position, position + merges.WALK_MAX), ("github_delivery_raw_pkey",)),
        "BODY": (merges.BODY, (large,), ("github_delivery_raw_pkey",)),
        "CONCERNED": (merges.CONCERNED, concerned, ()),
        "MOVE": (merges.MOVE, (position, NOW), ()),
        "DUE": (merges.DUE, (NOW, merges.DUE_MAX), ("gh_merge_read_due",)),
        "SETTLE": (merges.SETTLE, settled, ("gh_merge_read_pkey",)),
        "PAIRS": (merges.PAIRS, pairs, ("gh_pull_merge_pkey",)),
        "KEEP": (merges.KEEP, keep, ()),
        "QUEUE": (merges.QUEUE, queued, ()),
        "COMPARE_DUE": (merges.COMPARE_DUE, (NOW, merges.COMPARE_MAX), ("gh_pull_merge_compare_due",)),
        "COMPARED": (merges.COMPARED, compared, ("gh_pull_merge_pkey",)),
        "COUNT": (merges.COUNT, counted, ()),
        "STATE": (merge_figures.STATE, None, ("gh_merge_read_due",)),
        "TOTALS": (merge_figures.TOTALS, None, ()),
    }
    for label, (statement, params, indexes) in calls.items():
        if statement not in (merges.MOVE, merges.SETTLE, merges.KEEP, merges.QUEUE, merges.COMPARED, merges.COUNT):
            _uses(writer, statement, params, *indexes)
        else:
            with writer.transaction(force_rollback=True):
                _uses(writer, statement, params, *indexes)
        if statement in (merges.POSITION,):
            _each_call(label, _rolled_back(writer, statement, params))
        elif statement in (merges.MOVE, merges.SETTLE, merges.KEEP, merges.QUEUE, merges.COMPARED, merges.COUNT):
            _each_call(label, _rolled_back(writer, statement, params))
        else:
            _each_call(label, lambda s=statement, p=params: writer.execute(s, p).fetchall())
    _each_call("LOCK+UNLOCK", lambda: (writer.execute(merges.LOCK).fetchone(), writer.execute(merges.UNLOCK)))
    measured = set(SLOWEST) - {"LOCK+UNLOCK"}
    named = {name for name, value in vars(merges).items() if name.isupper() and value in merges.STATEMENTS}
    assert named - {"LOCK", "UNLOCK"} <= measured | {"STATE", "TOTALS"}
    print("slowest ms:", {label: round(ms, 1) for label, ms in sorted(SLOWEST.items())})


@pytest.mark.timing
def test_a_walk_of_the_largest_pushes_stays_within_100_ms_a_statement(
    owner: psycopg.Connection[Any], writer: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """A whole walk of `WALK_MAX` stored deliveries among the largest pushes, each statement timed by the hub's own
    statement bound in the job's transaction: one walk of the volume in one transaction, measured as a whole too."""
    _seed(owner)
    quiet(migrated_db, *SEEDED)
    owner.execute(
        "UPDATE hub.gh_sync_position SET seq = %s", (RAW - PUSH_EVERY * LARGE - 1,)
    )  # the walk takes the 1 MiB pushes
    started = time.perf_counter()
    with writer.transaction(force_rollback=True):
        queued = merges.walk(writer, NOW)
    took = time.perf_counter() - started
    assert queued > 0
    pushes = merges.WALK_MAX // PUSH_EVERY + 1
    assert took <= BOUND * 3 * pushes, f"a walk took {took * 1000:.1f} ms"
