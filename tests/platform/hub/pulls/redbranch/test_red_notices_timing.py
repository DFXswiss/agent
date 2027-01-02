"""U-HUB-red-notices (timing, ADR-1191 section 6): the statements of the notices of a red phase (ADR-4979,
`agent_hub.pulls.redbranch.notices`), of the origin of a cause (`origin`), of `blocked` (`store`) and the
synchronization of the list with its frame (`agent_hub.pulls.sync.sync_repos`) on a real PostgreSQL at a volume like
production's.

The volume: the 50 repositories with 1,000 open pull requests each, 2,000 tasks and 300,000 task links of the core pull
requests' own timing test (`test_pulls_read_timing.py`), `MEMBERS` members of the organization, `PHASES` ended red
phases per branch with two causes and both notices, and a row in `hub.notification` for `READERS` people per notice,
more than 500,000 in all. The measured phase is open with a cause of every kind, each naming the most pull requests a
cause may name. Beside them every repository has `MERGES` merged pull requests with their rows of the mirror, and every
`develop` the `PULLS` newest of these merges as its heads.

No test judges a time (ADR-3753): the slowest of `CALLS` calls of each statement goes to
`tests/platform/hub/measured.py` as the row `WORK pulls.red_notices` of the list of the response times."""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.notifications import rules
from agent_hub.pulls import core_repos, sync
from agent_hub.pulls.core_repos import CoreRepo
from agent_hub.pulls.notification_kinds import BRANCH_RED
from agent_hub.pulls.redbranch import notices, origin, store, told
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase, uuid7
from tests.platform.hub.measured import measured
from tests.platform.hub.pulls.routes.test_pulls_read_timing import REPOS, SEED, V7
from tests.platform.hub.pulls.test_core_handoff import ORG
from tests.platform.hub.quiet import quiet

