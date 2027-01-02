"""U-HUB-automerge (timing, ADR-1191; the owner's decision of 2026-12-28, ADR-695 addendum, Review 1 of #3829): what
every statement the merge owners add or change takes on every single call in the hub's process, on a real PostgreSQL,
over the volume of the hub's own decision (`test_hubdecide_timing.py`: 50 repositories with 1,000 open pull
requests each, about 303,000 task links of 2,000 tasks, kept facts for every pull request, a quarter of them finished)
with the most merge owners an organization names (`owners.OWNERS_MAX`), each with a confirmed GitHub account, the
mirror's row of every finished pull request authored by one of them (the account way of `owners.CORE`) and three ended
requests of the hub's own pass on 1,000 heads:

- the selections of `agent_hub.automerge.unlinked` (`hubdecide._unlinked`: `_UNLINKED_PULLS`, and with the switch
  `hub_self_merge` `_UNLINKED_DRAFTS` and `_UNLINKED_REVIEWED`), while every pull request has an open link (none is
  found), while none has (the owner's are found), while the pass leaves 600 alone (`unlinked.LEFT_OUT`) and after a week
  without an answer of GitHub (`outage`, follow-up of #4697: `OUTAGE_REQUESTS` = 1,440 ended requests of each of the
  `unlinked.PER_PASS` = 10 pull requests a pass decides, 14,400 in one window) and while all but the last repository's
  facts are stale (`STALE`, Review 2 of #3829), each state in a test of its own
  (`test_the_selections_of_the_merge_owners_are_measured`, Review 1 of #4440 at 362b5d17);
- `unlinked.ROW` of one pull request, also of one whose head has those `OUTAGE_REQUESTS` ended requests;
- `owners.CORE` and `owners.ADMIN_OR_OWNER` where they sit: `holds.FACTS` in `hubfacts._KEPT_MANY`, `mergerules.FACT`
  and `ADMIN_OR_OWNER` in `reads._ROWS` (a report of 100 links) and the question of `prflow.ready._by_admin`;
- the setting's statements (`owners.answer` of 100 rows, and a save in a transaction that is rolled back);
- with `PUSHES` published heads on the branch of every finished pull request, one of them its present head (`HEADS`,
  ADR-695 addendum of 2026-12-29), all of the above with `owners.HEAD_OWN` in them, and by themselves `owners.holds`,
  `merging.requests.owner_hold`, `heads.published` and `heads.wanted` (`heads_of`); GitHub's answer of the default
  branch's ancestry (ADR-695 addendum of 2026-12-30), `heads.answered`, `heads.doubted`, the old hub's row in doubt and
  `hub.core_head_chain` before its way back, in a test of its own over the repositories alone (`default_line_of`,
  Review 1 of #4440 at 362b5d17), so that neither test comes near pytest's limit of 180 seconds;
- the hub's own selections of finished pull requests that ask `owners.ADMIN_OR_OWNER`, `hubdecide._FINISHED_PULLS` and
  with the switch `hub_self_merge` `_REVIEWED_ONCE` under a rule for admins' pull requests, each statement by itself
  with the parameters of the hub's call `hubdecide._candidates`, also with no creating task, so `owners.HEAD_OWN` is
  asked of every one (`candidates`);
- every other statement that asks `owners.HEAD_OWN`, on a pull request whose present head a way back of
  `owners.CHAIN_MAX` less one write proves (`sites`): the decision's and the merge policy's row under both switches, the
  facts of the pull request flow, the device's review facts, a page of the replay and the attention's first statement.

Every timed call is measured, none is left out as a warm-up (`every_call`). The maximum, 99th percentile and
median are printed only as an aid for reports. The test judges no time (ADR-3753): the slowest call of each statement
goes to `tests/platform/hub/measured.py` as its piece of work (`WORKS`), and the row `WORK <name>` of the response-time
list, entered from a measuring run, judges it at the maximum."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.attention import jobs as attention_jobs
from agent_hub.attention import pulls as attention_pulls
from agent_hub.automerge import heads, hubdecide, hubfacts, owners, reads, selfmerge, unlinked
from agent_hub.crypto.ids import uuid7
from agent_hub.evaluation import decide, replay
from agent_hub.mergepolicy import engine
from agent_hub.merging import executor
from agent_hub.merging import requests as merge_requests
from agent_hub.outbox import bodies
from agent_hub.prflow import facts as prflow_facts
from agent_hub.prflow import ready as prflow_ready
from agent_hub.pulls import device_reviews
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
UPDATE hub.core_pull SET author = 'owner-' || number %% {owners.OWNERS_MAX} WHERE org_id = %(org)s AND number %% 4 = 0;
INSERT INTO hub.gh_pull (id, owner, repository_id, number, state, merged, draft, author_id, author_login, head_ref,
  head_sha, base_ref, base_sha, label_ids, labels, created_at, auto_merge, declared_switches, text_seq, text_digest,
  fact_digest, seq, as_of, written_at, source)
SELECT r.github_id * 10000 + p.number, 'dfxswiss', r.github_id, p.number, 'open', false, false,
  7001 + p.number %% {owners.OWNERS_MAX}, 'owner-' || p.number %% {owners.OWNERS_MAX}, 'feature', p.head_sha,
  'develop', repeat('c', 40), '{{}}', '{{}}', p.created_at, false, '{{}}', 1, decode(repeat('00', 32), 'hex'),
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
docstring); the reader's author of each such pull request names the mirror's login, which the account way compares
(follow-up of #4731 and #4777)."""
UNIQUE = """
UPDATE hub.core_pull SET head_sha = md5(id::text) || repeat('0', 8),
  mergeable_head_sha = md5(id::text) || repeat('0', 8)
WHERE org_id = %(org)s AND number %% 4 = 0;
UPDATE hub.core_pull_facts f SET head_sha = p.head_sha FROM hub.core_pull p
WHERE p.repo_id = f.repo_id AND p.number = f.number AND p.org_id = %(org)s AND p.number %% 4 = 0
"""
"""A head of its own for every finished pull request, as GitHub gives each branch, beside the seed's one head of all
(`test_pulls_read_timing.SEED`): the way back follows heads by `core_head_write_head`, which a head shared by a thousand
pull requests would make a range instead of a probe."""
OUTAGE_REQUESTS = 7 * 24 * 3600 // (executor.RECHECK_SECONDS * (2**executor.MAX_ATTEMPTS - 1))
"""The requests one head can get in a week in which GitHub answers nothing (follow-up of #4697): each ends after the
executor's growing waits (1, 2 and 4 minutes, `executor._LONGER`) for a reason that counts for no head
(`unlinked.PASSING`), and the next one follows, so 1,440."""
OUTAGE = f"""
INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin, idempotency_key,
  state, reason, attempts, created_at, updated_at, ended_at)
SELECT {V7}, p.org_id, %(wg)s, lower(r.full_name), p.number, 'develop', p.head_sha, 'hub', 'owner',
  'owner-' || md5(p.id::text || '-outage-' || a), 'failed',
  CASE WHEN a %% 2 = 0 THEN 'unclear' ELSE 'read_failed' END, {executor.MAX_ATTEMPTS},
  %(now)s - make_interval(mins => 7 * a), %(now)s - make_interval(mins => 7 * a - 7),
  %(now)s - make_interval(mins => 7 * a - 7)
FROM unnest(%(repos)s::uuid[], %(numbers)s::int[]) k(repo, number)
JOIN hub.core_pull p ON p.repo_id = k.repo AND p.number = k.number JOIN hub.core_repo r ON r.id = p.repo_id
CROSS JOIN generate_series(1, {OUTAGE_REQUESTS}) a
"""
"""`OUTAGE_REQUESTS` ended requests of the head of each given pull request, one every seven minutes back from now."""
PUSHES = 10
"""The published heads of each finished pull request's branch (`hub.core_head_write`), one of them its current head."""
GAPS = 20
"""The pushes of each repository the delivery ledger found the hub never stored (`hub.gh_delivery_gap`), all older than
the answer, so none voids it and each probe of `hub.core_head_chain` looks past them."""
STEPPED = heads.ANSWERS_MAX - heads.BASES_PER_READ - 1
"""The kept answers of a repository the turns of a read (`heads._OPEN`) step over before the `heads.BASES_PER_READ` + 1
due ones each turn takes (follow-up of #4558): every answer is seeded with its `due_at`, the first `STEPPED` valid or
not due yet, the rest due last in the order of every turn."""
HEADS = f"""
INSERT INTO hub.core_head_write (operation_id, org_id, task_id, repo_id, branch, head_sha, before_sha, created,
  boundaries, base_sha, at)
SELECT {V7}, p.org_id, (SELECT ct.task_id FROM hub.core_pull_task ct WHERE ct.repo_id = p.repo_id
  AND ct.number = p.number ORDER BY ct.at LIMIT 1), p.repo_id, COALESCE(p.head, 'feature-' || p.number),
  CASE WHEN a = 1 THEN p.head_sha ELSE md5(p.id::text || '-' || a) || repeat('0', 8) END,
  CASE WHEN a < {PUSHES} THEN md5(p.id::text || '-' || (a + 1)) || repeat('0', 8) END, a = {PUSHES},
  CASE WHEN a < {PUSHES} THEN ARRAY[md5(p.id::text || '-' || (a + 1)) || repeat('0', 8)] ELSE '{{}}' END,
  repeat('b', 40), %(now)s - make_interval(mins => a)
FROM hub.core_pull p CROSS JOIN generate_series(1, {PUSHES}) a WHERE p.org_id = %(org)s AND p.number %% 4 = 0;
UPDATE hub.core_repo SET default_branch = 'develop',
  github_id = COALESCE(github_id, 900000 + split_part(full_name, '-', 2)::int),
  ancestry_read_at = %(now)s - interval '1 minute',
  ancestry_github_id = COALESCE(github_id, 900000 + split_part(full_name, '-', 2)::int), ancestry_branch = 'develop',
  ancestry_tip = md5(id::text) || repeat('0', 8),
  ancestry_doubt_at = %(now)s - interval '1 hour'
WHERE org_id = %(org)s;
INSERT INTO hub.core_default_answer (org_id, repo_id, base, wanted_at, named_at, asked_at, contained_at, due_at)
SELECT r.org_id, r.id, CASE WHEN g = 1 THEN repeat('b', 40) ELSE md5(r.id::text || '-' || g) || repeat('0', 8) END,
  %(now)s - make_interval(secs => g), %(now)s - make_interval(secs => g),
  %(now)s - interval '1 minute' - make_interval(secs => g %% 7),
  CASE WHEN g %% 3 <> 0 AND g <= {STEPPED} THEN %(now)s - interval '1 minute' - make_interval(secs => g %% 7) END,
  CASE WHEN g > {STEPPED} THEN %(now)s - interval '1 second'
    WHEN g %% 3 <> 0 THEN %(now)s - interval '1 minute' - make_interval(secs => g %% 7)
    ELSE %(now)s + interval '1 hour' END
FROM hub.core_repo r CROSS JOIN generate_series(1, {heads.ANSWERS_MAX}) g WHERE r.org_id = %(org)s;
INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at, repository_id)
SELECT 'app:agent', md5(r.id::text || '-gap-' || g), 'push', 502, 'failed', %(now)s - interval '1 day',
  %(now)s - interval '1 hour' - make_interval(secs => g), r.github_id
FROM hub.core_repo r CROSS JOIN generate_series(1, {GAPS}) g WHERE r.org_id = %(org)s
"""
"""The heads the owners' tasks published (ADR-695, addendum of 2026-12-29): `PUSHES` on the branch of every finished
pull request, the first of them created the branch, each further one names the head before it, the last is its present
head, which the way back proves to be the owner's (`owners.HEAD_OWN`, `hub.core_head_chain`); each measured against a
head of its repository's default branch `develop`, which GitHub's answer of a read a minute ago names contained,
among `heads.ANSWERS_MAX` answers kept per repository (ADR-695 addendum of 2026-12-30: two thirds contained, a third
outside and asked again in an hour, and the last 17 due, each with its `due_at` and `named_at`, so the turns of
`heads.wanted` step over the contained ones, `STEPPED`), after a doubt an hour ago and `GAPS` pushes the ledger found
before it."""
WALK_PULLS = 500
"""The open pull requests of the repository the walk of `heads.wanted` goes over (`WALKED`)."""
WALK_DEPTH = 200
"""The heads of the way back of each of them, each measured against another head of the default branch."""


