"""U-HUB-automerge (timing, ADR-1191; the owner's decision of 2026-12-28, ADR-695 addendum, Review 1 of #3829): what
every statement the merge owners add or change takes on every single call in the hub's process, on a real PostgreSQL,
over the volume of the hub's own decision (`test_hubdecide_timing.py`: 50 repositories with 1,000 open pull
requests each, about 303,000 task links of 2,000 tasks, kept facts for every pull request, a quarter of them finished)
with the most merge owners an organization names (`owners.OWNERS_MAX`), each with a confirmed GitHub account, the
mirror's row of every finished pull request authored by one of them (the account way of `owners.CORE`) and three ended
requests of the hub's own pass on 1,000 heads:

- the selections of `agent_hub.automerge.unlinked` (`hubdecide._unlinked`: `_UNLINKED_PULLS`, and with the switch
  `hub_self_merge` `_UNLINKED_DRAFTS` and `_UNLINKED_REVIEWED`), while every pull request has an open link (none is
  found), while none has (the owner's are found) and while the pass leaves 600 alone (`unlinked.LEFT_OUT`);
- `unlinked.ROW` of one pull request;
- `owners.CORE` and `owners.ADMIN_OR_OWNER` where they sit: `holds.FACTS` in `hubfacts._KEPT_MANY`, `mergerules.FACT`
  and `ADMIN_OR_OWNER` in `reads._ROWS` (a report of 100 links) and the question of `prflow.ready._by_admin`;
- the setting's statements (`owners.answer` of 100 rows, and a save in a transaction that is rolled back);
- with `PUSHES` published heads on the branch of every finished pull request, one of them its present head (`HEADS`,
  ADR-695 addendum of 2026-12-29), all of the above with `owners.HEAD_OWN` in them, and by themselves `owners.holds`,
  `merging.requests.owner_hold` and `heads.published` (`heads_of`);
- the hub's own selections of finished pull requests that ask `owners.ADMIN_OR_OWNER`, `hubdecide._FINISHED_PULLS` and
  with the switch `hub_self_merge` `_REVIEWED_ONCE` under a rule for admins' pull requests, each statement by itself
  with the parameters of the hub's call `hubdecide._candidates`, also with no creating task, so `owners.HEAD_OWN` is
  asked of every one (`candidates`).

Every timed call is measured, none is left out as a warm-up (`every_call`). The maximum, 99th percentile and
median are printed only as an aid for reports. The test judges no time (ADR-3753): the slowest call of each statement
goes to `tests/platform/hub/measured.py` as its piece of work (`WORKS`), and the row `WORK <name>` of the response-time
list, entered from a measuring run, judges it at 100 ms."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.automerge import heads, hubdecide, hubfacts, owners, reads, selfmerge, unlinked
from agent_hub.crypto.ids import uuid7
from agent_hub.merging import requests as merge_requests
from agent_hub.outbox import bodies
from agent_hub.prflow import ready as prflow_ready
from tests.platform.hub.autofix.test_autofix_timing import figures
from tests.platform.hub.automerge.test_hubdecide_timing import CALLS, FINISHED, SEEDED, role
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.measured import measured as measured_work
from tests.platform.hub.pulls.routes.test_pulls_read_timing import SEED, V7
from tests.platform.hub.quiet import quiet

OWNED = f"""
INSERT INTO hub.org_merge_owner (org_id, person_id, set_by, set_at) VALUES (%(org)s, %(org)s, NULL, %(now)s);
INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)
SELECT %(org)s, {V7}, 'user', 'admin', 0 FROM generate_series(1, {owners.OWNERS_MAX - 1});
INSERT INTO hub.org_merge_owner (org_id, person_id, set_by, set_at)
SELECT org_id, principal_id, %(org)s, %(now)s FROM hub.org_member
WHERE org_id = %(org)s AND kind = 'user' AND role = 'admin' AND principal_id <> %(org)s;
INSERT INTO hub.github_account (user_id, account_id, named_at, confirmed_at)
SELECT person_id, 7000 + row_number() OVER (ORDER BY person_id), %(now)s, %(now)s FROM hub.org_merge_owner
WHERE org_id = %(org)s;
UPDATE hub.core_repo SET github_id = 900000 + split_part(full_name, '-', 2)::int WHERE org_id = %(org)s;
INSERT INTO hub.gh_pull (id, owner, repository_id, number, state, merged, draft, author_id, author_login, head_ref,
  head_sha, base_ref, base_sha, label_ids, labels, created_at, auto_merge, declared_switches, text_seq, text_digest,
  fact_digest, seq, as_of, written_at, source)