WORK = "pulls.red_notices"
"""The row `WORK pulls.red_notices` of the list of the response times (`measured-work.csv` names this test)."""
CALLS = 50
MEMBERS, ADMINS = 200, 10
PHASES, READERS, PULLS = 70, 25, 200
PERSON = "('01a2742e-0000-7000-8000-' || lpad(to_hex(n), 12, '0'))::uuid"
PEOPLE_SEED = f"""
INSERT INTO hub.principal (id, kind, created_at)
SELECT {PERSON}, 'user', %(now)s FROM generate_series(1, {MEMBERS}) n UNION ALL SELECT %(org)s, 'user', %(now)s;
INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)
SELECT %(org)s, {PERSON}, 'user', CASE WHEN n <= {ADMINS} THEN 'admin' ELSE 'member' END, 0
FROM generate_series(1, {MEMBERS}) n UNION ALL SELECT %(org)s, %(org)s, 'user', 'member', 0
"""
"""The people, and as one member more the owner of every task of `SEED`, whose ID is the organization's."""
RED_SEED = f"""
INSERT INTO hub.core_branch_red (id, org_id, branch_id, since, head_sha, checks, ended_at, green_sha)
SELECT {V7}, %(org)s, b.id, %(now)s, repeat('a', 40), ARRAY['ci'], %(now)s, repeat('b', 40)
FROM hub.core_branch b CROSS JOIN generate_series(1, {PHASES}) WHERE b.org_id = %(org)s;
INSERT INTO hub.core_branch_red_cause (id, org_id, red_id, kind, reason, since, ended_at, entries, entries_total,
  first_red_sha, last_good_sha, unjudged, pulls, pulls_unnamed)
SELECT {V7}, %(org)s, e.id, k, 'failed_check', %(now)s, %(now)s, '[]', 0, repeat('a', 40), repeat('b', 40), 0,
  ARRAY[1, 2, 3], 0 FROM hub.core_branch_red e CROSS JOIN unnest(ARRAY['code', 'rows']) k;
INSERT INTO hub.core_branch_notice (red_id, side, org_id, at, ref, state, attempts, tried_at)
SELECT e.id, s, %(org)s, %(now)s, e.id || ':code:dfxswiss/repo:develop', 'sent', 1, %(now)s
FROM hub.core_branch_red e CROSS JOIN unnest(ARRAY['red', 'green']) s;
INSERT INTO hub.notification (id, recipient_id, kind, org_id, ref, created_at, read_at)
SELECT {V7}, {PERSON}, 'branch.' || o.side, %(org)s, o.ref, %(now)s, %(now)s
FROM hub.core_branch_notice o CROSS JOIN generate_series(1, {READERS}) n;
INSERT INTO hub.core_branch_red (id, org_id, branch_id, since, head_sha, checks)
SELECT %(red)s, %(org)s, b.id, %(now)s, repeat('c', 40), ARRAY['ci'] FROM hub.core_branch b
JOIN hub.core_repo r ON r.id = b.repo_id WHERE r.full_name = 'dfxswiss/repo-25' AND b.name = 'develop';
INSERT INTO hub.core_branch_red_cause (id, org_id, red_id, kind, reason, since, entries, entries_total, first_red_sha,
  last_good_sha, unjudged, pulls, pulls_unnamed)
SELECT {V7}, %(org)s, %(red)s, k, 'failed_check', %(now)s, '[]', 0, repeat('c', 40), repeat('b', 40), 0,
  ARRAY(SELECT generate_series((i - 1) * {PULLS} + 1, i * {PULLS})), 0
FROM unnest(ARRAY['code', 'rows', 'infrastructure', 'unclear']) WITH ORDINALITY AS kinds(k, i)
"""
MERGES, FIRST_MERGE = 1_000, 2_000
HEAD = "lpad(to_hex({}), 40, '0')"
"""The commit of the merge `n` of a repository; the newest merge is the first."""
MERGE_SEED = f"""
UPDATE hub.core_repo SET github_id = split_part(full_name, '-', 2)::bigint;
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha, created_at,
  updated_at, merged_at, class, counted, merge_ready, release, read_at, written_by)
SELECT {V7}, %(org)s, r.id, {FIRST_MERGE} + n, 'Merged ' || n, 'someone', false, 'merged', 'develop', 'feature',
  repeat('9', 40), %(now)s, %(now)s, %(now)s - n * interval '10 minutes', 'waiting', true, false, false, %(now)s,
  'reconcile' FROM hub.core_repo r CROSS JOIN generate_series(1, {MERGES}) n;
INSERT INTO hub.gh_pull (id, owner, repository_id, number, state, merged, draft, head_ref, head_sha, base_ref, base_sha,
  label_ids, labels, created_at, closed_at, merged_at, merge_sha, auto_merge, declared_switches, text_seq, text_digest,
  fact_digest, seq, as_of, written_at, source)
SELECT r.github_id * 100000 + n, 'dfxswiss', r.github_id, {FIRST_MERGE} + n, 'closed', true, false, 'feature',
  repeat('9', 40), 'develop', repeat('8', 40), '{{}}', '{{}}', %(now)s, %(now)s, %(now)s, {HEAD.format("n")}, false,
  '{{}}', 1, sha256('t'), sha256('f'), 1, %(now)s, %(now)s, 'delivery'
FROM hub.core_repo r CROSS JOIN generate_series(1, {MERGES}) n;
INSERT INTO hub.core_branch_head (branch_id, org_id, head_sha, before_sha, seen_at)
SELECT b.id, %(org)s, {HEAD.format("n")}, {HEAD.format("n + 1")}, %(now)s - n * interval '10 minutes'
FROM hub.core_branch b CROSS JOIN generate_series(1, {PULLS}) n WHERE b.name = 'develop'
"""
SEEDED = (
    "hub.core_branch_head",
    "hub.gh_pull",
    "hub.core_repo",
    "hub.core_branch",
    "hub.core_pull",
    "hub.task",
    "hub.org_member",
    "hub.core_branch_red",
    "hub.core_branch_red_cause",
    "hub.core_branch_notice",
    "hub.notification",
)