def walked(pulls: int, misses: int) -> str:
    """A repository of `pulls` open pull requests, each with a way back of `WALK_DEPTH` heads of a merge owner's task,
    each measured against another head of the default branch, and `misses` boundaries of each head besides the next one
    that no row names (a commit of somebody else)."""
    miss = ", md5(%(key)s::text || '-' || n || '-' || a || '-miss-{}') || repeat('0', 8)"
    others = "".join(miss.format(number) for number in range(misses))
    return f"""
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)
SELECT %(task)s, %(org)s, (SELECT w.id FROM hub.wg w WHERE w.org_id = %(org)s ORDER BY w.id LIMIT 1), %(org)s,
  'working', %(now)s, %(now)s, %(now)s;
INSERT INTO hub.org_merge_owner (org_id, person_id, set_by, set_at) VALUES (%(org)s, %(org)s, NULL, %(now)s)
  ON CONFLICT DO NOTHING;
INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, read_at, open_issues, reader, reconcile_seconds,
  github_id, default_branch)
VALUES (%(repo)s, %(org)s, 'dfxswiss/walked-{misses}', %(now)s, %(now)s, 0, 'ok', 60, 990001, 'develop');
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, labels, state, base, head, head_sha,
  created_at, updated_at, mergeable, mergeable_head_sha, ci, class, counted, merge_ready, release, read_at, written_by)
SELECT {V7}, %(org)s, %(repo)s, n, 'Pull ' || n, 'author', false, ARRAY['label'], 'open', 'develop', 'walk-' || n,
  md5(%(key)s::text || '-' || n || '-1') || repeat('0', 8), %(now)s, %(now)s, 'clean',
  md5(%(key)s::text || '-' || n || '-1') || repeat('0', 8), 'success', 'waiting', true, false, false, %(now)s,
  'reconcile'
FROM generate_series(1, {pulls}) n;
INSERT INTO hub.core_head_write (operation_id, org_id, task_id, repo_id, branch, head_sha, before_sha, created,
  boundaries, base_sha, at)
SELECT {V7}, %(org)s, %(task)s, %(repo)s, 'walk-' || n,
  md5(%(key)s::text || '-' || n || '-' || a) || repeat('0', 8), NULL,
  false, CASE WHEN a < {WALK_DEPTH} THEN ARRAY[md5(%(key)s::text || '-' || n || '-' || (a + 1)) || repeat('0', 8)
  {others}] ELSE '{{}}' END, md5(%(key)s::text || '-' || n || '-base-' || a) || repeat('0', 8),
  %(now)s - make_interval(secs => a)
FROM generate_series(1, {pulls}) n CROSS JOIN generate_series(1, {WALK_DEPTH}) a
"""


WALKED = walked(WALK_PULLS, 0)
"""`walked`: `WALK_PULLS` open pull requests with one boundary of each head (second analysis of #4457, point 5)."""
WIDE = walked(heads.PULLS_PER_READ, 3)
"""`walked`: one slice of open pull requests whose heads each name four boundaries, three of them without a row, the
most probes the walk takes (third analysis of #4457, point 7)."""