SELECT r.github_id * 10000 + p.number, 'dfxswiss', r.github_id, p.number, 'open', false, false,
  7001 + p.number %% {owners.OWNERS_MAX}, 'owner-' || p.number %% {owners.OWNERS_MAX}, 'feature', p.head_sha,
  'develop', repeat('c', 40), '{{}}', '{{}}', %(now)s, false, '{{}}', 1, decode(repeat('00', 32), 'hex'),
  decode(repeat('00', 32), 'hex'), 1, %(now)s, %(now)s, 'delivery'
FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id WHERE p.org_id = %(org)s AND p.number %% 4 = 0;
INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin, idempotency_key,
  state, reason, created_at, updated_at, ended_at)
SELECT {V7}, p.org_id, %(wg)s, lower(r.full_name), p.number, 'develop', p.head_sha, 'hub', 'owner',
  'owner-' || md5(p.id::text || '-' || a), 'refused',
  'policy_changed', %(now)s, %(now)s, %(now)s
FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id CROSS JOIN generate_series(1, 3) a
WHERE p.org_id = %(org)s AND p.number %% 4 = 0 AND p.number <= 80
"""
"""The merge owners, their accounts, the mirror's rows and the ended requests of the hub's own pass (module
docstring)."""
PUSHES = 10
"""The published heads of each finished pull request's branch (`hub.core_head_write`), one of them its current head."""
HEADS = f"""
INSERT INTO hub.core_head_write (operation_id, org_id, task_id, repo_id, branch, head_sha, at)
SELECT {V7}, p.org_id, (SELECT ct.task_id FROM hub.core_pull_task ct WHERE ct.repo_id = p.repo_id
  AND ct.number = p.number ORDER BY ct.at LIMIT 1), p.repo_id, COALESCE(p.head, 'feature-' || p.number),
  CASE WHEN a = 1 THEN p.head_sha ELSE md5(p.id::text || '-' || a) || repeat('0', 8) END,
  %(now)s - make_interval(mins => a)
FROM hub.core_pull p CROSS JOIN generate_series(1, {PUSHES}) a WHERE p.org_id = %(org)s AND p.number %% 4 = 0
"""
"""The heads the owners' tasks published (ADR-695, addendum of 2026-12-29): `PUSHES` on the branch of every finished
pull request, one of them its present head, which proves it to be the owner's (`owners.HEAD_OWN`)."""
OWNED_TABLES = (
    "hub.org_merge_owner",
    "hub.org_member",
    "hub.github_account",
    "hub.gh_pull",
    "hub.merge_request",
    "hub.core_head_write",
)
WORKS = (
    ("the seed's links", "merge_owners.unlinked_pulls"),
    ("no pull request linked", "merge_owners.unlinked_pulls"),
    ("600 left alone", "merge_owners.unlinked_pulls"),
    ("unlinked.ROW", "merge_owners.unlinked_row"),
    ("hubfacts.kept_many", "merge_owners.kept_many"),
    ("reads.rows", "merge_owners.reads_rows"),
    ("prflow.ready._by_admin", "merge_owners.ready_by_admin"),
    ("owners.answer", "merge_owners.answer"),
    ("owners.put", "merge_owners.put"),
    ("owners.holds", "merge_owners.holds"),
    ("requests.owner_hold", "merge_owners.owner_hold"),
    ("heads.published", "merge_owners.heads_published"),
    ("hubdecide._FINISHED_PULLS", "merge_owners.finished_pulls"),
    ("hubdecide._REVIEWED_ONCE", "merge_owners.reviewed_once"),
)
"""The piece of measured work of each figure (`tests/platform/hub/measured.py`, ADR-3753), by the start of its name: one
row `WORK <name>` per statement or read, which takes the slowest of its figures (`measured-work.csv`)."""


def every_call(call: Callable[..., object]) -> list[float]:
    """The seconds of `CALLS` calls, each one measured: none is left out as a warm-up."""
    durations = []
    for _ in range(CALLS):
        started = time.perf_counter()
        call()
        durations.append(time.perf_counter() - started)
    return durations


def links(owner: psycopg.Connection[Any], org: str, count: int) -> list[tuple[str, int, str]]:
    """`count` links of finished pull requests of the seed."""
    rows = owner.execute(
        "SELECT i.wg_id::text, i.epoch, i.tag FROM hub.pr_involvement i JOIN hub.core_pull_task ct ON ct.id = i.id"
        " WHERE ct.org_id = %s AND ct.number %% 4 = 0 ORDER BY ct.number, ct.repo_id LIMIT %s",
        (org, count),
    ).fetchall()
    return [(str(wg), int(epoch), str(tag)) for wg, epoch, tag in rows]