def _slowest(connection: psycopg.Connection[Any], call: Callable[[], Sequence[Any]], what: str) -> int:
    """Hand the slowest of `CALLS` calls to the list, each in a transaction that is rolled back; the rows of one."""
    worst, rows = 0.0, 0
    for _ in range(CALLS):
        with connection.transaction(force_rollback=True):
            started = time.perf_counter()
            rows = len(call())
            worst = max(worst, time.perf_counter() - started)
    measured(WORK, worst, f"{what}, the slowest of {CALLS}")
    return rows


def _named(connection: psycopg.Connection[Any], branch: UUID) -> dict[str, int]:
    """Measure the lookup of the pull requests of a cause whose commits are the most the hub follows."""
    came = origin.Origin(f"{1:040x}", f"{PULLS + 1:040x}", PULLS - 1)
    heads = [f"{n:040x}" for n in range(1, PULLS + 1)]
    way = {"branch": branch, "head": came.first_red_sha, "steps": came.unjudged}
    [(since,)] = connection.execute("SELECT min(seen_at) FROM hub.core_branch_head").fetchall()
    merged = {"branch": branch, "heads": heads, "since": since}

    def both() -> Sequence[Any]:
        found = origin.named(connection, branch, came)
        assert found is not None
        assert found.pulls is not None
        return found.pulls

    return {
        "WAY": _slowest(connection, lambda: connection.execute(origin.WAY, way).fetchall(), "origin.WAY"),
        "MERGED": _slowest(connection, lambda: connection.execute(origin.MERGED, merged).fetchall(), "origin.MERGED"),
        "both": _slowest(connection, both, "origin.WAY with origin.MERGED"),
    }


def _blocked(connection: psycopg.Connection[Any], branch: UUID, repo: UUID) -> dict[str, int]:
    """Measure what stores whether a repository is blocked, where the stored value of this one is wrong."""
    connection.execute("UPDATE hub.core_branch SET ci = 'failure' WHERE id = %s", (branch,))
    every: dict[str, Any] = {"repos": None, "blocking": list(store.BLOCKING)}
    one: dict[str, Any] = {"repo": repo, "blocking": list(store.BLOCKING)}
    return {
        "BLOCKERS": _slowest(
            connection, lambda: connection.execute(store.BLOCKERS, every).fetchall(), "store.BLOCKERS of a sweep"
        ),
        "UNSETTLED": _slowest(
            connection, lambda: connection.execute(store.UNSETTLED, every).fetchall(), "store.UNSETTLED of a sweep"
        ),
        "BLOCK": _slowest(connection, lambda: connection.execute(store.BLOCK, one).fetchall(), "store.BLOCK"),
    }