def kept(number: str = "NULL") -> str:
    """`heads.ANSWERS_MAX` answers kept in the repository of `walked`, the pull request of each `number` (an expression
    of `g`; NULL: a push's alone), each with its `due_at` and `named_at` (follow-up of #4558): the first `STEPPED`
    contained, the last 17 outside and due, so every turn of `heads.wanted` steps over all the contained ones first, by
    their older `due_at` and, where the answers are of pull requests, by their lower numbers (a base never asked or not
    due yet is no row a turn steps over before a due one: never asked is due, not due yet comes after it)."""
    return f"""
INSERT INTO hub.core_default_answer (org_id, repo_id, base, wanted_at, named_at, number, asked_at, contained_at, due_at)
SELECT %(org)s, %(repo)s, md5(%(key)s::text || '-answer-' || g) || repeat('0', 8), %(now)s - make_interval(secs => g),
  %(now)s - interval '3 hours' + make_interval(secs => g), {number},
  %(now)s - interval '2 hours' + make_interval(secs => g),
  CASE WHEN g <= {STEPPED} THEN %(now)s - interval '2 hours' + make_interval(secs => g) END,
  CASE WHEN g <= {STEPPED} THEN %(now)s - interval '2 hours' + make_interval(secs => g)
    ELSE %(now)s - interval '1 second' END
FROM generate_series(1, {heads.ANSWERS_MAX}) g
"""


KEPT = kept()
"""`kept` of the bases of pushes alone: the turns `pushed` and `waited` step over the most answers."""
OWNED_TABLES = (
    "hub.org_merge_owner",
    "hub.org_member",
    "hub.github_account",
    "hub.gh_pull",
    "hub.merge_request",
    "hub.core_head_write",
    "hub.core_repo",
    "hub.gh_delivery_gap",
)
WORKS = (
    ("the seed's links", "merge_owners.unlinked_pulls"),
    ("no pull request linked", "merge_owners.unlinked_pulls"),
    ("600 left alone", "merge_owners.unlinked_pulls"),
    ("a week without GitHub", "merge_owners.unlinked_pulls"),
    ("stale facts", "merge_owners.unlinked_pulls"),
    ("unlinked.ROW", "merge_owners.unlinked_row"),
    ("hubfacts.kept_many", "merge_owners.kept_many"),
    ("reads.rows", "merge_owners.reads_rows"),
    ("prflow.ready._by_admin", "merge_owners.ready_by_admin"),
    ("owners.answer", "merge_owners.answer"),
    ("owners.put", "merge_owners.put"),
    ("owners.holds", "merge_owners.holds"),
    ("requests.owner_hold", "merge_owners.owner_hold"),
    ("heads.published", "merge_owners.heads_published"),
    ("heads.wanted", "merge_owners.heads_published"),
    ("heads.pushed", "merge_owners.heads_published"),
    ("heads.expire", "merge_owners.default_pushed"),
    ("heads.answered", "merge_owners.default_pushed"),
    ("heads.doubted", "merge_owners.default_pushed"),
    ("hub.core_head_chain", "merge_owners.default_pushed"),
    ("hubdecide._FINISHED_PULLS", "merge_owners.finished_pulls"),
    ("hubdecide._REVIEWED_ONCE", "merge_owners.reviewed_once"),
    ("decide.row_statement", "merge_owners.decide_row"),
    ("engine.row_statement", "merge_owners.engine_row"),
    ("prflow.facts", "merge_owners.prflow_facts"),
    ("device_reviews", "merge_owners.device_reviews"),
    ("replay.DECISIONS", "merge_owners.replay_decisions"),
    ("attention.pulls.lacks_sent", "merge_owners.attention_follows"),
    ("several proofs of the longest way back", "merge_owners.deep_proofs"),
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
    asks: dict[str, Any] = {**keys, "now": now, "marked": []}
    assert isinstance(owners.holds(connection, **asks), bool)
    measured["owners.holds (executor._owner_gone)"] = every_call(lambda: owners.holds(connection, **asks))
    wg = UUID(str(scene_.wg))
    measured["requests.owner_hold"] = every_call(lambda: merge_requests.owner_hold(connection, wg=wg, **keys))
    [(task,)] = owner.execute("SELECT task_id FROM hub.core_head_write WHERE org_id = %s LIMIT 1", (org,)).fetchall()
    head = bodies.WrittenHead(repo=str(name), branch="feature-new", head_sha="d" * 40, before_sha="e" * 40)

    def published() -> None:
        with connection.transaction(force_rollback=True):
            assert heads.published(
                connection, operation=UUID(uuid7()), org=org, task=task, kind="github.push", written=head, at=now
            )

    measured["heads.published, a head rolled back"] = every_call(published)
    # what the reader asks GitHub about, over a slice of the repository's 1,000 open pull requests, the ways back of its
    # owners' heads and its kept answers (ADR-695 addendum of 2026-12-30)
    found = heads.wanted(connection, one[0])
    assert 0 < len(found.bases) <= heads.BASES_PER_READ
    measured["heads.wanted (reader.reconcile)"] = every_call(lambda: heads.wanted(connection, one[0]))


def default_line_of(
    connection: psycopg.Connection[Any], repo: UUID, now: Any, measured: dict[str, list[float]]
) -> None:
    """The statements of GitHub's answer of the default branch's ancestry (ADR-695 addendum of 2026-12-30): the
    reader's `heads.answered` of a newer and of an older read, the hand-off's `heads.doubted` of a plain push, a forced
    push and a push of another repository, the old hub's row in doubt through the trigger `core_default_head_doubt`,
    and `hub.core_head_chain` of a head no row names past the repository's gaps and of one after a doubt, each in a
    transaction that is rolled back."""
    [(github_id, kept)] = connection.execute(
        "SELECT github_id, count(*) FROM hub.core_repo r JOIN hub.core_default_answer a ON a.repo_id = r.id"
        " WHERE r.id = %s GROUP BY r.github_id",
        (repo,),
    ).fetchall()
    assert kept == heads.ANSWERS_MAX
    ask = heads.wanted(connection, repo)
    assert len(ask.bases) == heads.BASES_PER_READ
    assert ask.tip is not None
    measured["heads.wanted, the kept answers of a repository"] = every_call(lambda: heads.wanted(connection, repo))

    def answered(began: Any, stored: bool) -> None:
        with connection.transaction(force_rollback=True):
            values: dict[str, Any] = {"github_id": github_id, "branch": "develop", "tip": ask.tip}
            answers = dict.fromkeys(ask.asked, True)
            found = heads.answered(connection, repo, ask=ask, answers=answers, began=began, now=now, **values)
            assert found is stored

    measured["heads.answered, a newer read rolled back"] = every_call(lambda: answered(now, True))
    older = now - timedelta(hours=2)
    measured["heads.answered, an older read rolled back"] = every_call(lambda: answered(older, False))

    def doubted(plain: bool, named: int) -> None:
        with connection.transaction(force_rollback=True):
            heads.doubted(connection, repo, branch="develop", plain=plain, github_id=named, now=now)

    measured["heads.doubted, a plain push rolled back"] = every_call(lambda: doubted(True, github_id))
    measured["heads.doubted, a forced push rolled back"] = every_call(lambda: doubted(False, github_id))
    measured["heads.doubted, another repository rolled back"] = every_call(lambda: doubted(True, github_id + 1))

    def old_hub() -> None:
        with connection.transaction(force_rollback=True):
            connection.execute(
                "INSERT INTO hub.core_default_head (org_id, repo_id, branch, sha, line, at)"
                " SELECT org_id, id, 'develop', NULL, NULL, %s FROM hub.core_repo WHERE id = %s",
                (now, repo),
            )

    measured["heads.doubted, the old hub's row in doubt rolled back"] = every_call(old_hub)
    chain = "SELECT hub.core_head_chain(%s, 'develop', %s)"
    assert connection.execute(chain, (repo, "d" * 40)).fetchone() == (None,)
    measured["hub.core_head_chain, an unknown head past the gaps"] = every_call(
        lambda: connection.execute(chain, (repo, "d" * 40)).fetchone()
    )

    def after_a_doubt() -> None:
        with connection.transaction(force_rollback=True):
            heads.doubted(connection, repo, branch="develop", plain=False, github_id=github_id, now=now)
            assert connection.execute(chain, (repo, "d" * 40)).fetchone() == (None,)

    measured["hub.core_head_chain, after a doubt rolled back"] = every_call(after_a_doubt)


def ruled(owner: psycopg.Connection[Any], org: str) -> None:
    """A rule for admins' pull requests of every repository."""
    owner.execute(
        "INSERT INTO hub.core_merge_rule (org_id, repo, base, merge_after, pulls, set_at)"
        " SELECT org_id, lower(full_name), 'develop', 'review1', 'admins', now() FROM hub.core_repo WHERE org_id = %s"
        " ON CONFLICT (org_id, repo, base) DO NOTHING",
        (org,),
    )


def uncreated(owner: psycopg.Connection[Any], org: str) -> None:
    """No task of the seed created its pull request."""
    owner.execute("ALTER TABLE hub.core_pull_task DISABLE TRIGGER USER")
    owner.execute("UPDATE hub.core_pull_task SET role = 'read' WHERE org_id = %s AND role = 'created'", (org,))
    owner.execute("ALTER TABLE hub.core_pull_task ENABLE TRIGGER USER")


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
        # the first window of the sweep (`hubdecide._window`), as `test_hubdecide_timing.values_of` asks it
        "after_repo": hubdecide.FINISHED_START[0],
        "after_number": hubdecide.FINISHED_START[1],
    }
    ruled(owner, org)
    for case in ("created by the owner's tasks", "no creating task (owners.HEAD_OWN)"):
        if case.startswith("no creating task"):
            uncreated(owner, org)
        quiet(database, "hub.core_merge_rule", "hub.core_pull_task")
        statements = (
            ("hubdecide._FINISHED_PULLS", hubdecide._FINISHED_PULLS),
            ("hubdecide._REVIEWED_ONCE", hubdecide._REVIEWED_ONCE),
        )
        with hub.pool.connection() as connection:
            for name, statement in statements:
                sql = statement.replace("{pulls}", "").replace("{window}", str(hubdecide.FINISHED_WINDOW_LIMIT))
                print("pull requests found", name, case, len(connection.execute(sql, params).fetchall()))
                measured[f"{name}, {case}"] = every_call(lambda c=connection, s=sql: c.execute(s, params).fetchall())


