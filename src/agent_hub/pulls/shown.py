"""What the page "Pull Requests" shows of the open pull requests, worked out outside the request and stored (ADR-1516
section 13, KONZEPT E-101): the facts of each row, the state of the overview setting and every figure.

The job `coordinator.next_steps` (`agent_hub.coordinator.nextstore`) writes all of it. Per page of pull requests it
reads their facts (`facts`), works out the next step (`agent_hub.coordinator.nextstep`) and stores both (`store`) in one
transaction of `REPEATABLE READ` that begins once the lock of their organizations is held (`held`). So `state`,
`blockers`, `next`, the age class and the field `work` come from one snapshot of the database, that snapshot holds all
another hub stored of the organization, and facts older than the stored ones never replace them. At the end of its pass
it settles each organization (`settle`) under the same lock. The reads of `agent_hub.pulls.overview`,
`agent_hub.pulls.every` and `agent_hub.pulls.history` select, sort and answer these rows and work out nothing.

- `hub.core_pull_shown`, one row per open pull request: `state`, the first of `STATES` that holds; `blockers`, every
  fact of `BLOCKERS` that keeps it from its merge; `merge_hold`, the condition of the hub's merge that holds a `waiting`
  one whose reviews, checks and merge state are clean (`agent_hub.evaluation.hold`); `next`, who acts next (`NEXT`,
  `agent_hub.coordinator.nextstep.actor`), beside the full field `work`, the one for a caller who does not read each of
  the workgroups it names (`outside`) and these workgroups (`wgs`; `Step`); the age class
  (`agent_hub.pulls.age.bound`); its responsible task (`hub.core_pull.responsible_task`, ADR-1137 section 6) with the
  workgroup and the responsible person (`PERSON`).
  `counted` says that it is open and of a repository of the setting with a current count.
- `hub.core_pull_counted`, one row per organization with a setting: its repositories in order, each with whether it has
  a current count (`current`), how many they are (`size`), how many of them have none (`uncounted`), and whether the
  hub counts at least one, so that its totals are known (`known`). A count is current while the read of the repository
  is (`SETTING`) and a pass worked out every open pull request of it: a repository gets its count only in a pass that
  did, and `worked_at` of its entry is the time of the last such pass, null before the first one. One that has a current
  count keeps it while later passes cannot, for `STALE_SECONDS` after `worked_at`. So a first fill that failed is never
  shown as a count of the rest, and a row the hub cannot work out again is kept, with its last facts, only that long:
  then its repository is one of `uncounted` until a pass works out all of it. Meanwhile a new pull request without its
  first row, or a reopened one not worked out since, is in no list and in no figure. `counted_at` is when a pass last
  worked out every open pull request of the repositories with a current read and checked the figures against the rows;
  `settled_at` of each entry is when a pass last checked the figures, also while a repository is behind (`SETTLED`).
  The first save of a setting writes the row (`first`), so a request never works one out.
- `hub.core_pull_figure`: how many counted rows a scope, an age and a kind hold, in all and per state, next actor,
  repository and without a responsible task (`figures`). The figures of an organization are written in the transaction
  that writes its rows, one such transaction at a time (`held`), so a list and its total are the same fact in every
  state of the database. A figure without a row is 0. The state `REVIEW` of a client from before the split of
  `REVIEWS` has its own figure. The same transaction writes `hub.core_pull_person_figure`, the figures per responsible
  person over every workgroup a reader reads (`agent_hub.pulls.persons`).

A repository becomes counted, or is no longer, in one step for all of its rows (`settle`), so no reader meets a sum of
some of them.

The repositories (`setting`) are those of the overview setting in its order, then every core repository it does not
name, then every other repository of a GitHub owner with an active webhook into the hub (`agent_hub.pulls.covered`),
each of these two kinds once it is reconciled and while the hub can read it. The others are in no figure and are said
beside them (`outside`): `unreadable` the ones the hub cannot read, `pending` the covered ones it has not read
completely yet. The pull
requests of the last ones lie in tables of their own (`COVERED` beside `CORE`), because no rule of a core repository
holds for them: their rows are `hub.covered_pull_shown`, their next step is `not_core` or why GitHub did not answer
for one (`agent_hub.coordinator.nextstore`), and everything above holds for both. There is one state of the
repositories and one set of figures, so a total is the number of the rows of both tables. A repository counts once:
one that becomes a core repository leaves the covered ones, and its old rows count no longer.

A pull request the platform created counts by itself, whatever the hub can read of its repository (ADR-4675,
`agent_hub.pulls.covered.created`). So `core_pull_counted` names each repository with an open one: a repository without
an owner webhook (`only_created`) counts those alone and always has a count, and in any other one without a current
count they count while the rest does not. That a repository is there for them alone makes no total incomplete.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import chain
from typing import Any, LiteralString, NamedTuple
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.automerge import mergerules, selfmerge
from agent_hub.db import advisory
from agent_hub.pulls import age, derive, review_source

Connection = psycopg.Connection[Any]


@dataclass(frozen=True)
class Source:
    """The two tables of one kind of repositories: the pull requests as the hub read them, and what the page shows."""

    pull: LiteralString
    shown: LiteralString


CORE = Source("hub.core_pull", "hub.core_pull_shown")
COVERED = Source("hub.covered_pull", "hub.covered_pull_shown")
CREATED = Source("(SELECT * FROM hub.covered_pull WHERE platform)", "hub.covered_pull_shown")
"""`COVERED` without the pull requests the platform did not create, for a read of `pull` alone (ADR-4675)."""
SOURCES = (CORE, COVERED)
"""The core repositories, and the other ones of the owners with a webhook (module docstring)."""

STATES = ("draft", "conflict", "red", "review_defects", "review_missing", "waiting", "ready")
"""The states of a row, in their order of precedence, which is also the order of `sort=state`: GitHub's draft, GitHub's
merge state `conflict`, the CI of the head failed, Review 1 or Review 2 found defects at the head, none did and one is
that is due (`_review`) is missing there, both hold and something else is awaited (the checks, GitHub's merge state, the
end of a superseded one, or a condition of the hub's merge, `Facts.hold`), and the `merge_ready` of one that is not
superseded, as `review_source.SHOWN` answers it. No author is waived Review 2: where a rule lets it follow the merge, it
is due after that (ADR-1153)."""
READY = "ready"
REVIEW = "review"
REVIEWS = ("review_defects", "review_missing")
"""The state `REVIEW` of the clients from before #4386 is any of `REVIEWS`; as a filter it stays (`every.FORM`)."""
BLOCKERS = (
    "draft",
    "conflict",
    "merge_state",
    "checks_red",
    "checks_running",
    "checks_none",
    "review1_missing",
    "review1_defects",
    "review2_missing",
    "review2_defects",
    "superseded",
    "release",
)
"""What keeps a pull request from its merge, from its stored facts: a draft, a conflict, a merge state GitHub has not
computed for the current head and base (`merge_state`), the CI of the head (failed, still running, or no check at all),
Review 1 and Review 2 (due and missing on the head, or with defects; `_review`), the label or title "superseded", and a
release pull request, which the hub never merges by itself. A `ready` one has none but `release`. What the hub's merge
decision holds is no word of this list, it is named with its own condition (`Facts.hold`)."""
NEXT = ("session", "person", "author", "merge", "ci", "hub", "release")
"""Who acts next (`agent_hub.coordinator.nextstep.actor`)."""
ALL = "all"
KINDS = ("feature", "release")
AGES = (ALL, *age.AGES)
OPEN, STATE, ACTOR, REPO, NO_TASK = "open", "state", "next", "repo", "no_task"
WRITE = 1000
"""The figures of one statement of `refigure`, and the rows of one of `settle`."""

_SHOWN = review_source.SHOWN
PERSON: LiteralString = (
    "coalesce((SELECT g.user_id FROM hub.agent g WHERE g.id = coalesce(tt.assignee_id, tt.owner_id)),"
    " coalesce(tt.assignee_id, tt.owner_id))"
)
"""The responsible person of the task `tt`: `agent_hub.tasks.people.PERSON_SQL` over `tt` (a test keeps both equal)."""
FACTS: LiteralString = (
    "SELECT p.id, p.org_id, p.repo_id, p.number, p.created_at, coalesce(p.changed_at, p.read_at), p.release, tt.id,"
    " tt.wg_id, "
    + PERSON
    + ", jsonb_build_object('draft', p.draft, 'mergeable', p.mergeable, 'mergeable_current', p.mergeable_current,"
    " 'ci', p.ci, 'release', p.release, 'base', p.base, 'title', p.title, 'labels', p.labels, 'merge_ready', "
    + _SHOWN["merge_ready"]
    + ", 'merge_hold', "
    + _SHOWN["merge_hold"]
    + ", 'review1_result', "
    + _SHOWN["review1_result"]
    + ", 'review1_on_head', "
    + _SHOWN["review1_on_head"]
    + ", 'review2_result', "
    + _SHOWN["review2_result"]
    + ", 'review2_on_head', "
    + _SHOWN["review2_on_head"]
    + ", '"
    + mergerules.KEY
    + "', CASE WHEN p.release OR ("
    + _SHOWN["review2_on_head"]
    + " AND "
    + _SHOWN["review2_result"]
    + " IS NOT NULL) THEN NULL ELSE "
    + mergerules.FACT
    + " END) FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    + review_source.join()
    + " LEFT JOIN hub.task tt ON tt.id = p.responsible_task WHERE p.id = ANY(%(ids)s) AND p.state = 'open'"
)
"""The open ones among the pull requests with what the central synchronizer stored of them (ADR-1137), a review as the
pages show it (`review_source.SHOWN`), whether Review 2 follows the merge (`mergerules.FACT`), and their responsible
task. The merge rule is read only where it decides something (`_due`): not for a release and not for a head that has a
Review 2, so a pass every few seconds looks it up only for the pull requests that lack one."""


def _due(item: Mapping[str, Any], run: int) -> bool:
    """Whether the merge of the pull request waits for Review `run`: for none of a release, whose changes were reviewed
    before (`reviews` is `none` for its bases in the approval policy), and not for Review 2 where it follows the merge:
    the organization's rule says so and the hub merges by itself, as the merge itself decides it
    (`selfmerge.review2_after`). The facts of a repository that is no core one name no base, since it has no such
    rule."""
    if item["release"]:
        return False
    return run == 1 or "base" not in item or not selfmerge.review2_after(item, item["base"])


def _review(item: Mapping[str, Any], run: int) -> str | None:
    """`missing` or `defects` of Review `run` on the head, None when it holds or is missing but not due (`_due`). A
    review that found defects counts, also one nobody asked for."""
    result = item[f"review{run}_result"]
    if not item[f"review{run}_on_head"] or result is None:
        return "missing" if _due(item, run) else None
    return None if result == "no_defect" else "defects"


def _superseded(item: Mapping[str, Any]) -> bool:
    """Its title or a label says so (`derive.superseded`), of a release pull request as well: the stored class of one is
    `release`, whatever its title."""
    return derive.superseded(item["title"], item["labels"])


def state_of(item: Mapping[str, Any]) -> str:
    """The first of `STATES` that holds for the facts `item` of `FACTS`."""
    reviews = {_review(item, 1), _review(item, 2)}
    if item["draft"]:
        return "draft"
    if item["mergeable"] == "conflict":
        return "conflict"
    if item["ci"] == "failure":
        return "red"
    if "defects" in reviews:
        return "review_defects"
    if "missing" in reviews:  # before `ready`: a `merge_ready` stored under an older rule waives no review (ADR-1153)
        return "review_missing"
    return READY if item["merge_ready"] and not _superseded(item) else "waiting"


def blockers_of(item: Mapping[str, Any]) -> list[str]:
    """Every fact of `BLOCKERS` that keeps the pull request `item` of `FACTS` from its merge."""
    found: list[str] = []
    if item["draft"]:
        found.append("draft")
    if item["mergeable"] == "conflict":
        found.append("conflict")
    elif item["mergeable"] is None or not item["mergeable_current"]:
        found.append("merge_state")
    found += {"failure": ["checks_red"], "pending": ["checks_running"], "none": ["checks_none"]}.get(item["ci"], [])
    for run in (1, 2):
        review = _review(item, run)
        if review is not None:
            found.append(f"review{run}_{review}")
    if _superseded(item):
        found.append("superseded")
    if item["release"]:
        found.append("release")
    return found


@dataclass(frozen=True)
class Facts:
    """One open pull request as `FACTS` reads it, with what follows from it alone."""

    id: UUID
    org: UUID
    repo: UUID
    number: int
    created_at: datetime
    changed_at: datetime
    release: bool
    task: UUID | None
    wg: UUID | None
    person: UUID | None
    state: str
    blockers: tuple[str, ...]
    broken: bool
    """Work on the head is missing: a conflict, a red check, or a review that is due and missing or found defects."""
    awaits: str | None
    """Nothing of the work is missing and only a result is: `CHECKS` while the checks of the head run, `GITHUB` when
    they passed and GitHub has not computed the merge state for the current head and base yet. None otherwise."""
    finished: bool
    """Nothing of the work is missing and the CI of the head passed. It may still be a draft. Only such a head can wait
    for a person (ADR-3398)."""
    hold: Mapping[str, Any] | None = None
    """The condition of the hub's merge that holds a `waiting` one whose own row is `merge_ready`
    (`agent_hub.evaluation.hold`), None for every other."""

    @property
    def ready(self) -> bool:
        return self.state == READY


CHECKS, GITHUB = "checks", "github"
"""What a head can still wait for once nothing of the work is missing (`Facts.awaits`)."""


def facts_of(row: Sequence[Any]) -> Facts:
    """The facts of a row of `FACTS`."""
    ident, org, repo, number, created, changed, release, task, wg, person, item = row
    unknown = item["mergeable"] is None or not item["mergeable_current"]
    held = _review(item, 1) is None and _review(item, 2) is None
    broken = item["mergeable"] == "conflict" or item["ci"] == "failure" or not held
    awaits = {"pending": CHECKS, "success": GITHUB if unknown else None}.get(item["ci"])
    state = state_of(item)
    return Facts(
        id=ident,
        org=org,
        repo=repo,
        number=number,
        created_at=created,
        changed_at=changed,
        release=release,
        task=task,
        wg=wg,
        person=person,
        state=state,
        blockers=tuple(blockers_of(item)),
        broken=broken,
        awaits=None if broken else awaits,
        finished=not broken and item["ci"] == "success",
        hold=item["merge_hold"] if state == "waiting" else None,
    )


def facts(connection: Connection, pulls: Sequence[UUID], *, records: bool) -> dict[UUID, Facts]:
    """The open ones among `pulls` by their ID. `records` is the switch `records_decide` (`review_source.params`)."""
    rows = connection.execute(FACTS, {"ids": list(pulls), **review_source.params(records)}).fetchall()
    return {row[0]: facts_of(row) for row in rows}


LOCK: LiteralString = (
    "SELECT pg_catalog.pg_try_advisory_lock(pg_catalog.hashtextextended('core_pull_figure:' || %s::uuid, 0))"
)
UNLOCK: LiteralString = (
    "SELECT pg_catalog.pg_advisory_unlock(pg_catalog.hashtextextended('core_pull_figure:' || %s::uuid, 0))"
)
WAIT_LOCK: LiteralString = (
    "SELECT pg_catalog.pg_advisory_lock(pg_catalog.hashtextextended('core_pull_figure:' || %s::uuid, 0))"
)
"""`LOCK` as a wait in the queue of the lock, bounded by the `lock_timeout` of `_BOUND_WAIT` (`held` with `wait_ms`)."""
_BOUND_WAIT: LiteralString = "SELECT pg_catalog.set_config('lock_timeout', %s, true)"
WAIT_MS = 400
"""The longest wait of `held` with `wait_ms` for a writer that holds an organization: longer than one page of a pass
holds it (at 45,000 open pull requests the row `WORK coordinator.next_steps_page` of the response times, which measures
the pages of the pass alone since Review 2 of #5163 and each whole since Review 2 of #5337, from the lock asked for to
its release, and its test holds each below this wait; the 185 to 262 ms of #5163 counted settlements after saves as
pages too), and below the maximum of a statement
(`agent_hub.http.maximum`, 500 ms, ADR-1191), which the waiting statement keeps."""


class Contended(Exception):
    """Another hub writes the rows and figures of the organization."""


@contextmanager
def held(connection: Connection, orgs: Iterable[UUID], *, wait_ms: int = 0) -> Iterator[None]:
    """Hold the rows and figures of the organizations for the block, whose transaction the caller opens in it on this
    `connection`, idle until then. The one serialization point of every writer of this module: two hubs of a deployment
    write the rows, the figures and the setting's state of an organization one after the other.

    The lock is one of the session, taken in a transaction that ended before the caller's begins, and given back after
    that one was committed or rolled back. So the snapshot of a writer is always younger than the commit of the one
    before it; under a lock taken within the transaction of `REPEATABLE READ` it can be older, since the statement that
    asks for the lock already sets it, and PostgreSQL refuses only a write to the same row (Review 2 of #4386). An
    unlock that fails closes the connection, and the lock ends with it (`agent_hub.db.advisory`).

    No request waits for it, as only the jobs take it, and no writer waits without a bound (ADR-1191: a statement that
    waits for another transaction has no bound): where another writer holds one of them, `Contended`, and the caller
    comes again. With `wait_ms` the lock is asked for in its queue (`WAIT_LOCK`) and waited for at most that long
    (`lock_timeout`, set for the lock's own transaction alone): a writer that gives it back between two of its
    transactions, as a pass of `coordinator.next_steps` does between its pages, hands it to the one that waits before it
    can take it again, since PostgreSQL grants a freed lock to the queue first. The settlement after a save waits so
    (`agent_hub.coordinator.nextstore.settle_saved`); every other writer only tries. The order of the organizations is
    the same everywhere."""
    taken: list[UUID] = []
    try:
        with connection.transaction():
            if wait_ms:
                connection.execute(_BOUND_WAIT, (f"{wait_ms}ms",))
            for org in sorted(set(orgs)):
                if wait_ms:
                    try:
                        with connection.transaction():  # a savepoint: the refused wait leaves the block usable
                            connection.execute(WAIT_LOCK, (org,))
                    except psycopg.errors.LockNotAvailable:
                        raise Contended(str(org)) from None
                else:
                    row = connection.execute(LOCK, (org,)).fetchone()
                    if row is None or not row[0]:
                        raise Contended(str(org))
                taken.append(org)
        yield
    finally:
        for org in reversed(taken):
            if not advisory.unlock(connection, UNLOCK, (org,), key=org, owner="pulls.shown"):
                break  # the connection is closed, and every lock of it ended


@dataclass(frozen=True)
class Step:
    """What happens next on a pull request, as `agent_hub.coordinator.nextstep` answers it. It is stored with the facts
    of the same snapshot in one row: a hub of the release before writes `hub.core_pull_next` during a deployment, and
    never this row, so its step can stand beside no facts of this one."""

    actor: str
    """One of `NEXT`, read off `work`."""
    work: Mapping[str, Any]
    outside: Mapping[str, Any]
    wgs: tuple[UUID, ...]
    """The workgroups a caller must read to see `work`; every other one sees `outside`."""


_COLUMNS: LiteralString = (
    "repo_id, number, counted, state, rank, blockers, next, age_hours, release, task_id, wg_id, person_id, created_at,"
    " changed_at, wgs, work, outside, merge_hold"
)
_EXCLUDED: LiteralString = (
    "EXCLUDED.repo_id, EXCLUDED.number, EXCLUDED.counted, EXCLUDED.state, EXCLUDED.rank, EXCLUDED.blockers,"
    " EXCLUDED.next, EXCLUDED.age_hours, EXCLUDED.release, EXCLUDED.task_id, EXCLUDED.wg_id, EXCLUDED.person_id,"
    " EXCLUDED.created_at, EXCLUDED.changed_at, EXCLUDED.wgs, EXCLUDED.work, EXCLUDED.outside,"
    " EXCLUDED.merge_hold"
)
_OURS: LiteralString = (
    "s.repo_id, s.number, s.counted, s.state, s.rank, s.blockers, s.next, s.age_hours, s.release, s.task_id, s.wg_id,"
    " s.person_id, s.created_at, s.changed_at, s.wgs, s.work, s.outside, s.merge_hold"
)


def _keep(source: Source) -> LiteralString:
    """The facts and steps of a page, each row written only when it changed."""
    return (
        "INSERT INTO "
        + source.shown
        + " AS s (pull_id, org_id, "
        + _COLUMNS
        + ", stored_at) SELECT v.pull_id, v.org_id, v.repo_id, v.number, v.counted, v.state, v.rank, v.blockers,"
        " v.next, v.age_hours, v.release, v.task_id, v.wg_id, v.person_id, v.created_at, v.changed_at, v.wgs, v.work,"
        " v.outside, v.merge_hold, %(now)s"
        " FROM jsonb_to_recordset(%(rows)s) AS v(pull_id uuid, org_id uuid, repo_id uuid, number integer,"
        " counted boolean, state text, rank smallint, blockers text[], next text, age_hours smallint, release boolean,"
        " task_id uuid, wg_id uuid, person_id uuid, created_at timestamptz, changed_at timestamptz, wgs uuid[],"
        " work jsonb, outside jsonb, merge_hold jsonb) ORDER BY v.pull_id"
        " ON CONFLICT (pull_id) DO UPDATE SET (" + _COLUMNS + ", stored_at) = (" + _EXCLUDED + ", EXCLUDED.stored_at)"
        " WHERE (" + _OURS + ") IS DISTINCT FROM (" + _EXCLUDED + ") RETURNING s.pull_id, s.org_id"
    )


CHECKED: LiteralString = (
    "UPDATE hub.covered_pull_shown SET stored_at = %(now)s WHERE pull_id = ANY(%(ids)s) AND stored_at < %(now)s"
)
"""The covered rows of a page a pass worked out without a change: `stored_at` of a covered row is when it was last
worked out, since a pass takes only those that are due (`DUE`)."""
CURRENT_REPOS: LiteralString = (
    "SELECT c.org_id, (e.value ->> 'id')::uuid, (e.value ->> 'current')::boolean AND NOT"
    " coalesce((e.value ->> 'only_created')::boolean, false) FROM hub.core_pull_counted c CROSS JOIN LATERAL"
    " jsonb_array_elements(c.repos) AS e(value) WHERE c.org_id = ANY(%s) AND e.value ->> 'id' IS NOT NULL"
)
"""The repositories of the organizations, each with whether every open pull request of it counts."""
KNOWN: LiteralString = "SELECT org_id FROM hub.core_pull_counted WHERE org_id = ANY(%s) AND known"
"""The organizations with a known count (`settle`), whose rows count by their stored row (`CURRENT_REPOS`)."""


def _text(value: UUID | None) -> str | None:
    return None if value is None else str(value)


def _likely(connection: Connection, orgs: Sequence[UUID], now: datetime) -> set[tuple[UUID, UUID]]:
    """The repositories of `LIKELY` of the organizations, each with its organization."""
    found = connection.execute(LIKELY, {"orgs": list(orgs), "now": now, "stale": STALE_SECONDS}).fetchall()
    return {(org, repo) for org, repo in found}


def store(
    connection: Connection,
    found: Mapping[UUID, Facts],
    steps: Mapping[UUID, Step],
    now: datetime,
    source: Source = CORE,
) -> dict[UUID, UUID]:
    """Store the facts of a page of `source` with what happens next on each (`steps`), and the figures of each
    organization of which a row changed; the caller holds `held`. The organization of each changed pull request, by its
    ID.

    A core row of an organization without a known count (`KNOWN`: no row of its figures, the one of its first save,
    `first`, or one that counts nothing) counts when its repository is one of `LIKELY`, a covered one does not: so the
    page writes the flag with the row as the first save will want it, and no sweep after the pages, and no settlement
    after that save, writes every row again (Review 2 of #5545 at 4bb34f7). No settlement takes such a flag of a core
    row back while nothing counts (`settle`), and the passes' steps keep it by the same rule (`precount`), so no two
    writers turn it by turns. The first save corrects it where the passes' note proves less (`PROVEN`)."""
    from agent_hub.pulls.covered import created  # noqa: PLC0415 - its store imports this module

    orgs = sorted({item.org for item in found.values()})
    whole = {(org, repo): every for org, repo, every in connection.execute(CURRENT_REPOS, (orgs,)).fetchall()}
    paged = {row[0] for row in connection.execute(KNOWN, (orgs,)).fetchall()}
    unknown = sorted(set(orgs) - paged)
    likely = _likely(connection, unknown, now) if source is CORE and unknown else set()
    own = created.among(connection, list(found)) if source is COVERED else set()
    rows = [
        {
            "pull_id": str(ident),
            "org_id": str(item.org),
            "repo_id": str(item.repo),
            "number": item.number,
            "counted": (item.org, item.repo) in likely
            if item.org not in paged
            else whole.get((item.org, item.repo), False) or (ident in own and (item.org, item.repo) in whole),
            "state": item.state,
            "rank": STATES.index(item.state) + 1,
            "blockers": list(item.blockers),
            "next": steps[ident].actor,
            "age_hours": age.bound(item.created_at, now),
            "release": item.release,
            "task_id": _text(item.task),
            "wg_id": _text(item.wg),
            "person_id": _text(item.person),
            "created_at": item.created_at.isoformat(),
            "changed_at": item.changed_at.isoformat(),
            "wgs": [str(wg) for wg in steps[ident].wgs],
            "work": steps[ident].work,
            "outside": steps[ident].outside,
            "merge_hold": item.hold,
        }
        for ident, item in found.items()
    ]
    changed: dict[UUID, UUID] = dict(connection.execute(_keep(source), {"rows": Jsonb(rows), "now": now}).fetchall())
    if source is COVERED:
        connection.execute(CHECKED, {"ids": list(found), "now": now})
    for org in sorted(set(changed.values())):
        refigure(connection, org, now)
    return changed


# -------------------------------------------------------------------------------------------------------- the figures

Key = tuple[UUID | None, UUID | None, str, str, str, str]
"""A figure: its workgroup, its person, its age, its kind, its name and its key."""


def _cells(source: Source) -> LiteralString:
    """The counted rows of an organization, grouped by everything a figure asks for."""
    return (
        "SELECT s.wg_id, s.person_id, s.age_hours, s.release, s.state, s.next, s.repo_id, s.task_id IS NULL, count(*)"
        " FROM " + source.shown + " s WHERE s.org_id = %s AND s.counted GROUP BY 1, 2, 3, 4, 5, 6, 7, 8"
    )


STORED: LiteralString = (
    "SELECT f.wg_id, f.person_id, f.age, f.kind, f.name, f.key, f.value FROM hub.core_pull_figure f"
    " WHERE f.org_id = %s AND f.value > 0"
)
FIGURES: LiteralString = (
    "INSERT INTO hub.core_pull_figure AS f (org_id, wg_id, person_id, age, kind, name, key, value, stored_at)"
    " SELECT %(org)s, v.wg_id, v.person_id, v.age, v.kind, v.name, v.key, v.value, %(now)s"
    " FROM jsonb_to_recordset(%(rows)s) AS v(wg_id uuid, person_id uuid, age text, kind text, name text, key text,"
    " value integer) ON CONFLICT ON CONSTRAINT core_pull_figure_once"
    " DO UPDATE SET value = EXCLUDED.value, stored_at = EXCLUDED.stored_at"
)


def places(row: Sequence[Any]) -> tuple[list[str], tuple[str, str], list[tuple[str, str]]]:
    """The ages, the kinds and the figures (name and key) a row of `_cells` counts in, from its columns after the person
    and before the count: every age it is older than, all and its own kind."""
    hours, release, state, actor, repo, no_task = row
    ages = [ALL, *(choice for choice, least in age.AGES.items() if hours >= least)]
    names = [(OPEN, ""), (STATE, state), (ACTOR, actor), (REPO, str(repo)), *([(NO_TASK, "")] if no_task else [])]
    names += [(STATE, REVIEW)] if state in REVIEWS else []
    return ages, (ALL, KINDS[release]), names


def figures(cells: Iterable[Sequence[Any]]) -> Counter[Key]:
    """Every figure over the rows of `_cells`: each counts in the whole setting, in the workgroup of its responsible
    task and for that task's person in it, there in all of its `places`."""
    found: Counter[Key] = Counter()
    for wg, person, *rest, count in cells:
        scopes = [(None, None)] if wg is None else [(None, None), (wg, None), (wg, person)]
        ages, kinds, names = places(rest)
        for scope in scopes:
            for older in ages:
                for kind in kinds:
                    for name, key in names:
                        found[(*scope, older, kind, name, key)] += count
    return found


def _all_cells(connection: Connection, org_id: UUID) -> list[Sequence[Any]]:
    """The rows of `_cells` of both tables."""
    return list(chain.from_iterable(connection.execute(_cells(one), (org_id,)).fetchall() for one in SOURCES))


def refigure_persons(connection: Connection, org_id: UUID, now: datetime) -> int:
    """`refigure` for the figures per person over several workgroups alone, after a change of who reads which of them
    (`agent_hub.coordinator.readers`): no other figure depends on that. The caller holds `held`."""
    from agent_hub.pulls import persons  # noqa: PLC0415 - it reads the words and the places of this module

    return persons.keep(connection, org_id, _all_cells(connection, org_id), now)


def refigure(connection: Connection, org_id: UUID, now: datetime) -> int:
    """Count the rows of the organization in both tables again and write each figure that changed, those per person over
    several workgroups included (`agent_hub.pulls.persons`); how many did. The caller holds `held`."""
    from agent_hub.pulls import persons  # noqa: PLC0415 - it reads the words and the places of this module

    cells = _all_cells(connection, org_id)
    wanted = figures(cells)
    kept: dict[Key, int] = {tuple(row[:6]): row[6] for row in connection.execute(STORED, (org_id,)).fetchall()}
    changed = [key for key in {**wanted, **kept} if wanted[key] != kept.get(key, 0)]
    for start in range(0, len(changed), WRITE):
        rows = [
            {
                "wg_id": _text(wg),
                "person_id": _text(person),
                "age": older,
                "kind": kind,
                "name": name,
                "key": key,
                "value": wanted[(wg, person, older, kind, name, key)],
            }
            for wg, person, older, kind, name, key in changed[start : start + WRITE]
        ]
        connection.execute(FIGURES, {"org": org_id, "rows": Jsonb(rows), "now": now})
    whole = (None, ALL, ALL, OPEN, "")  # the total of a workgroup: which ones had a counted pull request before
    before = [key[0] for key in kept if key[0] is not None and key[1:] == whole]
    return len(changed) + persons.keep(connection, org_id, cells, now, before)


# -------------------------------------------------------------------------------------------------------- the setting

STALE_SECONDS = 600
"""A read older than this is no current count: twice the reconciliation interval while the bucket runs low (300 s,
ADR-1137 section 3), so a reader that reads keeps every count, and one that stopped shows a dash within ten minutes. The
same holds for rows the hub no longer works out (`settle`)."""
_CURRENT: LiteralString = (
    "r.id IS NOT NULL AND r.read_at IS NOT NULL AND r.read_error IS NULL AND r.read_failure IS NULL"
    " AND r.reconciled_at IS NOT NULL AND r.read_at >= %(now)s - make_interval(secs => %(stale)s)"
)
"""Whether the read of a core repository `r` is current: read without an error or a failure, its first reconciliation
completed (ADR-1490), and not older than `STALE_SECONDS`."""
SETTING: LiteralString = (
    "SELECT s.name, r.id, "
    + _CURRENT
    + " FROM hub.core_pull_overview o CROSS JOIN LATERAL unnest(o.repos) WITH ORDINALITY AS s(name, position)"
    " LEFT JOIN hub.core_repo r ON r.org_id = o.org_id AND r.unlisted_at IS NULL AND r.full_name = lower(s.name)"
    " WHERE o.org_id = %(org)s ORDER BY s.position"
)
"""The repositories of the setting with their listed row and whether its read is current."""
OTHERS: LiteralString = (
    "SELECT r.full_name, r.id, "
    + _CURRENT
    + " FROM hub.core_repo r WHERE r.org_id = %(org)s AND r.unlisted_at IS NULL AND r.coordinated"
    " AND r.full_name IS NOT NULL AND r.read_error IS NULL AND r.reconciled_at IS NOT NULL ORDER BY r.full_name"
)
"""The core repositories that count without the setting naming them: reconciled once, and not refused by GitHub
(`REFUSED`). One without a name yet (an alias nobody mapped) can be named by nobody."""
LIKELY: LiteralString = (
    "SELECT r.org_id, r.id FROM hub.core_repo r WHERE r.org_id = ANY(%(orgs)s) AND r.unlisted_at IS NULL"
    " AND r.coordinated AND r.full_name IS NOT NULL AND r.read_error IS NULL AND r.reconciled_at IS NOT NULL AND "
    + _CURRENT
    + " ORDER BY r.id"
)
"""The repositories of `OTHERS` of the organizations with a current read: of an organization without a known count,
the rows of these count (`store`, `precounting`), so the pages of a pass write the flag with the row and a first save
finds it set (Review 2 of #5545 at 4bb34f7)."""
REFUSED: LiteralString = (
    "SELECT r.full_name, r.read_error FROM hub.core_repo r WHERE r.org_id = %(org)s AND r.unlisted_at IS NULL"
    " AND r.coordinated AND r.full_name IS NOT NULL AND r.read_error IS NOT NULL AND NOT EXISTS (SELECT 1"
    " FROM hub.core_pull_overview o CROSS JOIN LATERAL unnest(o.repos) AS s(name) WHERE o.org_id = %(org)s"
    " AND lower(s.name) = r.full_name) ORDER BY r.full_name LIMIT %(limit)s"
)
"""The first core repositories GitHub refuses to the hub that the setting does not name, by name, each with the reason.
One it names keeps its place there, without a count."""
REFUSED_TOTAL: LiteralString = (
    "SELECT count(*) FROM hub.core_repo r WHERE r.org_id = %(org)s AND r.unlisted_at IS NULL"
    " AND r.coordinated AND r.full_name IS NOT NULL AND r.read_error IS NOT NULL AND NOT EXISTS (SELECT 1"
    " FROM hub.core_pull_overview o CROSS JOIN LATERAL unnest(o.repos) AS s(name) WHERE o.org_id = %(org)s"
    " AND lower(s.name) = r.full_name)"
)
"""How many repositories `REFUSED` would name without its bound."""
RECONCILED: LiteralString = "SELECT c.id FROM hub.covered_repo c WHERE c.org_id = %s AND c.reconciled_at IS NOT NULL"
"""The covered repositories of which the hub once read every open pull request. One before that is in no figure: as a
repository without a current count it would make each total incomplete meanwhile. `outside` names it as `pending`."""


def _own(source: Source) -> LiteralString:
    """That the pull request `p` counts by itself: the platform created it, in one of the repositories `created`."""
    return "(p.platform AND p.repo_id = ANY(%(created)s::uuid[]))" if source is COVERED else "false"


def _out(source: Source) -> LiteralString:
    """The rows that count no longer: ended, or of none of the repositories with a current count and not counted by
    themselves (`_own`). `stored_at` stays, here and in `_in`: nothing of the row was worked out."""
    return (
        "UPDATE "
        + source.shown
        + " u SET counted = false FROM (SELECT s.pull_id FROM "
        + source.shown
        + " s JOIN "
        + source.pull
        + " p ON p.id = s.pull_id WHERE s.org_id = %(org)s AND s.counted AND s.pull_id > %(after)s"
        " AND (p.state <> 'open' OR (p.repo_id <> ALL(%(repos)s::uuid[]) AND NOT "
        + _own(source)
        + ")) ORDER BY s.pull_id LIMIT %(limit)s) f"
        " WHERE u.pull_id = f.pull_id RETURNING u.pull_id"
    )


def _in(source: Source) -> LiteralString:
    """The rows that count from now on: open, of a repository every open pull request of which this pass worked out. In
    one that only keeps its count, an uncounted row is the last one of a reopened pull request: `store` counts it again
    when it is worked out, and never this statement with the facts of before. One that counts by itself (`_own`) does
    with a row of its present facts."""
    return (
        "UPDATE "
        + source.shown
        + " u SET counted = true FROM (SELECT s.pull_id FROM "
        + source.shown
        + " s JOIN "
        + source.pull
        + " p ON p.id = s.pull_id WHERE s.org_id = %(org)s AND NOT s.counted AND s.pull_id > %(after)s"
        " AND p.state = 'open' AND (p.repo_id = ANY(%(repos)s::uuid[]) OR ("
        + _own(source)
        + " AND s.changed_at = p.changed_at)) ORDER BY s.pull_id LIMIT %(limit)s) f"
        " WHERE u.pull_id = f.pull_id RETURNING u.pull_id"
    )


AGE_SECONDS = 60
"""A covered row older than this is worked out again though nothing of its pull request changed: its age class moves
with the time, and its responsible task or that task's person can change."""
LATE_SECONDS = 2 * AGE_SECONDS
"""A covered row older than this was due and could not be worked out: its repository is behind (`BEHIND`)."""
_OUTDATED: LiteralString = (
    "(s.pull_id IS NULL OR s.changed_at IS DISTINCT FROM coalesce(p.changed_at, p.read_at) OR s.stored_at < %(old)s)"
)
"""An open covered pull request `p` without a row `s`, with a row of older facts, or with one last worked out before
`old`."""
DUE: LiteralString = (
    "SELECT p.id, p.org_id FROM hub.covered_pull p JOIN hub.covered_repo r ON r.id = p.repo_id"
    " AND ((r.state = 'covered' AND NOT r.only_created) OR (p.platform AND r.state <> 'retired'))"
    " LEFT JOIN hub.covered_pull_shown s ON s.pull_id = p.id WHERE p.state = 'open' AND "
    + _OUTDATED
    + " ORDER BY s.stored_at NULLS FIRST, p.id LIMIT %(limit)s"
)
"""The covered pull requests a pass works out, the ones without a row first, then those that wait longest."""
BEHIND: LiteralString = (
    "SELECT DISTINCT p.repo_id FROM hub.covered_pull p LEFT JOIN hub.covered_pull_shown s ON s.pull_id = p.id"
    " WHERE p.repo_id = ANY(%(repos)s) AND p.state = 'open' AND " + _OUTDATED
)
"""The covered repositories of which not every open pull request is worked out, as `_whole` says it of a core one."""
OPENED: LiteralString = (
    "SELECT p.number, p.id FROM hub.core_pull p WHERE p.repo_id = %(repo)s AND p.state = 'open'"
    " AND p.number > %(after)s ORDER BY p.number LIMIT %(limit)s"
)
"""One page of the open pull requests of a repository after the number `after`, by the partial index
`core_pull_open_number`."""
WORKED: LiteralString = (
    "INSERT INTO hub.core_repo_worked AS w (repo_id, org_id, worked_at, listed)"
    " SELECT r.id, r.org_id, %(now)s, n.listed FROM unnest(%(repos)s::uuid[], %(listed)s::bytea[]) n (repo_id, listed)"
    " JOIN hub.core_repo r ON r.id = n.repo_id ORDER BY r.id"
    " ON CONFLICT (repo_id) DO UPDATE SET worked_at = EXCLUDED.worked_at, listed = EXCLUDED.listed"
    " WHERE w.worked_at < EXCLUDED.worked_at"
)
"""Note that a pass worked out every open pull request it listed of these core repositories, with the time of its
listing (`now`) and the digest of what it listed of each (`listed`, `digest`); a time only moves forward, and its digest
with it, so two hubs' passes never take one back."""
PROVEN: LiteralString = (
    "SELECT w.repo_id, w.worked_at FROM hub.core_repo_worked w JOIN (SELECT p.repo_id,"
    " pg_catalog.sha256(pg_catalog.convert_to(string_agg(p.id::text, ',' ORDER BY p.id), 'UTF8')) AS listed,"
    " bool_and(s.pull_id IS NOT NULL AND s.changed_at IS NOT DISTINCT FROM coalesce(p.changed_at, p.read_at))"
    " AS present FROM hub.core_pull p LEFT JOIN hub.core_pull_shown s ON s.pull_id = p.id"
    " WHERE p.repo_id = ANY(%(repos)s::uuid[]) AND p.state = 'open' GROUP BY p.repo_id) o ON o.repo_id = w.repo_id"
    " WHERE w.worked_at >= %(since)s AND w.listed = o.listed AND o.present"
)
"""The core repositories among `repos` a pass of any hub worked out completely since `since` (`WORKED`), whose open
pull requests are exactly the ones that pass listed (`listed`) and each has a row of its present facts. So a pull
request the pass did not list - one opened or reopened since, also one whose read began before the listing and was
stored after it - keeps its repository to the next pass, whatever the clocks of its reader and of the pass say (Review 2
of #5163, Review 1 of #5337); so does one the pass listed that was closed since. A listed one whose facts changed since
keeps it too until a row of its present facts is stored, by the next pass or by `nextstore.store_now`, and a row stored
again of unchanged facts, such as a new age or next step, keeps it proven. Each with the time of that pass's listing.
One read of the open pull requests of `repos` (the partial index `core_pull_open_number`) gives both, the digest as
`digest` makes it of a listing, and whether each has a row of its present facts (Review 2 of #5337: the first save
at the volume is measured whole)."""


PAGELESS: LiteralString = (
    "SELECT EXISTS (SELECT 1 FROM hub.core_pull_overview WHERE org_id = %(org)s)"
    " OR EXISTS (SELECT 1 FROM hub.core_pull_counted WHERE org_id = %(org)s)"
)
"""Whether the organization has a setting or a stored row of its figures, so `settle` keeps its rows, not `precount`."""


def _pageless(connection: Connection, org_id: UUID) -> bool:
    found = connection.execute(PAGELESS, {"org": org_id}).fetchone()
    return found is not None and not found[0]


def saved_meanwhile(connection: Connection, org_id: UUID) -> bool:
    """Whether the organization whose rows the caller prepares (`preparing`) has a setting or a row of its figures by
    now: a save during the steps, which only the caller's last step settles (`settle` with `prepared`)."""
    return not _pageless(connection, org_id)


PREPARE: LiteralString = (
    "SELECT pg_catalog.pg_try_advisory_lock(pg_catalog.hashtextextended('core_pull_precount:' || %s::uuid, 0))"
)
UNPREPARE: LiteralString = (
    "SELECT pg_catalog.pg_advisory_unlock(pg_catalog.hashtextextended('core_pull_precount:' || %s::uuid, 0))"
)
UNPREPARED: LiteralString = (
    "SELECT NOT EXISTS (SELECT 1 FROM pg_catalog.pg_locks l WHERE l.locktype = 'advisory' AND l.granted"
    " AND l.objsubid = 1 AND l.database = (SELECT d.oid FROM pg_catalog.pg_database d"
    " WHERE d.datname = pg_catalog.current_database())"
    " AND l.classid = ((h.k >> 32) & 4294967295)::oid AND l.objid = (h.k & 4294967295)::oid)"
    " FROM (SELECT pg_catalog.hashtextextended('core_pull_precount:' || %s::uuid, 0) AS k) h"
)
"""Whether no session holds the preparation of the organization's rows (`PREPARE`), read from the lock table without
taking that lock: so a settlement that asks is never taken for a preparation by another one that asks at the same
time, and it makes no start of a preparation fail (Review 2 of #5545 at 4bb34f7). A lock of 64 bits stands there with
its upper half as `classid`, its lower half as `objid` and `objsubid` 1. A preparation that begins after the answer
gets the lock of the figures only after the asking settlement ended, and reads what it stored (`precounting`): one
that counts something ends the preparation before its first step."""


def unprepared(connection: Connection, org_id: UUID) -> bool:
    """Whether no hub prepares the rows of the organization now (`UNPREPARED`)."""
    row = connection.execute(UNPREPARED, (org_id,)).fetchone()
    return row is not None and bool(row[0])


@contextmanager
def preparing(connection: Connection, org_id: UUID) -> Iterator[None]:
    """Hold the preparation of the rows of an organization without a page (`precount`) for the block, on this idle
    `connection` and beside the lock of its figures (`held`), which each step takes and gives back: one hub at a time
    prepares them, from the start of its steps to its note, so no two passes with different repositories worked out
    flip the same rows in and out by turns (Review 2 of #5545). Where another hub holds it, `Contended`: that one
    prepares them, and its note follows its rows. No settlement of the organization runs meanwhile (`settle`,
    `UNPREPARED`): the caller's last step settles it where a save came during the steps."""
    with connection.transaction():
        row = connection.execute(PREPARE, (org_id,)).fetchone()
    if row is None or not row[0]:
        raise Contended(str(org_id))
    try:
        yield
    finally:
        advisory.unlock(connection, UNPREPARE, (org_id,), key=org_id, owner="pulls.shown")


NEWER: LiteralString = "SELECT repo_id FROM hub.core_repo_worked WHERE org_id = %(org)s AND worked_at > %(at)s"
"""The repositories of the organization a later pass than the one of `at` has noted: that one prepared their rows."""


@dataclass(frozen=True)
class Prepared:
    """What the steps of `precount` of one pass change: the rows of `whole` count, the rows outside `kept` do not."""

    whole: tuple[UUID, ...]
    """The repositories whose rows count from now on."""
    kept: tuple[UUID, ...]
    """`whole` and the repositories a later pass noted, whose rows this pass leaves as they are."""


def precounting(connection: Connection, org_id: UUID, now: datetime, *, listed_at: datetime) -> Prepared | None:
    """What `precount` changes for an organization without a known count (`KNOWN`), as a pass that listed at
    `listed_at` leaves it: the rows of each repository of `LIKELY` count, as the pages of the pass store them (`store`),
    so the steps only correct a row no page wrote, and no step and no page turn a flag the other set (Review 2 of #5545
    at 4bb34f7: with the rows of each pass's own repositories worked out the pages wrote every row false and a first
    save just before the steps had them all rewritten). A repository a later pass noted (`NEWER`) it leaves to that
    pass, so a pass that ran late never takes back what a newer one prepared and noted. None for an organization with a
    known count: `settle` keeps its rows."""
    if connection.execute(KNOWN, ([org_id],)).fetchone() is not None:
        return None
    newer = {row[0] for row in connection.execute(NEWER, {"org": org_id, "at": listed_at}).fetchall()}
    whole = tuple(repo for _org, repo in sorted(_likely(connection, [org_id], now)) if repo not in newer)
    return Prepared(whole, (*whole, *sorted(newer)))


Cursor = tuple[int, UUID]
"""Where the steps of `precount` stand: 0 while rows leave the counted ones (`_out`), 1 while rows join them (`_in`),
and the last pull request done."""
START: Cursor = (0, UUID(int=0))


def precount(connection: Connection, org_id: UUID, prepared: Prepared, at: Cursor) -> Cursor | None:
    """One step of keeping the flag `counted` of the rows of an organization without a page (`precounting`): at most
    `WRITE` rows after the cursor `at` that count no longer (`_out`), then at most `WRITE` that count from now on
    (`_in`), so the caller's transaction holds the organization for one statement. The cursor moves forward only, so the
    steps end after one sweep of the rows whatever another writer does meanwhile (Review 2 of #5545). The next cursor,
    None after the last step.

    The rows the pages of a pass store keep their flag (`store`), so the flag changes with the rows and the settlement
    after the first save finds the rows of every coordinated repository the passes' note proves (`PROVEN`) counted
    already: it flips none of them and counts the figures from the rows, instead of writing every row before the page
    hears of the save (CONTRIBUTING E-105). The caller notes the pass's repositories (`worked_out`) in the transaction
    of the last step, so a note of this pass never stands before its rows (Review 2 of #5545). Nothing reads the flag of
    such an organization: it has no known count (`counted`), so no list or figure shows a row, and the first `settle`
    that counts something decides every row again, with `PROVEN`, whatever this left.

    A first save during the steps stops none of them: no settlement runs while they last (`settle` without `prepared`
    is `Contended`, `UNPREPARED`), so the steps go on to the end of their sweep and the caller settles the organization
    in the transaction of the last step, with its note (Review 2 of #5545 at 6c2198b: a step that took the save for the
    end noted rows it had not prepared, and a settlement before it found no note and flipped the prepared rows back).

    A step whose organization has a known count by now (`KNOWN`) flips nothing and is the last: a hub of the release
    before, which knows no preparation, settled it between two steps, and from then on the rows follow that settlement,
    not what `precounting` read before it, so no step counts a row of a repository without a current count while the
    page shows the figures (Review 2 of #5545 at a211c2b). The caller's last step then notes and settles as always."""
    if connection.execute(KNOWN, ([org_id],)).fetchone() is not None:
        return None
    phase, after = at
    flip, repos = (_out, prepared.kept) if phase == 0 else (_in, prepared.whole)
    asked = {"org": org_id, "repos": list(repos), "created": [], "after": after, "limit": WRITE}
    rows = connection.execute(flip(CORE), asked).fetchall()
    if len(rows) == WRITE:
        return phase, max(row[0] for row in rows)
    return (1, UUID(int=0)) if phase == 0 else None


def digest(pulls: Iterable[UUID]) -> bytes:
    """The digest of a listing of open pull requests of one repository, as `PROVEN` makes it of the present ones: the
    SHA-256 of their IDs in the order of PostgreSQL's `uuid`, which is the order of their text, joined by commas."""
    return hashlib.sha256(",".join(sorted(str(pull) for pull in pulls)).encode()).digest()


def worked_out(
    connection: Connection, listed: Mapping[UUID, Collection[UUID]], done: Collection[UUID], listed_at: datetime
) -> int:
    """Note the core repositories of which a pass worked out every open pull request it listed (`listed`: those pull
    requests per repository, read at `listed_at`; `done`: the ones it worked out and stored), with `listed_at` as their
    time and the digest of what it listed (`WORKED`); how many. One statement of at most one row per repository: for
    an organization with a page outside the lock of its figures, for one whose rows the pass prepares in the last step
    of that preparation, under that lock (`agent_hub.coordinator.nextstore._precounted`). Whether the open pull requests
    are still those the settlement judges itself (`PROVEN`)."""
    worked = frozenset(done)
    repos = sorted(repo for repo, pulls in listed.items() if worked.issuperset(pulls))
    if repos:
        digests = [digest(listed[repo]) for repo in repos]
        connection.execute(WORKED, {"repos": repos, "listed": digests, "now": listed_at})
    return len(repos)


COUNTED: LiteralString = (
    "INSERT INTO hub.core_pull_counted AS c (org_id, repos, size, uncounted, known, counted_at)"
    " VALUES (%(org)s, %(repos)s, %(size)s, %(uncounted)s, %(known)s, %(at)s)"
    " ON CONFLICT (org_id) DO UPDATE SET repos = EXCLUDED.repos, size = EXCLUDED.size, uncounted = EXCLUDED.uncounted,"
    " known = EXCLUDED.known, counted_at = coalesce(EXCLUDED.counted_at, c.counted_at)"
)
FIRST: LiteralString = (
    "INSERT INTO hub.core_pull_counted (org_id, repos, size, uncounted, known)"
    " VALUES (%(org)s, %(repos)s, %(size)s, %(size)s, false) ON CONFLICT (org_id) DO NOTHING"
)
FIRST_WAIT_MS = 1
"""How long `first` waits for a lock, PostgreSQL's smallest `lock_timeout`: it waits for no transaction that holds the
organization's row (ADR-1191 V51)."""
_BOUND_FIRST: LiteralString = (
    "SELECT b.before, pg_catalog.set_config('lock_timeout', %s, true) FROM"
    " (SELECT pg_catalog.current_setting('lock_timeout') AS before OFFSET 0) b"
)
"""The bound of `first`'s lock waits, set in the statement that reads the bound before it (the subquery runs first)."""
_RESTORE: LiteralString = "SELECT pg_catalog.set_config('lock_timeout', %s, true)"


UNCOUNTED = "uncounted"
"""The key of an entry of `hub.core_pull_counted.repos` that says whether the entry is one of the row's `uncounted`: a
repository of the setting without a current count. `settle` stores it with the count, so the read that names exactly
these repositories (`agent_hub.pulls.overview.counts` with `uncounted`) selects stored entries and works out nothing
(KONZEPT E-101). A repository that stands after the setting's only for the pull requests the platform created has no
current count either and is none of them. An entry a hub from before stored has no such key: the row then does not say
which of its repositories they are (`Counted.marked`), until the next pass of `coordinator.next_steps` stores it."""


SETTLED = "settled_at"
"""The key of each entry of `hub.core_pull_counted.repos` that says when `settle` last checked the totals the page shows
against the rows. Unlike `counted_at` it moves also while a repository is behind: the totals follow the other ones then,
and the course over time ends at them (`agent_hub.pulls.course`). An entry a hub from before stored has none, and
`counted_at` is the time then (`Counted.settled_at`)."""


def _uncounted(name: str) -> dict[str, Any]:
    """The entry of a repository of a setting no pass has settled yet: not counted, and one of `uncounted`. The
    setting's row stores the same entry of each of its names (`hub.core_pull_overview.unsettled`, the trigger of
    migration `20270101235000_pull_overview_unsettled`), which `counted` answers while no row of
    `hub.core_pull_counted` exists."""
    return {"name": name, "id": None, "current": False, "worked_at": None, UNCOUNTED: True}


def first(connection: Connection, org_id: UUID, names: Sequence[str]) -> bool:
    """The stored state of an organization's first setting until the first pass settled it: no repository is counted.
    False when `FIRST` was left out because another transaction holds the organization's row (below), else True.

    A pass of `coordinator.next_steps` that inserts or updates the organization's row (`settle`) and has not committed
    holds it, and `FIRST` would wait for that commit only to insert nothing (`ON CONFLICT DO NOTHING`). So `FIRST` runs
    in a savepoint with the bound `FIRST_WAIT_MS` and is left out when it meets a lock: the save of the setting waits
    for no pass (ADR-1191 V51). That does not always end as a wait would. When nothing that holds it writes the row - a
    brief lock of the table, or a pass that rolls back - no row is stored; then `counted` answers the stored setting
    and its stored size with nothing counted, the state this insert stores, so the page reads that state after the
    save's frame `pulls`. When the holding pass commits, the row is the pass's, written from a snapshot without the new
    setting, as after a wait; `counted` reads that row, and so it does when a pass stored the row before any setting,
    which `FIRST` leaves as it is (`ON CONFLICT DO NOTHING`). In these two cases, as after every other save, the job
    the save wakes after its commit (`agent_hub.coordinator.nextstore.saved`) settles the organization from the stored
    rows and sends the frame `pulls`, so the page reads the new setting with its counts within one second (CONTRIBUTING
    E-105). The caller's own `lock_timeout` holds again afterwards."""
    repos = [_uncounted(name) for name in names]
    found = connection.execute(_BOUND_FIRST, (f"{FIRST_WAIT_MS}ms",)).fetchone()
    assert found is not None
    try:
        with connection.transaction():  # a savepoint: a refused insert leaves the caller's transaction usable
            connection.execute(FIRST, {"org": org_id, "repos": Jsonb(repos), "size": len(repos)})
        stored = True
    except psycopg.errors.LockNotAvailable:
        stored = False
    connection.execute(_RESTORE, (found[0],))
    return stored


class Listed(NamedTuple):
    """One repository of the page."""

    name: str
    repo: UUID | None
    """Its row in the tables of `source`, None for a name of the setting the hub does not read."""
    current: bool
    """Its read is current."""
    source: Source = CORE
    only_created: bool = False
    """Only the pull requests the platform created are kept of it, so its count is always the hub's own knowledge."""


def setting(connection: Connection, org_id: UUID, now: datetime) -> list[Listed]:
    """The repositories of the page as they are now (module docstring), each once in any case of its name: a covered one
    the setting names stands at its place there. Last the ones of which the hub keeps only what the platform created."""
    from agent_hub.pulls.covered import created  # noqa: PLC0415 - its store imports this module
    from agent_hub.pulls.covered import repos as covered_repos  # noqa: PLC0415

    asked = {"org": org_id, "now": now, "stale": STALE_SECONDS}
    found: dict[str, Listed] = {}
    for query in (SETTING, OTHERS):
        for row in connection.execute(query, asked).fetchall():
            found.setdefault(row[0].lower(), Listed(*row))
    reconciled = {row[0] for row in connection.execute(RECONCILED, (org_id,)).fetchall()}
    for name, repo, current in covered_repos.countable(connection, org_id, now):
        kept = found.get(name.lower())
        if repo in reconciled and (kept is None or kept.repo is None):
            found[name.lower()] = Listed(name if kept is None else kept.name, repo, current, COVERED)
    for name, repo, only in created.repositories(connection, org_id):
        kept = found.get(name)
        if only and (kept is None or kept.repo is None):
            found[name] = Listed(name if kept is None else kept.name, repo, True, COVERED, True)
    return list(found.values())


def _with_created(present: Sequence[Listed], repositories: Iterable[tuple[str, UUID, bool]]) -> list[Listed]:
    """The repositories of `setting` (`present`, each at its place) and after them every other one with an open pull
    request the platform created, without a current count."""
    found = {one.name.lower(): one for one in present}
    for name, repo, _only in repositories:
        kept = found.get(name)
        if kept is None or kept.repo is None:
            found[name] = Listed(name if kept is None else kept.name, repo, False, COVERED)
    return list(found.values())


def unreadable(connection: Connection, org_id: UUID) -> list[tuple[str, str]]:
    """The first repositories the page would show and the hub cannot count at all, by name, each with its reason: at
    most `covered.repos.UNREADABLE_MAX`, as each of its two statements reads no more."""
    from agent_hub.pulls.covered import repos as covered_repos  # noqa: PLC0415 - its store imports this module

    most = covered_repos.UNREADABLE_MAX
    refused = connection.execute(REFUSED, {"org": org_id, "limit": most}).fetchall()
    found = [*((str(name), str(reason)) for name, reason in refused), *covered_repos.unreadable(connection, org_id)]
    return sorted(found)[:most]


OUTSIDE = ("unreadable_total", "unreadable", "pending_total", "pending")
"""The fields of `outside`."""
KEPT: LiteralString = (
    "INSERT INTO hub.covered_cursor AS k (org_id, seq, unreadable_total, pending_total, unreadable, pending)"
    " VALUES (%(org)s, 0, %(unreadable_total)s, %(pending_total)s, %(unreadable)s, %(pending)s)"
    " ON CONFLICT (org_id) DO UPDATE SET unreadable_total = EXCLUDED.unreadable_total,"
    " pending_total = EXCLUDED.pending_total, unreadable = EXCLUDED.unreadable, pending = EXCLUDED.pending"
    " WHERE (k.unreadable_total, k.pending_total, k.unreadable, k.pending) IS DISTINCT FROM"
    " (EXCLUDED.unreadable_total, EXCLUDED.pending_total, EXCLUDED.unreadable, EXCLUDED.pending)"
)
"""Store what `keep_outside` worked out on the organization's row of the job `pulls.covered_repos`; its cursor `seq`
stays, and an unchanged row is not written."""
KEPT_OUTSIDE: LiteralString = (
    "SELECT k.unreadable_total, k.pending_total, k.unreadable, k.pending FROM hub.covered_cursor k"
    " WHERE k.org_id = %(org)s"
)
"""The one row `outside` reads, by its primary key."""
OUTSIDE_TURN: LiteralString = (
    "SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('covered_outside:' || %s::uuid, 0))"
)
"""One writer of an organization's row at a time, from before it reads until its commit (`keep_outside`)."""
COUNTED_ORGS: LiteralString = "SELECT c.org_id FROM hub.core_pull_counted c ORDER BY c.org_id"
"""The organizations with a pull requests page: one row each."""


def keep_outside(connection: Connection, org_id: UUID) -> None:
    """Work out which repositories are in none of the figures and store it for `outside`: how many the hub cannot read
    and how many covered ones it has not read completely yet (`covered.repos.totals`), and the first of each by name
    with its reason, as many as the contracts allow. The job `pulls.covered_repos` calls it every pass, so no
    request counts or lists repositories.

    Three writers store this row: that job, the reader of the covered repositories and the relay with a `repository`
    delivery. Each first takes the organization's turn (`OUTSIDE_TURN`), a lock of its transaction, as the last lock it
    takes. So a writer never stores what it read before another one committed: it waits for that commit, and every
    statement after the wait reads what is committed then (the callers' transactions read committed). Without it a
    reader that counted before the relay's commit would store its older answer after it, and the page's frame would
    read a repository as it was before the delivery until a timed pass (rule E-105).

    The wait is that of the statements of this function in the other writer's transaction and of its commit: the
    job and the reader call it in a transaction of its own, and the relay as the last write of a delivery's step. No
    request takes the turn, and unlike `held` no transaction of one snapshot does, so none holds it for long."""
    from agent_hub.pulls.covered import repos as covered_repos  # noqa: PLC0415 - its store imports this module

    connection.execute(OUTSIDE_TURN, (org_id,))
    refused = connection.execute(REFUSED_TOTAL, {"org": org_id}).fetchone() or (0,)
    unread, waiting = covered_repos.totals(connection, org_id)
    named = {"unreadable": unreadable(connection, org_id), "pending": covered_repos.pending(connection, org_id)}
    found = {part: Jsonb([{"name": name, "reason": reason} for name, reason in repos]) for part, repos in named.items()}
    totals = {"unreadable_total": int(refused[0]) + unread, "pending_total": waiting}
    connection.execute(KEPT, {"org": org_id, **totals, **found})


def outside(connection: Connection, org_id: UUID, names: bool) -> dict[str, Any]:
    """What an answer says of the repositories that are in none of its figures: how many the hub cannot read
    (`unreadable`), how many covered ones it has not read completely yet (`covered.repos.pending`: the first read runs,
    fails or waits for GitHub's budget), and with `names`, for an admin of the organization only (ADR-3765), the first
    of each with its reason; null for every other member.

    It is one row read by its key, as the job `pulls.covered_repos` stored it in its newest pass (`keep_outside`): at
    most one pass old, and none and nothing named before the first pass of an organization."""
    row = connection.execute(KEPT_OUTSIDE, {"org": org_id}).fetchone()
    unread, waiting, unreadable_names, pending_names = (0, 0, [], []) if row is None else row
    return {
        "unreadable_total": int(unread),
        "unreadable": list(unreadable_names) if names else None,
        "pending_total": int(waiting),
        "pending": list(pending_names) if names else None,
    }


def _whole(connection: Connection, repo: UUID, worked: Collection[UUID]) -> bool:
    """Whether every open pull request of the repository is in `worked`, read `WRITE` per statement (`OPENED`). One is
    not when its page failed or was left to another hub, or when it was opened or reopened after the pass had listed the
    open ones. With nothing worked out - a settlement between two passes - one open pull request answers it, so the
    first is read alone and no page of them (Review 2 of #5337: the first save at the volume is measured whole)."""
    if not worked:
        return connection.execute(OPENED, {"repo": repo, "after": 0, "limit": 1}).fetchone() is None
    after = 0
    while True:
        rows = connection.execute(OPENED, {"repo": repo, "after": after, "limit": WRITE}).fetchall()
        if any(pull not in worked for _number, pull in rows):
            return False
        if len(rows) < WRITE:
            return True
        after = rows[-1][0]


OPENED_IN: LiteralString = (
    "SELECT EXISTS (SELECT 1 FROM hub.core_pull p WHERE p.repo_id = ANY(%s::uuid[]) AND p.state = 'open')"
)
"""Whether any of the repositories has an open pull request, by the partial index `core_pull_open_number`."""
PROVISIONAL: LiteralString = (
    "SELECT EXISTS (SELECT 1 FROM hub.core_pull_shown s WHERE s.org_id = %s AND s.counted"
    " AND s.repo_id <> ALL(%s::uuid[]))"
)
"""Whether the organization has a counted core row of a repository other than these."""


def _opened(connection: Connection, repos: Sequence[str]) -> bool:
    row = connection.execute(OPENED_IN, (list(repos),)).fetchone()
    return row is not None and bool(row[0])


def _provisional(connection: Connection, org_id: UUID, repos: Sequence[str]) -> bool:
    """Whether a core row of a repository outside `repos` still carries the flag the pages of a pass gave it while the
    organization had no known count (`store`, `LIKELY`). A settlement whose only current repositories have no open pull
    request - a fresh, empty one, which needs no proof - keeps the organization without a known count then, and those
    repositories without a current count, so no list shows a row of theirs (Review 2 of #5545 at 17d86f3): it would
    flip every such row out only for the next settlement with the passes' note to flip them in again, and the first
    save's counts would wait for that rewrite (Review 2 of #5545 at a211c2b, CONTRIBUTING E-105). Asked only for such a
    settlement."""
    row = connection.execute(PROVISIONAL, (org_id, list(repos))).fetchone()
    return row is not None and bool(row[0])


def _flip(connection: Connection, statement: LiteralString, asked: Mapping[str, Any]) -> bool:
    """Run `_out` or `_in` over all of its rows, `WRITE` of them per statement; whether there was one."""
    after, found = UUID(int=0), 0
    while True:
        rows = connection.execute(statement, {**asked, "after": after, "limit": WRITE}).fetchall()
        found += len(rows)
        if len(rows) < WRITE:
            return found > 0
        after = max(row[0] for row in rows)


def settle(
    connection: Connection,
    org_id: UUID,
    now: datetime,
    *,
    worked: Collection[UUID],
    prepared: bool = False,
) -> bool:
    """Store which repositories of the setting have a current count, which rows count, and the figures; True when any of
    it changed. `worked` are the pull requests of the core repositories this pass worked out and stored. Empty between
    two passes - after a save of the setting (`agent_hub.coordinator.nextstore.settle_saved`) or a `repository`
    delivery (`settle_between`) -: then a core repository with an open pull request keeps what the stored row of the
    organization says of it, its count by the same rule as below and its `worked_at`, and `counted_at` stays, so the
    settlement reads only what the passes of any hub stored and counts nothing at the event (KONZEPT E-101). Such a
    repository without a kept count in the row (`_kept`) also gets a current count where a pass of any hub worked out
    all of it within `STALE_SECONDS`, its open pull requests are exactly the ones that pass listed and each has a row
    of its present facts (`PROVEN`, `worked_out`), with the time of that pass's listing as `worked_at`: so the first
    save of a setting, whose row holds no count yet, shows the counts at once (Review 1 of #5163). Only those ask
    `PROVEN`: a save that keeps every count, such as a new order, reads and flips nothing more (Review 1 of #5337).
    Their rows the passes counted already (`precount`, kept by `store`), so the first save flips none of a proven
    coordinated one and counts the figures from the rows (Review 2 and Review 1 of #5545).

    While a hub prepares the rows of the organization (`preparing`), it is `Contended` and changes nothing: that hub
    settles it in the transaction of its last step, with the note that proves those rows (`prepared`, the caller's own
    preparation, `agent_hub.coordinator.nextstore._precounted`). So a first save during the first sweep, before any
    note, neither flips the rows prepared so far back nor waits for the next pass: its counts come with the note that
    proves them (Review 2 of #5545 at 6c2198b).

    A repository gets a current count only here, with a current read and every open pull request of it in `worked` - of
    a covered one, which a pass works out only when it is due, with a row of its present facts and none later than
    `LATE_SECONDS` (`BEHIND`) -, and only then its `worked_at` moves. One of which some are missing keeps the count it
    has for `STALE_SECONDS` after `worked_at`; without a current one it gets none, however young that time is.
    `counted_at` stays where it was while a repository with a current read is behind. The caller holds `held`.

    The pull requests the platform created count by themselves (`_own`): their repositories stand after those of the
    setting (`_with_created`), and only a repository of the setting without a current count is `uncounted`."""
    from agent_hub.pulls.covered import created  # noqa: PLC0415 - its store imports this module

    if not prepared and not unprepared(connection, org_id):
        raise Contended(str(org_id))
    present = setting(connection, org_id, now)
    asked_for, own = len(present), created.repositories(connection, org_id)
    present = _with_created(present, own)
    before = connection.execute("SELECT repos FROM hub.core_pull_counted WHERE org_id = %s", (org_id,)).fetchone()
    kept = {repo["id"]: repo for repo in before[0] if repo["id"] is not None} if before is not None else {}
    # never back: two hubs of a deployment settle in turn, and their clocks differ
    settled = max([now, *(datetime.fromisoformat(repo[SETTLED]) for repo in kept.values() if SETTLED in repo)])
    read = [(one.repo, one.source) for one in present if one.repo is not None and one.current and not one.only_created]
    done = frozenset(worked)
    behind = {repo for repo, source in read if source is CORE and not _whole(connection, repo, done)}
    asked = {
        "repos": [repo for repo, source in read if source is COVERED],
        "old": now - timedelta(seconds=LATE_SECONDS),
    }
    since = now - timedelta(seconds=STALE_SECONDS)
    proven: dict[UUID, datetime] = {}
    # between two passes: what the passes of any hub worked out (`PROVEN`), only for the repositories without a current
    # count in the stored row - at the first save or a repository added - since every other keeps its own (below)
    wanting = sorted(repo for repo in behind if not _kept(kept.get(_text(repo), {}), since))
    if not done and wanting:
        proven = dict(connection.execute(PROVEN, {"repos": wanting, "since": since}).fetchall())
    behind |= {row[0] for row in connection.execute(BEHIND, asked).fetchall()}
    repos: list[dict[str, Any]] = []
    whole: list[UUID] = []
    for place, (name, repo, fresh, source, only) in enumerate(present):
        entry = kept.get(_text(repo), {})
        last = entry.get("worked_at")
        if repo is not None and fresh and repo not in behind:
            if not only:
                whole.append(repo)
            current, last = True, now.isoformat()
        elif repo is not None and fresh and repo in proven:
            whole.append(repo)
            times = [proven[repo], *([datetime.fromisoformat(last)] if last else [])]
            current, last = True, max(times).isoformat()
        else:
            current = fresh and _kept(entry, since)
        one = {"name": name, "id": _text(repo), "current": current, "worked_at": last}
        more = {"covered": True, **({"only_created": True} if only else {})} if source is COVERED else {}
        # one of the setting without a current count: exactly the entries `uncounted` below counts (`UNCOUNTED`)
        said = {UNCOUNTED: place < asked_for and not current, SETTLED: settled.isoformat()}
        repos.append({**one, **more, **said})
    counted_now = [repo["id"] for repo in repos if repo["current"] and "only_created" not in repo]
    mine = [repo for _name, repo, _only in own]
    core_now = [repo["id"] for repo in repos if repo["current"] and "covered" not in repo]
    empty_only = bool(counted_now) and len(core_now) == len(counted_now) and not _opened(connection, core_now)
    if empty_only and not mine and _provisional(connection, org_id, counted_now):
        # a count of only repositories without an open pull request is none while rows of others are flagged: they get
        # no current count either, so no list shows a row of theirs the settlement did not take back, such as the last
        # one, closed since the pages (Review 2 of #5545 at 17d86f3)
        counted_now = _counted_none(repos, asked_for)
    known = bool(mine) or bool(counted_now)
    # without a known count the core rows keep the flag the pages give them (`store`, `LIKELY`): nothing shows them, and
    # a settlement that took it back would turn every row against the next page (Review 2 of #5545 at 4bb34f7)
    moved = [
        _flip(connection, flip(source), {"org": org_id, "repos": of, "created": mine})
        for source in SOURCES
        if known or source is not CORE
        for flip, of in ((_out, counted_now), (_in, whole))
    ]
    changed = refigure(connection, org_id, now)
    values = {
        "org": org_id,
        "repos": Jsonb(repos),
        "size": len(repos),
        "uncounted": sum(1 for repo in repos if repo[UNCOUNTED]),
        "known": known,
        "at": None if behind else now,
    }
    connection.execute(COUNTED, values)
    return before is None or _said(before[0]) != _said(repos) or any(moved) or changed > 0


def _counted_none(repos: list[dict[str, Any]], asked_for: int) -> list[str]:
    """Take the current count of every entry back, each of the setting then `UNCOUNTED`; the repositories with a current
    count left, none."""
    for place, entry in enumerate(repos):
        if entry["current"]:
            entry["current"], entry[UNCOUNTED] = False, place < asked_for
    return []


def _kept(entry: Mapping[str, Any], since: datetime) -> bool:
    """Whether the stored entry of a repository holds a current count that is still kept: counted whole at `since` or
    later (`STALE_SECONDS`)."""
    return entry.get("current") is True and datetime.fromisoformat(entry["worked_at"]) >= since


def _said(repos: Iterable[Mapping[str, Any]]) -> list[tuple[Any, ...]]:
    """What the reads answer of the entries: `worked_at` and `SETTLED` move with every pass and are no news for a page.
    An entry a hub from before `UNCOUNTED` stored names none, so the first pass after it is news and the pages read
    again."""
    return [(repo["name"], repo["id"], repo["current"], repo.get(UNCOUNTED)) for repo in repos]


# ---------------------------------------------------------------------------------------------------------- the reads


@dataclass(frozen=True)
class Scope:
    """Whose pull requests a read holds: those of the whole setting, of a workgroup (their responsible task lies in it),
    or of a person in a workgroup."""

    wg: UUID | None = None
    person: UUID | None = None

    def where(self, alias: LiteralString) -> LiteralString:
        """The condition on the scope columns of a stored figure or point of `alias`, which the unique index serves."""
        found: LiteralString = ""
        for column, value in (("wg_id", self.wg), ("person_id", self.person)):
            found += " AND " + alias + "." + column + (" IS NULL" if value is None else " = %(" + column + ")s")
        return found

    def rows(self, alias: LiteralString) -> LiteralString:
        """The condition on the rows of `hub.core_pull_shown` of `alias` that the figures of this scope count: every row
        for the whole setting, every person's for a workgroup."""
        found: LiteralString = ""
        for column, value in (("wg_id", self.wg), ("person_id", self.person)):
            if value is not None:
                found += " AND " + alias + "." + column + " = %(" + column + ")s"
        return found

    def params(self) -> dict[str, Any]:
        return {"wg_id": self.wg, "person_id": self.person}


WHOLE = Scope()
"""The whole setting of the organization."""


@dataclass(frozen=True)
class Counted:
    """The stored state of an organization's setting."""

    repos: tuple[Mapping[str, Any], ...]
    """Each repository in the page's order (`setting`): `name`, `id` of its row or None, `current`, and `covered` true
    where that row is no core repository's."""
    size: int
    uncounted: int
    known: bool
    """The hub counts at least one repository, so a figure without a row is a real 0."""
    counted_at: datetime | None

    @property
    def settled_at(self) -> datetime | None:
        """When the totals the page shows were last checked against the rows (`SETTLED`)."""
        times = [datetime.fromisoformat(repo[SETTLED]) for repo in self.repos if SETTLED in repo]
        return max(times, default=self.counted_at)

    @property
    def marked(self) -> bool:
        """Whether the stored entries say which of them have no current count (`UNCOUNTED`). They do not while the row
        is one a hub from before that key stored, which an old hub can also write again during a deployment: then no
        entry names one, which is no statement that there is none (Review 2 of #5076)."""
        return all(UNCOUNTED in repo for repo in self.repos)

    def named(self, name: str) -> Mapping[str, Any] | None:
        """The repository `name` (`owner/name` in lower case), None when the setting does not name it."""
        return next((repo for repo in self.repos if repo["name"].lower() == name), None)


def source_of(repo: Mapping[str, Any]) -> Source:
    """The tables of a repository of `Counted.repos`; an entry an older hub stored is a core one."""
    return COVERED if repo.get("covered") else CORE


COUNTED_OR_SET: LiteralString = (
    "SELECT c.repos, c.size, c.uncounted, c.known, c.counted_at, o.unsettled, o.size"
    " FROM (SELECT %s::uuid AS org_id) k"
    " LEFT JOIN hub.core_pull_counted c ON c.org_id = k.org_id"
    " LEFT JOIN hub.core_pull_overview o ON o.org_id = k.org_id"
)
"""The organization's row of `hub.core_pull_counted` and, of its setting, the stored entries no pass has settled yet
and their stored number, in one statement by both primary keys."""


def counted(connection: Connection, org_id: UUID) -> Counted:
    """The stored state of the setting. Before the end of the first pass no repository of it is counted (`first`);
    `counted_at` stays null until a pass worked out every pull request.

    Without a row the state is the one `first` stores, read from the stored setting: the entry of each of its names in
    order, none counted and each marked as without a current count, as the setting's row stores them
    (`hub.core_pull_overview.unsettled`, migration `20270101235000_pull_overview_unsettled`), and its size as that row
    stores it (`size`, migration `20261231082400_pull_overview_size`); both are written with the names by the
    statement that writes them, so this read builds no entry and marks none (Review 2 of #5076). None and 0 without a
    setting. A first
    save leaves its row out when another transaction holds it (`first`), and then no pass may follow at once - the
    lock was brief, or the pass that held it rolled back -, so without this the page would read the empty state after
    the save's frame `pulls` until a later pass settles it (CONTRIBUTING E-105). A row that exists is answered as it
    is, also when it does not hold the newest setting yet (`first`: a row stored before any setting, or one a held pass
    commits after the save); the job the save wakes settles it (`agent_hub.coordinator.nextstore.saved`), within a
    second and with a second frame `pulls`. It reads only stored rows and figures and counts nothing
    (KONZEPT E-101, Review 2 of #4672)."""
    row = connection.execute(COUNTED_OR_SET, (org_id,)).fetchone()
    assert row is not None  # the subquery gives one row
    if row[0] is not None:
        return Counted(tuple(row[0]), *row[1:5])
    size = 0 if row[6] is None else int(row[6])  # no setting: no repository
    return Counted(tuple(row[5] or ()), size, size, False, None)


def read_figures(connection: Connection, org_id: UUID, scope: Scope, older: str) -> dict[tuple[str, str, str], int]:
    """The stored figures of a scope and an age (`AGES`) by kind, name and key; one that is missing is 0."""
    query: LiteralString = (
        "SELECT f.kind, f.name, f.key, f.value FROM hub.core_pull_figure f WHERE f.org_id = %(org)s AND f.age = %(age)s"
        + scope.where("f")
    )
    rows = connection.execute(query, {"org": org_id, "age": older, **scope.params()}).fetchall()
    return {(kind, name, key): value for kind, name, key, value in rows}