def _synchronized(pool: Any, monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Measure `sync_repos` with its commit, which sends the frame (`pg_notify`): each call lists or unlists a branch;
    whether each changed the list."""
    config = SimpleNamespace(core_repos_org=ORG, core_repo_aliases={})
    context = SimpleNamespace(pool=pool, clock=lambda: FIXED_NOW, config=config)
    monkeypatch.setattr(told, "wake", lambda _name, after=0.0: True)
    monkeypatch.setattr(told, "TOLD", told.Told())
    worst, changed = 0.0, list[bool]()
    for call in range(CALLS):
        last = ("develop", "staging", "main")[: 2 + call % 2]
        entries = tuple(
            CoreRepo(f"dfxswiss/repo-{n}", None, last if n == 25 else ("develop", "staging", "main"))
            for n in range(1, REPOS + 1)
        )
        monkeypatch.setattr(core_repos, "load", lambda entries=entries: entries)
        started = time.perf_counter()
        result = sync.sync_repos(context)
        worst = max(worst, time.perf_counter() - started)
        assert result is not None
        changed.append(result.changed)
    measured(WORK, worst, f"sync_repos with pg_notify and its commit, the slowest of {CALLS}")
    return changed


@pytest.mark.timing
def test_the_statements_of_a_notice_are_measured_at_production_volume(
    pool: Any, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    org, red, now = UUID(ORG), uuid7(), FIXED_NOW
    known = {"org": org, "user": org, "now": now, "red": red}
    for statement in (PEOPLE_SEED + ";" + SEED + ";" + RED_SEED + ";" + MERGE_SEED).split(";"):
        if statement.strip() and "INTO hub.core_pull_change" not in statement:  # no statement here reads the changes
            owner.execute(statement, known if "%(" in statement else None)
    quiet(migrated_db, *SEEDED)
    [(rows,)] = owner.execute("SELECT count(*) FROM hub.notification").fetchall()
    assert rows >= 500_000
    with pool.connection() as connection:
        with connection.transaction():
            notices.opened(connection, red, now)
        [(repo, ref)] = connection.execute(
            "SELECT b.repo_id, n.ref FROM hub.core_branch_notice n JOIN hub.core_branch_red e ON e.id = n.red_id"
            " JOIN hub.core_branch b ON b.id = e.branch_id WHERE n.red_id = %s",
            (red,),
        ).fetchall()

        def asked(query: str, params: dict[str, Any]) -> Callable[[], Sequence[Any]]:
            return lambda: connection.execute(query, params).fetchall()

        about = {"red": red, "every": False}
        claim = {"now": now, "before": now - notices.AGAIN, "last": notices.ATTEMPTS + 1}
        claim |= {"left": now - notices.OWN, "reds": [red], "sides": [notices.RED], "tried_reds": [], "tried_sides": []}
        mine = (red, notices.RED, 1, now)
        connection.execute(
            "UPDATE hub.core_branch_notice SET attempts = 1, tried_at = %s WHERE red_id = %s", (now, red)
        )
        held = _slowest(connection, lambda: connection.execute(notices._MINE, mine).fetchall(), "_MINE")

        def back() -> Sequence[Any]:
            return [red] * connection.execute(notices._BACK, (now, red, notices.RED)).rowcount

        given = _slowest(connection, back, "_BACK")
        connection.execute("UPDATE hub.core_branch_notice SET attempts = 0, tried_at = NULL WHERE red_id = %s", (red,))
        people = {"org": org, "repo": repo, "red": red}
        [(branch,)] = connection.execute("SELECT branch_id FROM hub.core_branch_red WHERE id = %s", (red,)).fetchall()
        order, free = notices._ORDER, notices._FREE
        own: dict[str, Any] = {"reds": [red], "sides": [notices.RED]}

        def frames() -> Sequence[Any]:
            rows = rules.branch_rows(connection, BRANCH_RED, ref)
            rules.tell_rows(connection, rules.with_counts(connection, rows))
            return rows

        found = {
            "_ORDER": _slowest(connection, lambda: connection.execute(order, (branch,)).fetchall(), "_ORDER"),
            "_TURNS": _slowest(connection, asked(notices._TURNS, own), "_TURNS"),
            "_FREE": _slowest(connection, lambda: connection.execute(free, (now, branch)).fetchall(), "_FREE"),
            "_ABOUT": _slowest(connection, asked(notices._ABOUT, about), "_ABOUT"),
            "every": _slowest(connection, asked(notices._ABOUT, about | {"every": True}), "_ABOUT with every cause"),
            "_RESPONSIBLE": _slowest(connection, asked(notices._RESPONSIBLE, people), "_RESPONSIBLE"),
            "_CLAIM": _slowest(connection, asked(notices._CLAIM, claim), "_CLAIM"),
            "_MINE": held,
            "_BACK": given,
            "rows": _slowest(connection, lambda: rules.branch_rows(connection, BRANCH_RED, ref), "branch_rows"),
            "frames": _slowest(
                connection, frames, "branch_rows, with_counts and tell_rows, without the state and the commit"
            ),
        }
        found |= _named(connection, branch) | _blocked(connection, branch, repo)
    people_told = ADMINS + 1
    one = dict.fromkeys(("_ORDER", "_FREE", "_ABOUT", "every", "_CLAIM", "_MINE", "_BACK"), 1)
    one |= dict.fromkeys(("BLOCKERS", "UNSETTLED", "BLOCK"), 1) | {"_TURNS": 0}  # the turn is free
    many = {"_RESPONSIBLE": people_told, "rows": people_told, "frames": people_told}
    assert found == one | many | dict.fromkeys(("WAY", "MERGED", "both"), PULLS)
    assert _synchronized(pool, monkeypatch) == [True] * CALLS