LONG = f"""
INSERT INTO hub.core_head_write (operation_id, org_id, task_id, repo_id, branch, head_sha, before_sha, created,
  boundaries, base_sha, at)
SELECT {V7}, p.org_id, w.task_id, p.repo_id, w.branch,
  CASE WHEN a = 1 THEN p.head_sha ELSE md5(p.id::text || '-long-' || a) || repeat('0', 8) END,
  CASE WHEN a < %(chain)s THEN md5(p.id::text || '-long-' || (a + 1)) || repeat('0', 8) END, a = %(chain)s,
  CASE WHEN a < %(chain)s THEN ARRAY[md5(p.id::text || '-long-' || (a + 1)) || repeat('0', 8)] ELSE '{{}}' END,
  repeat('b', 40), %(now)s - make_interval(secs => a)
FROM hub.core_pull p CROSS JOIN generate_series(1, %(chain)s) a
JOIN LATERAL (SELECT task_id, branch FROM hub.core_head_write h WHERE h.repo_id = p.repo_id
  AND h.head_sha = p.head_sha AND h.branch = p.head LIMIT 1) w ON true
WHERE p.repo_id = %(repo)s AND p.number = %(number)s
"""
"""A second line of boundaries below the measured pull request's present head, beside its line of `PUSHES` pushes and
newer than it, so the proof holds `owners.CHAIN_MAX` heads, the most that proves it: `hub.core_head_chain` follows the
newest row of each head."""


def sites(
    owner: psycopg.Connection[Any],
    hub: Any,
    now: Any,
    org: str,
    one: tuple[UUID, int, Any],
    *,
    database: HubDatabase,
    measured: dict[str, list[float]],
) -> None:
    """Every other statement that asks `owners.HEAD_OWN` (Review 1 of #4172 at 983641ed, finding 3), each by itself on
    the pull request `one`, whose present head the way back proves over `owners.CHAIN_MAX` heads (`LONG`), with
    no creating task, so `owners.ADMIN_OR_OWNER` asks the way of each pull request (after `candidates`): the decision's
    row (`evaluation.decide.row_statement`) and the merge policy's (`mergepolicy.engine.row_statement`) under both
    switches each, the facts of the pull request flow (`prflow.facts`, printed with the volume they are read from), the
    device's review facts (`pulls.device_reviews.BY_NUMBER`, `BY_HEAD`) and the first statement of the attention's pull
    requests of 100 tasks (`attention.pulls.lacks_sent`)."""
    repo, number, _built = one
    owner.execute(LONG, {"repo": repo, "number": number, "chain": owners.CHAIN_MAX, "now": now})
    owner.execute("UPDATE hub.core_repo SET default_branch = 'develop' WHERE org_id = %s", (org,))
    quiet(database, "hub.core_head_write", "hub.core_repo")
    [(name, head)] = owner.execute(
        "SELECT r.full_name, p.head_sha FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
        " WHERE p.repo_id = %s AND p.number = %s",
        (repo, number),
    ).fetchall()
    [(request,)] = owner.execute(
        "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin,"
        " idempotency_key, state, reason, created_at, updated_at, ended_at) SELECT %s, %s, wg_id, lower(%s), %s,"
        " 'develop', %s, 'hub', 'owner', 'owner-sites', 'refused', 'policy_changed', %s, %s, %s"
        " FROM hub.merge_request WHERE org_id = %s LIMIT 1 RETURNING id",
        (UUID(uuid7()), org, name, number, head, now, now, now, org),
    ).fetchall()
    quiet(database, "hub.merge_request")
    tasks = [  # the tasks with the most links to the owners' finished pull requests first
        row[0]
        for row in owner.execute(
            "SELECT task_id FROM hub.core_pull_task WHERE org_id = %s AND number %% 4 = 0 GROUP BY task_id"
            " ORDER BY count(*) DESC, task_id LIMIT %s",
            (org, attention_jobs.BATCH),
        )
    ]
    reviews = {"org": org, "name": name, "head": head, "number": number, "same": device_reviews.SAME_HEAD}
    [(kept_facts, linked)] = owner.execute(
        "SELECT (SELECT count(*) FROM hub.core_pull_facts), (SELECT count(*) FROM hub.core_pull_task)"
    ).fetchall()
    volume = f"{kept_facts:,} kept facts, {linked:,} task links"
    with hub.pool.connection() as connection:
        found = connection.execute(
            "SELECT hub.core_head_chain(%s, (SELECT head FROM hub.core_pull WHERE repo_id = %s AND number = %s), %s)",
            (repo, repo, number, head),
        ).fetchone()
        assert found is not None
        assert found[0], "the long way back proves the head"
        statements: list[tuple[str, str, Any]] = []
        for classes in (False, True):
            for records in (False, True):
                switches = f"finding_classes {classes}, records_decide {records}"
                statements.append(
                    (
                        f"decide.row_statement, {switches}",
                        decide.row_statement(classes=classes, records=records),
                        (repo, number),
                    )
                )
                statements.append(
                    (
                        f"engine.row_statement, {switches}",
                        engine.row_statement(classes=classes, records=records),
                        (request,),
                    )
                )
        statements += [
            (f"prflow.facts._FACTS ({volume})", prflow_facts._FACTS, (repo, number)),
            (f"prflow.facts._FACTS_RECORDED ({volume})", prflow_facts._FACTS_RECORDED, (repo, number)),
            ("device_reviews.BY_NUMBER", device_reviews.BY_NUMBER, reviews),
            ("device_reviews.BY_HEAD", device_reviews.BY_HEAD, reviews),
        ]
        for label, sql, params in statements:
            print("rows", label, len(connection.execute(sql, params).fetchall()))
            measured[label] = every_call(lambda c=connection, s=sql, p=params: c.execute(s, p).fetchall())
        for name, count in (("jobs.PULLED", attention_jobs.PULLED), ("jobs.BATCH", attention_jobs.BATCH)):
            some = tasks[:count]
            print("tasks with an open pull request", name, len(attention_pulls.lacks_sent(connection, some, now)()))
            measured[f"attention.pulls.lacks_sent, {name} tasks"] = every_call(
                lambda c=connection, s=some: attention_pulls.lacks_sent(c, s, now)
            )


