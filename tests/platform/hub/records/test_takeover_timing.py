"""U-HUB-records take-over (timing, ADR-1191): every statement of the job `records.takeover`
(`agent_hub.records.takeover`, ADR-5847) stays within the maximum on each single call, on a real PostgreSQL, at a volume
like production's. `FIND` runs after every `outside_hold.wake`, so it counts most.

Seeded: `REPOS` coordinated repositories the hub covered before, each with `PULLS` pull requests, `OPEN` of them open;
beside each its row from outside the core repositories, a link its device named with `ROLES` involvement rows, two
review records of its present head and two of an earlier one with a finding each, and of every tenth a person's wait;
`TASKS` tasks that share these links and `UNNAMED` links without a name.

Measured, every call and never an average, in two states:

- **The day of the switch-over**: nothing is taken over yet, so `FIND` names every open pull request.
- **Any later day**: everything is taken over but `DUE` pull requests of each repository. `FIND`, and for the pull
  requests it names `HELD`, `SAME`, `TIES`, `WAITS`, `REVIEWS`, `COPY` and `COPY_FINDINGS`, each rolled back, so every
  call writes; then the take-over of whole pull requests, a whole pass, and `FIND` with nothing left.

Marked `timing`: only a measuring run runs it (ADR-3753). The test of every run makes the same calls in a small seed and
judges what they find and write, no time."""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
from datetime import timedelta
from functools import partial
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.http import maximum
from agent_hub.pulls import frames, signals
from agent_hub.pulls import store as pulls
from agent_hub.records import takeover
from tests.platform.hub.conftest import HubDatabase, uuid7
from tests.platform.hub.quiet import quiet
from tests.platform.hub.records.test_store import NOW
from tests.platform.hub.records.test_takeover import ON, SEALED, Hub