def finished_pulls(owner: psycopg.Connection[Any], org: str, count: int) -> list[tuple[UUID, int, Any]]:
    rows = owner.execute(
        "SELECT p.repo_id, p.number, f.built_at FROM hub.core_pull p JOIN hub.core_pull_facts f"
        " ON f.repo_id = p.repo_id AND f.number = p.number WHERE p.org_id = %s AND p.number %% 4 = 0"
        " ORDER BY f.built_at DESC, p.repo_id, p.number LIMIT %s",
        (org, count),
    ).fetchall()
    return [(repo, int(number), built) for repo, number, built in rows]


def selections(hub: Any, now: Any, name: str, measured: dict[str, list[float]], *, found: bool | None) -> None:
    """The selections of the hub's own pass, with and without the switch `hub_self_merge`; `found`: whether they find
    pull requests (None: not asked)."""
    for on in (False, True):
        selfmerge._BOUND[0] = on
        with hub.pool.connection() as connection:
            if found is not None:
                assert bool(hubdecide._unlinked(connection, now, None)[0]) is found
            measured[f"{name}, hub_self_merge {on}"] = every_call(
                lambda c=connection: hubdecide._unlinked(c, now, None)
            )


def heads_of(
    owner: psycopg.Connection[Any],
    connection: psycopg.Connection[Any],
    *,
    org: UUID,
    scene_: Any,
    one: tuple[UUID, int, Any],
    now: Any,
    measured: dict[str, list[float]],
) -> None:
    """The statements of the addendum of 2026-12-29 by themselves: the live question of the executor
    (`owners.holds`), the probes of a request without a link (`requests.owner_hold`), and the write of a published
    head in a transaction that is rolled back."""
    [(name,)] = owner.execute("SELECT full_name FROM hub.core_repo WHERE id = %s", (one[0],)).fetchall()
    keys: dict[str, Any] = {"org": org, "repo": str(name), "number": int(one[1])}
    assert isinstance(owners.holds(connection, **keys), bool)
    measured["owners.holds (executor._owner_gone)"] = every_call(lambda: owners.holds(connection, **keys))
    wg = UUID(str(scene_.wg))
    measured["requests.owner_hold"] = every_call(lambda: merge_requests.owner_hold(connection, wg=wg, **keys))
    [(task,)] = owner.execute("SELECT task_id FROM hub.core_head_write WHERE org_id = %s LIMIT 1", (org,)).fetchall()
    head = bodies.WrittenHead(repo=str(name), branch="feature-new", head_sha="d" * 40)

    def published() -> None:
        with connection.transaction(force_rollback=True):
            assert heads.published(
                connection, operation=UUID(uuid7()), org=org, task=task, kind="github.push", written=head, at=now
            )

    measured["heads.published, a head rolled back"] = every_call(published)


def candidates(
    owner: psycopg.Connection[Any],
    hub: Any,
    now: Any,
    org: str,
    *,
    database: HubDatabase,
    measured: dict[str, list[float]],
) -> None:
    """The hub's own selections of finished pull requests, which ask `owners.ADMIN_OR_OWNER` (Review 1 of #4172):
    `hubdecide._FINISHED_PULLS` and `_REVIEWED_ONCE` under a rule for admins' pull requests of every repository, each
    statement by itself with the parameters of the hub's call (`hubdecide._candidates`, which runs `_REVIEWED_ONCE` only
    with the switch `hub_self_merge`). Twice: as the seed's tasks created them (`admins.TASK`), and with no creating
    task, so the account way asks `owners.HEAD_OWN` of each - the present head the seed's push of the owner's task
    proves (`HEADS`)."""
    params: dict[str, Any] = {
        "fresh": now - timedelta(seconds=hubfacts.MAX_AGE_S),
        "limit": hubdecide.SCAN_LIMIT,
        "tried_repos": [],
        "tried_numbers": [],
        "tried_builts": [],
    }
    owner.execute(
        "INSERT INTO hub.core_merge_rule (org_id, repo, base, merge_after, pulls, set_at)"
        " SELECT org_id, lower(full_name), 'develop', 'review1', 'admins', now() FROM hub.core_repo WHERE org_id = %s"
        " ON CONFLICT (org_id, repo, base) DO NOTHING",
        (org,),
    )
    for case in ("created by the owner's tasks", "no creating task (owners.HEAD_OWN)"):
        if case.startswith("no creating task"):
            owner.execute("ALTER TABLE hub.core_pull_task DISABLE TRIGGER USER")
            owner.execute("UPDATE hub.core_pull_task SET role = 'read' WHERE org_id = %s AND role = 'created'", (org,))
            owner.execute("ALTER TABLE hub.core_pull_task ENABLE TRIGGER USER")
        quiet(database, "hub.core_merge_rule", "hub.core_pull_task")
        statements = (
            ("hubdecide._FINISHED_PULLS", hubdecide._FINISHED_PULLS),
            ("hubdecide._REVIEWED_ONCE", hubdecide._REVIEWED_ONCE),
        )
        with hub.pool.connection() as connection:
            for name, statement in statements:
                sql = statement.replace("{pulls}", "")
                print("pull requests found", name, case, len(connection.execute(sql, params).fetchall()))
                measured[f"{name}, {case}"] = every_call(lambda c=connection, s=sql: c.execute(s, params).fetchall())