def seeded(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> tuple[Any, Any, str, Any]:
    """The volume of the module docstring, written and quieted: the hub, the scene, the organization and the time."""
    hub, scene_ = checkpoints.outbox.hub, checkpoints.scene
    org = str(scene_.org)
    values = {"org": org, "wg": str(scene_.wg), "user": scene_.reader.id, "now": hub.clock()}
    for statement in (*SEED.split(";"), *FINISHED.split(";")):
        if statement.strip():
            owner.execute(statement, values if "%(" in statement else None)
    role(owner, scene_, "admin")  # the seed's tasks belong to one person, a merge owner below
    for statement in (*UNIQUE.split(";"), *OWNED.split(";"), *HEADS.split(";")):
        if statement.strip():
            owner.execute(statement, values)
    quiet(migrated_db, *SEEDED, *OWNED_TABLES)
    monkeypatch.setattr(selfmerge, "_BOUND", [False])
    return hub, scene_, org, hub.clock()


def closed(owner: psycopg.Connection[Any], migrated_db: HubDatabase, org: str, now: Any) -> None:
    """Every task of the seed closed, so no pull request has an open link."""
    owner.execute("UPDATE hub.task SET state = 'closed', closed_at = %s WHERE org_id = %s", (now, org))
    quiet(migrated_db, "hub.task")


def unasked(owner: psycopg.Connection[Any], pulls: list[tuple[UUID, int]]) -> None:
    """None of `pulls` keeps one of the seed's three requests refused `policy_changed`, which would end its head for
    this path (`unlinked.head_asked`)."""
    owner.execute(
        "DELETE FROM hub.merge_request m USING unnest(%s::uuid[], %s::int[]) k(repo, number)"
        " JOIN hub.core_repo r ON r.id = k.repo WHERE m.org_id = r.org_id AND m.repo = lower(r.full_name)"
        " AND m.number = k.number",
        ([repo for repo, _number in pulls], [number for _repo, number in pulls]),
    )


def outage(
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    scene_: Any,
    pulls: list[tuple[UUID, int]],
    now: Any,
) -> None:
    """A week without an answer of GitHub on the present head of each of `pulls` (`OUTAGE`), instead of the seed's three
    requests (`unasked`)."""
    values = {
        "repos": [repo for repo, _number in pulls],
        "numbers": [number for _repo, number in pulls],
        "wg": str(scene_.wg),
        "now": now,
    }
    unasked(owner, pulls)
    assert owner.execute(OUTAGE, values).rowcount == OUTAGE_REQUESTS * len(pulls)
    quiet(migrated_db, "hub.merge_request")


def swept(hub: Any, now: Any) -> tuple[list[tuple[UUID, int]], set[tuple[UUID, int]]]:
    """The first window of the sweep over the finished pull requests: its keys, and those of this path."""
    with hub.pool.connection() as connection:
        (name, keys, ours), *_rest = hubdecide._unlinked(connection, now, None)[1]
    assert name == "pulls"
    return keys, ours


STALE = "stale facts before the last repository"
"""The state in which every finished pull request but those of the last repository has stale facts (Review 2 of #3829,
to-do 25): the windows from the start hold none of this path, and before they read as many keys as it took to find
`hubdecide.UNLINKED_ASKED_LIMIT` with fresh facts, more than 12,000."""
STALE_FACTS = """
UPDATE hub.core_pull_facts SET built_at = %(old)s WHERE org_id = %(org)s
AND repo_id <> (SELECT r.id FROM hub.core_repo r WHERE r.org_id = %(org)s ORDER BY r.id DESC LIMIT 1)
"""


@pytest.mark.timing
@pytest.mark.parametrize(
    "state", ["the seed's links", "no pull request linked", "600 left alone", "a week without GitHub", STALE]
)
def test_the_selections_of_the_merge_owners_are_measured(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    state: str,
) -> None:
    """The selections of `agent_hub.automerge.unlinked` in one `state` of the seed each, so that every test stays well
    within pytest's limit of 180 seconds (Review 1 of #4440 at 362b5d17: the six selections of 200 calls each took most
    of the 180 seconds of one test on a slower VM). After a week without GitHub (`outage`) the pull requests with the
    long history are the first `unlinked.PER_PASS` of the sweep's window, and each still is one of this path."""
    hub, scene_, org, now = seeded(checkpoints, owner, migrated_db, monkeypatch)
    measured: dict[str, list[float]] = {}
    if state == "the seed's links":
        selections(hub, now, state, measured, found=None)
    elif state == "no pull request linked":
        closed(owner, migrated_db, org, now)
        selections(hub, now, state, measured, found=True)
    elif state == "a week without GitHub":
        closed(owner, migrated_db, org, now)
        long = swept(hub, now)[0][: unlinked.PER_PASS]
        assert len(long) == unlinked.PER_PASS
        outage(owner, migrated_db, scene_, long, now)
        assert set(long) <= swept(hub, now)[1], "a head without an answer of GitHub is no longer asked for"
        selections(hub, now, state, measured, found=True)
    elif state == STALE:
        closed(owner, migrated_db, org, now)
        owner.execute(STALE_FACTS, {"org": org, "old": now - timedelta(days=1)})
        quiet(migrated_db, "hub.core_pull_facts")
        keys, ours = swept(hub, now)
        assert (len(keys), ours) == (hubdecide.UNLINKED_ASKED_LIMIT, set()), "the window walked past its keys"
        selections(hub, now, state, measured, found=False)
    else:
        closed(owner, migrated_db, org, now)
        left = finished_pulls(owner, org, 600)
        unlinked.LEFT.clear()
        unlinked.LEFT.update({(repo, number): (built, now + timedelta(hours=1)) for repo, number, built in left})
        try:
            selections(hub, now, state, measured, found=True)
        finally:
            unlinked.LEFT.clear()
    report(measured)


@pytest.mark.timing
def test_the_statements_of_the_merge_owners_are_measured(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every statement of the module docstring but the selections of `unlinked`
    (`test_the_selections_of_the_merge_owners_are_measured`), the replay of the decisions
    (`test_the_pages_of_the_replay_are_measured`) and the line of the default branch
    (`test_the_statements_of_the_default_line_are_measured`)."""
    hub, scene_, org, now = seeded(checkpoints, owner, migrated_db, monkeypatch)
    measured: dict[str, list[float]] = {}
    closed(owner, migrated_db, org, now)
    left = finished_pulls(owner, org, 600)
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
        measured["prflow.ready._by_admin"] = every_call(lambda c=connection: prflow_ready._by_admin(c, row, now, []))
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
    sites(owner, hub, now, org, one, database=migrated_db, measured=measured)
    # last, so that no figure above is of another volume: the decision's row after a week without GitHub (`outage`)
    long = next((repo, number) for repo, number, _built in left if number > 80 and (repo, number) != one[:2])
    outage(owner, migrated_db, scene_, [long], now)
    with hub.pool.connection() as connection:
        params = {"repo": long[0], "number": long[1]}
        found = connection.execute(unlinked.ROW, params).fetchone()
        assert found is not None
        assert (found[21], found[23]) == (False, OUTAGE_REQUESTS)  # asked for again, and its requests so far
        measured["unlinked.ROW, a week without GitHub"] = every_call(
            lambda c=connection, p=params: c.execute(unlinked.ROW, p)
        )
    report(measured)


DECIDED = f"""
INSERT INTO hub.core_pull_decision (repo_id, number, org_id, head_sha, assessed_sha, verdict, blockers, rule_version,
  assessed_at, facts_built_at, source_changed_at)
SELECT p.repo_id, p.number, p.org_id, p.head_sha, p.head_sha, CASE WHEN p.number %% 4 = 0 THEN 'merge' ELSE 'wait' END,
  CASE WHEN p.number %% 4 = 0 THEN ARRAY[]::text[] ELSE ARRAY['ci_pending', 'review1_missing'] END, '{engine.VERSION}',
  %(now)s, %(now)s, p.changed_at
FROM hub.core_pull p WHERE p.org_id = %(org)s
"""
"""The stored decision of every pull request, which `SEED` leaves to the route's own test: the replay reads these."""
REPLAY_CALLS = 40
"""The calls of a page of the replay in each state, every one measured: each reads `replay.PAGE` rows."""


@pytest.mark.timing
def test_the_pages_of_the_replay_are_measured(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A page of the replay of the decisions (`evaluation.replay.DECISIONS`), full in every call and the first call
    measured like the others (to-do of #5480): `mergerules.FACT` of each row asks the rules of its repository, which
    has none at first, and with one the owner's way of each pull request, by its creating task and without one. A test
    of its own, so that each stays well within pytest's limit of 180 seconds."""
    hub, _scene, org, now = seeded(checkpoints, owner, migrated_db, monkeypatch)
    closed(owner, migrated_db, org, now)
    owner.execute(DECIDED, {"org": org, "now": now})
    quiet(migrated_db, "hub.core_pull_decision")
    page = {"repo": UUID(int=0), "number": 0, "since": now - timedelta(days=30), "limit": replay.PAGE}
    measured: dict[str, list[float]] = {}
    for case in ("without a rule", "with a rule of each repository", "with a rule and no creating task"):
        if case == "with a rule of each repository":
            ruled(owner, org)
        elif case == "with a rule and no creating task":
            uncreated(owner, org)
        quiet(migrated_db, "hub.core_merge_rule", "hub.core_pull_task")
        durations = []
        with hub.pool.connection() as connection:
            for _ in range(REPLAY_CALLS):
                started = time.perf_counter()
                rows = connection.execute(replay.DECISIONS, page).fetchall()
                durations.append(time.perf_counter() - started)
                assert len(rows) == replay.PAGE, case
        measured[f"replay.DECISIONS, a page {case}"] = durations
    report(measured)


DEEP = "several proofs of the longest way back"
"""The state in which the first `unlinked.PER_PASS` pull requests of the sweep's window each have a way back of
`owners.CHAIN_MAX` heads (`LONG`) and no ended request (`unasked`; Review 2 of #5035, to-do 60)."""
DEEP_CALLS = 40
"""The calls of each statement in that state, every one measured: each follows up to `unlinked.PER_PASS` such ways."""


@pytest.mark.timing
def test_the_lists_with_several_deep_proofs_are_measured(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`sites` measures one pull request whose proof takes the longest way back; a list asks `owners.HEAD_OWN` of each
    of its pull requests in one statement. Measured here with several of them in one list (`DEEP`): the selections of
    `unlinked`, `hubfacts.kept_many` and `reads.rows` of 100 links with theirs among them, and the hub's own selections
    of finished pull requests, these and `reads.rows` also with no creating task, so the way of each is asked
    (`candidates`), and so for the attention's pull requests of the tasks that wrote to them
    (`attention.pulls.lacks_sent`; Review 2 of #5144)."""
    hub, _scene, org, now = seeded(checkpoints, owner, migrated_db, monkeypatch)
    monkeypatch.setitem(globals(), "CALLS", DEEP_CALLS)
    closed(owner, migrated_db, org, now)
    deep = swept(hub, now)[0][: unlinked.PER_PASS]
    assert len(deep) == unlinked.PER_PASS
    unasked(owner, deep)
    for repo, number in deep:
        chain = {"repo": repo, "number": number, "chain": owners.CHAIN_MAX, "now": now}
        assert owner.execute(LONG, chain).rowcount == owners.CHAIN_MAX
    quiet(migrated_db, "hub.core_head_write", "hub.merge_request")
    assert set(deep) <= swept(hub, now)[1], "the longest way back proves each of these heads"
    theirs = owner.execute(
        "SELECT DISTINCT i.wg_id::text, i.epoch, i.tag FROM unnest(%s::uuid[], %s::int[]) k(repo, number)"
        " JOIN hub.core_pull_task ct ON ct.repo_id = k.repo AND ct.number = k.number"
        " JOIN hub.pr_involvement i ON i.id = ct.id",
        ([repo for repo, _number in deep], [number for _repo, number in deep]),
    ).fetchall()
    keys = [(str(wg), int(epoch), str(tag)) for wg, epoch, tag in theirs]
    keys = list(dict.fromkeys([*keys, *links(owner, org, 100)]))[:100]
    assert (len(theirs) >= len(deep), len(keys)) == (True, 100)
    measured: dict[str, list[float]] = {}
    selections(hub, now, "unlinked", measured, found=True)
    with hub.pool.connection() as connection:
        measured["hubfacts.kept_many"] = every_call(lambda c=connection: hubfacts.kept_many(c, keys, now))
        measured["reads.rows"] = every_call(lambda c=connection: reads.rows(c, keys))
    candidates(owner, hub, now, org, database=migrated_db, measured=measured)
    tasks = [  # the tasks that wrote to the pull requests with the longest ways first
        row[0]
        for row in owner.execute(
            "SELECT ct.task_id FROM hub.core_pull_task ct LEFT JOIN unnest(%s::uuid[], %s::int[]) k(repo, number)"
            " ON k.repo = ct.repo_id AND k.number = ct.number WHERE ct.org_id = %s AND ct.number %% 4 = 0"
            " GROUP BY ct.task_id ORDER BY count(k.repo) DESC, ct.task_id LIMIT %s",
            ([repo for repo, _number in deep], [number for _repo, number in deep], org, attention_jobs.BATCH),
        )
    ]
    with hub.pool.connection() as connection:
        measured["reads.rows, no creating task"] = every_call(lambda c=connection: reads.rows(c, keys))
        for name, count in (("jobs.PULLED", attention_jobs.PULLED), ("jobs.BATCH", attention_jobs.BATCH)):
            some = tasks[:count]
            print("tasks with an open pull request", name, len(attention_pulls.lacks_sent(connection, some, now)()))
            measured[f"attention.pulls.lacks_sent, {name} tasks"] = every_call(
                lambda c=connection, s=some: attention_pulls.lacks_sent(c, s, now)
            )
    report({f"{DEEP}: {name}": durations for name, durations in measured.items()})


@pytest.mark.timing
def test_the_statements_of_the_default_line_are_measured(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """GitHub's answer of the default branch's ancestry by itself (`default_line_of`, ADR-695 addendum of 2026-12-30),
    over the seed's repositories (the first statement of `test_pulls_read_timing.SEED`), each with
    `heads.ANSWERS_MAX` kept answers and `GAPS` gaps (`HEADS`): its statements read and write `hub.core_repo` and
    `hub.core_default_answer` and read `hub.gh_delivery_gap` only, so the pull requests of the seed of
    `test_the_statements_of_the_merge_owners_are_measured` are left out and each test stays well within pytest's limit
    (Review 1 of #4440 at 362b5d17); `heads.wanted`, which reads the open pull requests, is measured there
    (`heads_of`)."""
    hub, scene_ = checkpoints.outbox.hub, checkpoints.scene
    org = str(scene_.org)
    values = {"org": org, "wg": str(scene_.wg), "user": scene_.reader.id, "now": hub.clock()}
    repos, *_ = SEED.split(";")
    _write_heads, *line = HEADS.split(";")
    for statement in (repos, *line):
        owner.execute(statement, values)
    quiet(migrated_db, "hub.core_repo", "hub.gh_delivery_gap")
    [(repo,)] = owner.execute(
        "SELECT id FROM hub.core_repo WHERE org_id = %s ORDER BY full_name LIMIT 1", (org,)
    ).fetchall()
    measured: dict[str, list[float]] = {}
    with hub.pool.connection() as connection:
        default_line_of(connection, repo, hub.clock(), measured)
    report(measured)


@pytest.mark.timing
def test_the_walk_of_the_open_pull_requests_is_measured(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """Second analysis of #4457, point 5: `heads.wanted` walked the whole write graph of every open pull request before
    its limit. Now it walks `heads.PULLS_PER_READ` open pull requests after the cursor, at most `heads.DEPTH` + 1 rows
    of each, before it gathers the bases (`WALKED`: `WALK_PULLS` open pull requests with ways back of `WALK_DEPTH`
    heads each, every head measured against another base, and `heads.ANSWERS_MAX` answers kept). Measured: the walk
    from the start and going round past the last pull request, and the read's `heads.answered` of what that walk found,
    in a transaction that is rolled back. The first figure is reported before anything of the new form is asked, so the
    same test measures e237e300's whole walk."""
    hub, scene_ = checkpoints.outbox.hub, checkpoints.scene
    org, repo, task, now = str(scene_.org), uuid7(), uuid7(), hub.clock()
    # the repository's ID as the text the seed derives its heads from, apart from the ID itself: one parameter of two
    # types is refused by PostgreSQL
    values = {"org": org, "repo": str(repo), "key": str(repo), "task": str(task), "now": now}
    for statement in WALKED.split(";"):
        owner.execute(statement, values)
    quiet(migrated_db, "hub.core_repo", "hub.core_pull", "hub.core_head_write")
    walk = "heads.wanted, 500 open pull requests with ways back of 200 heads"
    with hub.pool.connection() as connection:
        report({f"{walk}, no answer kept": every_call(lambda: heads.wanted(connection, UUID(str(repo))))})
    owner.execute(KEPT, values)
    quiet(migrated_db, "hub.core_default_answer")
    with hub.pool.connection() as connection:
        jit_of(connection, UUID(str(repo)))
        report({walk: every_call(lambda: heads.wanted(connection, UUID(str(repo))))})
        ask = heads.wanted(connection, UUID(str(repo)))
        assert len(ask.found) == heads.PULLS_PER_READ * WALK_DEPTH
        assert len(ask.bases) == heads.BASES_PER_READ
        assert ask.cursor == heads.PULLS_PER_READ
        connection.execute("UPDATE hub.core_repo SET ancestry_cursor = %s WHERE id = %s", (WALK_PULLS - 2, repo))
        round_ = heads.wanted(connection, UUID(str(repo)))
        assert round_.cursor == heads.PULLS_PER_READ - 2, "the walk did not go round past the last pull request"
        measured = {f"{walk}, going round": every_call(lambda: heads.wanted(connection, UUID(str(repo))))}

        def answered() -> None:
            with connection.transaction(force_rollback=True):
                heads.answered(
                    connection,
                    UUID(str(repo)),
                    ask=ask,
                    github_id=990001,
                    branch="develop",
                    tip="c" * 40,
                    answers=dict.fromkeys(ask.asked, True),
                    began=now,
                    now=now,
                )

        measured["heads.answered, the walk's 1,000 bases kept and the answers trimmed, rolled back"] = every_call(
            answered
        )

        def pushed() -> None:
            with connection.transaction(force_rollback=True):
                assert heads.pushed(connection, UUID(str(repo)), base="f" * 40, task=task, now=now)

        measured["heads.pushed, a base named and the answers trimmed, rolled back"] = every_call(pushed)

        def expired() -> None:
            with connection.transaction(force_rollback=True):
                heads.expire(connection, now + timedelta(hours=1))

        measured["heads.expire, every repository of the hub, rolled back"] = every_call(expired)
    report(measured)


def jit_of(connection: psycopg.Connection[Any], repo: UUID) -> None:
    """Follow-up of #4526, point R5: whether PostgreSQL compiles the plan of the walk behind `heads.wanted` (`_WALK`,
    one slice from the start) and what that costs, with JIT on and off, each in a transaction that is rolled back:
    printed, the estimate beside `jit_above_cost`, the run's time and the JIT's own timing (`heads.NO_JIT` keeps it off
    in the reader)."""
    slice_ = {"repo": repo, "after": 0, "until": 2**31 - 1, "n": heads.PULLS_PER_READ}
    pulls = connection.execute(heads._SLICE, slice_).fetchall()
    walk = {"repo": repo, "heads": [str(row[1]) for row in pulls], "numbers": [int(row[0]) for row in pulls]}
    walk |= {"depth": heads.DEPTH + 1, "n": heads.FOUND_MAX}
    settings = connection.execute(
        "SELECT pg_jit_available(), current_setting('jit'), current_setting('jit_above_cost')"
    ).fetchone()
    for jit in ("on", "off"):
        with connection.transaction(force_rollback=True):
            connection.execute("SELECT pg_catalog.set_config('jit', %s, true)", (jit,))
            explained = psycopg.ClientCursor(connection).execute("EXPLAIN (ANALYZE, FORMAT JSON) " + heads._WALK, walk)
            [(plan,)] = explained.fetchall()
        top = plan[0]
        timing = (top.get("JIT") or {}).get("Timing")
        cost, ms = top["Plan"]["Total Cost"], top["Execution Time"]
        print("R5 walk jit", jit, "available/setting/above", settings, "cost", cost, "ms", ms, "JIT", timing)


def scans(plan: dict[str, Any]) -> list[tuple[str, str, int, int]]:
    """Every node of an EXPLAIN ANALYZE plan that reads a table or an index: its kind, its index (or table), the rows
    it gave over all its loops and the rows its filter removed."""
    found: list[tuple[str, str, int, int]] = []
    name = plan.get("Index Name") or plan.get("Relation Name")
    if name is not None:
        loops = int(plan.get("Actual Loops", 1))
        rows, removed = int(plan["Actual Rows"]) * loops, int(plan.get("Rows Removed by Filter", 0)) * loops
        found.append((plan["Node Type"], name, rows, removed))
    for inner in plan.get("Plans", []):
        found += scans(inner)
    return found


@pytest.mark.timing
@pytest.mark.parametrize("number", ["NULL", "g"], ids=["bases of pushes", "bases of open pull requests"])
def test_the_turns_of_a_read_step_over_the_kept_answers(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, number: str
) -> None:
    """Follow-up of #4558, point (a): ADR-695 put the three turns of a read (`heads._OPEN`) at three ranges of at
    most 17 rows; but each range steps over every answer that is valid, by the order of its turn, before it finds
    the due ones, up to every kept answer of the repository. Measured: `heads.wanted` of a repository without open
    pull requests whose `heads.ANSWERS_MAX` answers are all contained but the last 17 of every turn's order
    (`kept`), the answers of pushes alone (the turns `pushed` and `waited` step over them) and of pull requests
    (`waited` and `lowest`); printed per range of `_OPEN`: its index, the rows it gave and the rows its filter
    removed, and the statement's time."""
    hub, scene_ = checkpoints.outbox.hub, checkpoints.scene
    org, repo, task, now = str(scene_.org), uuid7(), uuid7(), hub.clock()
    values = {"org": org, "repo": str(repo), "key": str(repo), "task": str(task), "now": now}
    for statement in (*walked(0, 0).split(";"), kept(number)):
        if statement.strip():
            owner.execute(statement, values)
    quiet(migrated_db, "hub.core_repo", "hub.core_default_answer")
    case = "of pushes" if number == "NULL" else "of open pull requests"
    with hub.pool.connection() as connection:
        # the first call is measured too, before anything else warms the path (follow-up of #4589)
        started = time.perf_counter()
        ask = heads.wanted(connection, UUID(str(repo)), now=now)
        first = time.perf_counter() - started
        assert len(ask.bases) == heads.BASES_PER_READ
        opened = {"repo": UUID(str(repo)), "void": None, "now": now, "n": heads.BASES_PER_READ + 1}
        with connection.transaction(force_rollback=True):
            connection.execute(heads.NO_JIT)
            explain = "EXPLAIN (ANALYZE, FORMAT JSON) " + heads._OPEN
            explained = psycopg.ClientCursor(connection).execute(explain, opened)
            [(plan,)] = explained.fetchall()
        for kind, index, given, removed in scans(plan[0]["Plan"]):
            print("turns", case, kind, index, "rows", given, "removed by filter", removed)
        print("turns", case, "_OPEN ms", plan[0]["Execution Time"])
        report(
            {
                f"heads.wanted, {heads.ANSWERS_MAX} answers {case}, the turns step over all but 17": [
                    first,
                    *every_call(lambda: heads.wanted(connection, UUID(str(repo)), now=now)),
                ]
            }
        )


@pytest.mark.timing
def test_the_walk_of_heads_with_four_boundaries_is_measured(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """Third analysis of #4457, point 7 (MEDIUM): the stated bound of 1,005 probes was wrong where each head names four
    boundaries (up to 3,985). Now each head's way stops after `heads.DEPTH` + 1 probes, a probe that finds no row
    included, so a slice takes at most `heads.FOUND_MAX` probes whatever the boundaries (`WIDE`: three of the four
    without a row, the case that took the most); measured. A way such a slice cuts short proves nothing anyway: a
    boundary without a row stops the proof, and a way whose every boundary has a row takes one probe per row."""
    hub, scene_ = checkpoints.outbox.hub, checkpoints.scene
    org, repo, task, now = str(scene_.org), uuid7(), uuid7(), hub.clock()
    values = {"org": org, "repo": str(repo), "key": str(repo), "task": str(task), "now": now}
    for statement in WIDE.split(";"):
        owner.execute(statement, values)
    quiet(migrated_db, "hub.core_repo", "hub.core_pull", "hub.core_head_write")
    with hub.pool.connection() as connection:
        # the first call is measured too, before anything else warms the path (follow-up of #4731 and #4777)
        started = time.perf_counter()
        ask = heads.wanted(connection, UUID(str(repo)))
        first = time.perf_counter() - started
        assert len(ask.found) <= heads.FOUND_MAX
        walk = "heads.wanted, 5 open pull requests with ways back of 200 heads of four boundaries each"
        report({walk: [first, *every_call(lambda: heads.wanted(connection, UUID(str(repo))))]})
    print("bases the walk of four boundaries named", len(ask.found))


SAME_HEAD = 1000
"""The writes of one head (`ONE_HEAD`, Review 2 of #4457, point 7)."""
ONE_HEAD = f"""{walked(1, 0).replace("'dfxswiss/walked-0'", "'dfxswiss/one-head'")};
INSERT INTO hub.core_head_write (operation_id, org_id, task_id, repo_id, branch, head_sha, before_sha, created,
  boundaries, base_sha, at)
SELECT {V7}, %(org)s, %(task)s, %(repo)s, 'walk-1', md5(%(key)s::text || '-1-1') || repeat('0', 8), NULL, false,
  '{{}}', md5(%(key)s::text || '-again-' || g) || repeat('0', 8), %(now)s - make_interval(secs => {WALK_DEPTH} + g)
FROM generate_series(1, {SAME_HEAD}) g;
UPDATE hub.core_repo SET ancestry_read_at = %(now)s, ancestry_github_id = github_id, ancestry_branch = default_branch
WHERE id = %(repo)s
"""
"""`walked` with one open pull request, whose present head has `SAME_HEAD` more writes of the owner's task, each
measured against another base, none of them answered, and a kept read, so `hub.core_head_chain` asks every row."""
SHARED = f"""{walked(heads.PULLS_PER_READ, 0).replace("'dfxswiss/walked-0'", "'dfxswiss/shared'")};
UPDATE hub.core_head_write SET boundaries = boundaries || ARRAY(SELECT md5(%(key)s::text || '-' || split_part(branch,
  '-', 2) || '-shared-' || k) || repeat('0', 8) FROM generate_series(1, 3) k) WHERE repo_id = %(repo)s;
INSERT INTO hub.core_head_write (operation_id, org_id, task_id, repo_id, branch, head_sha, before_sha, created,
  boundaries, base_sha, at)
SELECT {V7}, %(org)s, %(task)s, %(repo)s, 'walk-' || n, md5(%(key)s::text || '-' || n || '-shared-' || k)
  || repeat('0', 8), NULL, false, '{{}}', md5(%(key)s::text || '-' || n || '-shared-base-' || k) || repeat('0', 8),
  %(now)s - make_interval(secs => {WALK_DEPTH} + k)
FROM generate_series(1, {heads.PULLS_PER_READ}) n CROSS JOIN generate_series(1, 3) k;
INSERT INTO hub.core_default_answer (org_id, repo_id, base, wanted_at, asked_at, contained_at)
SELECT DISTINCT %(org)s::uuid, %(repo)s::uuid, base_sha, %(now)s::timestamptz, %(now)s - interval '1 minute',
  %(now)s - interval '1 minute' FROM hub.core_head_write WHERE repo_id = %(repo)s;
UPDATE hub.core_repo SET ancestry_read_at = %(now)s, ancestry_github_id = github_id, ancestry_branch = default_branch
WHERE id = %(repo)s
"""
"""`walked` with one slice of open pull requests whose every head names, besides the next one, the same three boundaries
of its pull request, each with a row of its own, and every base answered contained: every row probes them again
(`UNION` drops what it found before, the probe is made all the same), the most probes the walk takes where boundaries
are shared; the proof reaches them on every way and ends at its bound (`owners.CHAIN_MAX`)."""


@pytest.mark.timing
@pytest.mark.parametrize("seed", ["one head written 1,000 times", "three boundaries shared by every head"])
def test_many_writes_of_one_head_and_shared_boundaries_are_measured(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, seed: str
) -> None:
    """Review 2 of #4457, point 7 (MEDIUM): no bound holds the rows of one head, which `hub.core_head_chain` and the
    walk of `heads.wanted` read in full for every head they probe (the newest by `at`, and `core_head_write_head` has no
    `at`), nor the probes of boundaries that several rows share. The true cost is stated where the statements are
    (`heads._WALK`, ADR-695 addendum of 2026-12-30, "Cost"); measured here: the proof and the walk of a head written
    `SAME_HEAD` times (`ONE_HEAD`), and of one slice whose heads share three boundaries (`SHARED`)."""
    hub, scene_ = checkpoints.outbox.hub, checkpoints.scene
    org, repo, task, now = str(scene_.org), uuid7(), uuid7(), hub.clock()
    values = {"org": org, "repo": str(repo), "key": str(repo), "task": str(task), "now": now}
    for statement in (ONE_HEAD if seed.startswith("one head") else SHARED).split(";"):
        owner.execute(statement, values)
    quiet(migrated_db, "hub.core_repo", "hub.core_pull", "hub.core_head_write")
    chain = "SELECT hub.core_head_chain(%s, 'walk-1', md5(%s::text || '-1-1') || repeat('0', 8))"
    with hub.pool.connection() as connection:
        [(rows,)] = connection.execute(
            "SELECT count(*) FROM hub.core_head_write WHERE repo_id = %s AND head_sha = md5(%s::text || '-1-1')"
            " || repeat('0', 8)",
            (repo, str(repo)),
        ).fetchall()
        assert connection.execute(chain, (repo, str(repo))).fetchone() == (None,)
        ask = heads.wanted(connection, UUID(str(repo)))
        assert len(ask.found) <= heads.FOUND_MAX
        print("rows of the present head", rows, "bases the walk named", len(ask.found))
        report(
            {
                f"hub.core_head_chain, {seed}": every_call(lambda: connection.execute(chain, (repo, str(repo)))),
                f"heads.wanted, {seed}": every_call(lambda: heads.wanted(connection, UUID(str(repo)))),
            }
        )


def report(measured: dict[str, list[float]]) -> None:
    """The figures of each statement, and its slowest call as its piece of work (`WORKS`)."""
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
        work = next(work for start, work in WORKS if name.startswith(start))
        measured_work(work, max(durations), name)  # its row `WORK <work>` takes the slowest figure, judged there alone