BOUND_MS = maximum.DEFAULT_MS
CALLS = 200
REPOS, PULLS, OPEN, DUE = 50, 1_000, 60, 1
TASKS, UNNAMED = 500, 5_000
ROLES = ("created", "pushed", "commented", "reviewed", "updated", "read")
SMALL = {"CALLS": 2, "REPOS": 2, "PULLS": 20, "OPEN": 12, "DUE": 1, "TASKS": 3, "UNNAMED": 6}
"""The volume of the test of every run."""
SEEDED = (
    "hub.core_repo",
    "hub.covered_repo",
    "hub.task",
    "hub.core_pull",
    "hub.core_pull_task",
    "hub.pull_record_pull",
    "hub.pull_record",
    "hub.pull_finding",
    "hub.pull_person_wait",
    "hub.pr_link",
    "hub.pr_link_pull",
    "hub.pr_link_auto_merge",
    "hub.pr_involvement",
)
"""The tables the seed fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
HEAD = "lpad(to_hex(r.github_id * 1000000 + {number}), 40, '{fill}')"
TAG = "substr(md5(o.id::text) || md5(o.number::text), 1, 42) || 'A'"
SEED = (
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
    " SELECT t.id, %(org)s, %(wg)s, %(person)s, 'working', %(now)s, %(now)s, %(now)s"
    " FROM unnest(%(tasks)s::uuid[]) AS t(id)",
    f"INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, github_id) SELECT {V7}, %(org)s,"
    " 'example-org/repo-' || n, %(now)s, n FROM generate_series(1, %(repos)s::integer) AS n",
    "INSERT INTO hub.covered_repo (id, org_id, full_name, github_id, state, due_at, first_seen_at)"
    f" SELECT {V7}, %(org)s, r.full_name, r.github_id, 'retired', %(now)s, %(now)s FROM hub.core_repo r"
    " WHERE r.org_id = %(org)s",
    "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
    " created_at, updated_at, closed_at, class, counted, merge_ready, release, read_at, written_by)"
    f" SELECT {V7}, %(org)s, r.id, n, 'Invented change', 'dev-one', true,"
    " CASE WHEN n <= %(open)s THEN 'open' ELSE 'closed' END, 'develop', 'feature/x',"
    f" {HEAD.format(number='n', fill='0')}, %(now)s - interval '1 day', %(now)s,"
    " CASE WHEN n > %(open)s THEN %(now)s::timestamptz END, 'draft', true, false, false, %(now)s, 'reconcile'"
    " FROM hub.core_repo r CROSS JOIN generate_series(1, %(pulls)s::integer) AS n WHERE r.org_id = %(org)s",
    "INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at,"
    f" updated_at) SELECT {V7}, p.org_id, %(wg)s, r.full_name, p.number, p.head_sha,"
    " (%(tasks)s::uuid[])[1 + (r.github_id * 31 + p.number) %% %(count)s], %(now)s, p.created_at, %(now)s"
    " FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id WHERE p.org_id = %(org)s",
    "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
    f" SELECT o.wg_id, 1, {TAG}, o.task_id, %(session)s, %(now)s FROM hub.pull_record_pull o WHERE o.org_id = %(org)s",
    "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_at)"
    f" SELECT o.wg_id, 1, {TAG}, o.org_id, o.repo, o.number, 'device', %(now)s FROM hub.pull_record_pull o"
    " WHERE o.org_id = %(org)s",
    "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
    f" SELECT {V7}, l.wg_id, l.epoch, l.tag, l.task_id, l.session_id, role, %(sealed)s, %(now)s, %(now)s"
    " FROM hub.pr_link l CROSS JOIN unnest(%(roles)s::text[]) AS role WHERE l.wg_id = %(wg)s",
    "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
    " SELECT %(wg)s, 2, substr(md5(n::text) || md5((n + 7)::text), 1, 42) || 'A',"
    " (%(tasks)s::uuid[])[1 + n %% %(count)s], %(session)s, %(now)s FROM generate_series(1, %(unnamed)s::integer) AS n",
    "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at)"
    " SELECT l.wg_id, l.epoch, l.tag, 'inherit', '{}', %(person)s, %(now)s FROM hub.pr_link l WHERE l.wg_id = %(wg)s",
    "INSERT INTO hub.pull_record (id, org_id, wg_id, pull_id, number, kind, head_sha, session_id, task_id, at, run,"
    f" passes, models, blockers, todos, hints) SELECT {V7}, o.org_id, o.wg_id, o.id, o.number, 'review',"
    f" CASE WHEN present THEN o.head_sha ELSE {HEAD.format(number='o.number', fill='f')} END, %(session)s, o.task_id,"
    " %(now)s - CASE WHEN present THEN interval '1 minute' ELSE interval '1 hour' END, run, 1, ARRAY[%(model)s],"
    " 0, 0, 1 FROM hub.pull_record_pull o JOIN hub.core_repo r ON r.org_id = o.org_id AND r.full_name = o.repo"
    " CROSS JOIN generate_series(1, 2) AS run CROSS JOIN unnest(ARRAY[true, false]) AS present"
    " WHERE o.org_id = %(org)s",
    "INSERT INTO hub.pull_finding (record_id, position, org_id, class) SELECT x.id, 1, x.org_id, 'hint'"
    " FROM hub.pull_record x WHERE x.org_id = %(org)s",
    "INSERT INTO hub.pull_person_wait (pull_id, org_id, login, set_at) SELECT o.id, o.org_id, 'dev-two', %(now)s"
    " FROM hub.pull_record_pull o WHERE o.org_id = %(org)s AND o.number %% 10 = 1",
)
"""What the hub keeps of every pull request outside the core repositories, and the core's rows of them."""
TAKEN = (
    "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source, at)"
    " SELECT i.id, n.org_id, r.id, n.number, i.task_id, i.session_id, i.id, i.role, 'operation', i.at"
    " FROM hub.pr_link_pull n JOIN hub.pr_involvement i USING (wg_id, epoch, tag)"
    " JOIN hub.core_repo r ON r.org_id = n.org_id AND r.full_name = n.repo"
    " WHERE n.org_id = %(org)s AND n.number > %(due)s AND (n.number <= %(open)s OR i.role = 'created')",
    "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run,"
    f" passes, models, blockers, todos, hints) SELECT {V7}, x.org_id, x.wg_id, r.id, x.number, x.kind, x.head_sha,"
    " x.session_id, x.task_id, x.at, x.run, x.passes, x.models, x.blockers, x.todos, x.hints FROM hub.pull_record x"
    " JOIN hub.pull_record_pull o ON o.id = x.pull_id AND o.head_sha = x.head_sha"
    " JOIN hub.core_repo r ON r.org_id = o.org_id AND r.full_name = o.repo"
    " WHERE x.org_id = %(org)s AND x.number > %(due)s",
    "INSERT INTO hub.pull_person_wait (pull_id, org_id, login, set_at) SELECT p.id, p.org_id, 'dev-two', %(now)s"
    " FROM hub.core_pull p WHERE p.org_id = %(org)s AND p.number %% 10 = 1 AND p.number > %(due)s",
)
"""The same after the take-over of every pull request but the first `DUE` of each repository."""

Took =dict[str, list[float]]
"""The time of every call in ms, by its name."""