@pytest.mark.timing
def test_the_statements_of_the_merge_owners_are_measured(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hub, scene_ = checkpoints.outbox.hub, checkpoints.scene
    org = str(scene_.org)
    values = {"org": org, "wg": str(scene_.wg), "user": scene_.reader.id, "now": hub.clock()}
    for statement in (*SEED.split(";"), *FINISHED.split(";")):
        if statement.strip():
            owner.execute(statement, values if "%(" in statement else None)
    role(owner, scene_, "admin")  # the seed's tasks belong to one person, a merge owner below
    for statement in (*OWNED.split(";"), *HEADS.split(";")):
        if statement.strip():
            owner.execute(statement, values)
    quiet(migrated_db, *SEEDED, *OWNED_TABLES)
    monkeypatch.setattr(selfmerge, "_BOUND", [False])
    now = hub.clock()
    measured: dict[str, list[float]] = {}
    selections(hub, now, "the seed's links", measured, found=None)
    owner.execute("UPDATE hub.task SET state = 'closed', closed_at = %s WHERE org_id = %s", (now, org))
    quiet(migrated_db, "hub.task")
    selections(hub, now, "no pull request linked", measured, found=True)
    left = finished_pulls(owner, org, 600)
    unlinked.LEFT.clear()
    unlinked.LEFT.update({(repo, number): (built, now + timedelta(hours=1)) for repo, number, built in left})
    try:
        selections(hub, now, "600 left alone", measured, found=True)
    finally:
        unlinked.LEFT.clear()
    one = left[0]
    [first] = owner.execute(  # a head with the three ended requests of the seed
        "SELECT repo_id, number, NULL FROM hub.core_pull WHERE org_id = %s AND number = 4 ORDER BY repo_id LIMIT 1",
        (org,),
    ).fetchall()
    asked = (first[0], int(first[1]), None)
    with hub.pool.connection() as connection:
        for name, (repo, number, _built) in (("one pull request", one), ("one with three ended requests", asked)):
            params = {"repo": repo, "number": number}
            assert connection.execute(unlinked.ROW, params).fetchone() is not None
            measured[f"unlinked.ROW, {name}"] = every_call(lambda c=connection, p=params: c.execute(unlinked.ROW, p))
        keys = links(owner, org, 100)
        assert len(keys) == 100
        measured["hubfacts.kept_many (holds.FACTS), 100 links"] = every_call(
            lambda c=connection: hubfacts.kept_many(c, keys, now)
        )
        measured["hubfacts.kept_many recorded, 100 links"] = every_call(
            lambda c=connection: hubfacts.kept_many(c, keys, now, records=True)
        )
        measured["reads.rows (ADMIN_OR_OWNER, mergerules.FACT), 100 links"] = every_call(
            lambda c=connection: reads.rows(c, keys)
        )
        row = (None, one[0], one[1])
        measured["prflow.ready._by_admin"] = every_call(lambda c=connection: prflow_ready._by_admin(c, row))
        org_id = UUID(org)
        assert len(owners.answer(connection, org_id)["owners"]) == owners.OWNERS_MAX
        measured["owners.answer, 100 persons"] = every_call(lambda c=connection: owners.answer(c, org_id))

        def saved() -> None:
            with connection.transaction(force_rollback=True):
                person = owners.Owner(UUID(org), False)
                owners.put(connection, org_id, UUID(str(scene_.admin.id)), person, now=now)

        measured["owners.put, an end rolled back"] = every_call(saved)
        heads_of(owner, connection, org=org_id, scene_=scene_, one=one, now=now, measured=measured)
    candidates(owner, hub, now, org, database=migrated_db, measured=measured)
    report(measured)


def report(measured: dict[str, list[float]]) -> None:
    """The figures of each statement, and its slowest call as its piece of work (`WORKS`)."""
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
        work = next(work for start, work in WORKS if name.startswith(start))
        measured_work(work, max(durations), name)  # its row `WORK <work>` takes the slowest figure, judged there alone