@pytest.fixture(autouse=True)
def told(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nobody is told: what follows a take-over is measured where it is at home."""
    monkeypatch.setattr(signals, "on_recorded", lambda *_told: None)
    monkeypatch.setattr(frames, "send", lambda *_told: None)
    monkeypatch.setattr(takeover, "KEPT", takeover.Kept())


def _timed[T](took: Took, name: str, call: Callable[[], T]) -> T:
    started = time.perf_counter()
    found = call()
    took.setdefault(name, []).append((time.perf_counter() - started) * 1000)
    return found


def _statements(writer: psycopg.Connection[Any], org: UUID, item: takeover.Due, took: Took) -> None:
    """Each statement of the take-over of one pull request, as the job sends them, rolled back at the end."""
    values = {"repo": item.repo, "name": item.name, "number": item.number, "org": org, "since": item.since}
    pull = {"pull": item.pull, "before": item.before, "since": item.since}
    with writer.transaction() as transaction:
        asked = {"before": item.before, "org": org, "name": item.name, "number": item.number}
        assert _timed(took, "HELD", lambda: writer.execute(takeover.HELD, asked).fetchone()) == (False,)
        assert _timed(took, "SAME", lambda: takeover._same(writer, item))
        assert _timed(took, "TIES", lambda: writer.execute(takeover.TIES, values)).rowcount == len(ROLES)
        assert _timed(took, "WAITS", lambda: writer.execute(takeover.WAITS, pull)).rowcount == 1
        records = _timed(took, "REVIEWS", lambda: writer.execute(takeover.REVIEWS, pull).fetchall())
        assert [row[2] for row in records] == [1, 2]
        for row in records:
            ids = {"id": uuid7(), "repo": item.repo, "record": row[0]}
            _copied(writer, ids, took)
        raise psycopg.Rollback(transaction)


def _copied(writer: psycopg.Connection[Any], ids: dict[str, Any], took: Took) -> None:
    assert _timed(took, "COPY", lambda: writer.execute(takeover.COPY, ids).fetchone()) is not None
    assert _timed(took, "COPY_FINDINGS", lambda: writer.execute(takeover.COPY_FINDINGS, ids)).rowcount == 1


def _calls(writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], migrated_db: HubDatabase) -> Took:
    """Both states with every call of them (module docstring)."""
    org = uuid7()
    took: Took = {}
    values: dict[str, Any] = {
        "org": org,
        "wg": uuid7(),
        "person": uuid7(),
        "session": uuid7(),
        "tasks": [uuid7() for _ in range(TASKS)],
        "count": TASKS,
        "now": NOW,
        "repos": REPOS,
        "pulls": PULLS,
        "open": OPEN,
        "due": DUE,
        "unnamed": UNNAMED,
        "sealed": SEALED,
        "model": pulls.review2_model("example-org/repo-1", "develop") or "model-one",  # one whose Review 2 counts
        "roles": list(ROLES),
    }
    for statement in SEED:
        owner.execute(statement, values)
    quiet(migrated_db, *SEEDED)
    for _call in range(CALLS):
        found = _timed(took, "FIND, nothing taken over", lambda: takeover.find(writer, org))
        assert len(found) == REPOS * OPEN
    for statement in TAKEN:
        owner.execute(statement, values)
    quiet(migrated_db, *SEEDED)
    for call in range(CALLS):
        found = _timed(took, "FIND", lambda: takeover.find(writer, org))
        assert len(found) == REPOS * DUE
        assert all(item.same and item.ties and item.waits and item.reviews for item in found)
        _statements(writer, org, found[call % len(found)], took)
    hub = Hub(writer, org, ON)
    hub.now = NOW + timedelta(minutes=10)
    first = min(REPOS * DUE, takeover.PER_PASS)
    assert _timed(took, f"a pass over {first} pull requests", lambda: takeover.sweep(hub)) == first
    left = takeover.find(writer, org)
    assert len(left) == REPOS * DUE - first
    for item in left:
        done = _timed(took, "one pull request", partial(takeover._take, hub, org, item))
        assert done == takeover.Taken(True, 2)
    for _call in range(CALLS):
        assert _timed(took, "FIND, nothing left", lambda: takeover.find(writer, org)) == []
    return took


def _vacuumed(database: HubDatabase, *tables: str) -> None:
    """The statistics `quiet` gives the seeded tables, without its wait for the autovacuum and its checkpoint: the test
    of every run judges no time, so nothing of the server has to be idle."""
    with database.admin() as admin:
        for table in tables:
            admin.execute(f"VACUUM (ANALYZE, PARALLEL 0) {table}")


def test_each_statement_of_the_take_over_finds_and_writes_what_it_has_to(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, small in SMALL.items():
        monkeypatch.setattr(sys.modules[__name__], name, small)
    monkeypatch.setattr(sys.modules[__name__], "quiet", _vacuumed)
    took = _calls(writer, owner, migrated_db)
    assert len(took["FIND"]) == len(took["TIES"]) == SMALL["CALLS"]


@pytest.mark.timing
def test_every_statement_of_the_take_over_stays_within_the_maximum(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    took = _calls(writer, owner, migrated_db)
    for table in SEEDED:
        row = owner.execute(f"SELECT count(*) FROM {table}").fetchone()
        assert row is not None
        print(f"{table}: {row[0]} rows")
    for name, times in took.items():
        print(f"{name}: {len(times)} calls, slowest {max(times):.1f} ms, median {sorted(times)[len(times) // 2]:.1f}")
    # a pass is no statement and no transaction: it is as long as its pull requests, each in transactions of its own
    over = {name: max(times) for name, times in took.items() if max(times) > BOUND_MS and not name.startswith("a pass")}
    assert not over, over  # ADR-1191
