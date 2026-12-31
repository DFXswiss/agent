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
  one whose reviews, checks and merge state are clean (`review_source.held_by`); `next`, who acts next (`NEXT`,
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
  worked out every open pull request of the repositories with a current read and checked the figures against the rows.
  The first save of a setting writes the row (`first`), so a request never works one out.
- `hub.core_pull_figure`: how many counted rows a scope, an age and a kind hold, in all and per state, next actor,
  repository and without a responsible task (`figures`). The figures of an organization are written in the transaction
  that writes its rows, one such transaction at a time (`held`), so a list and its total are the same fact in every
  state of the database. A figure without a row is 0. The state `REVIEW` of a client from before the split of
  `REVIEWS` has its own figure.

A repository becomes counted, or is no longer, in one step for all of its rows (`settle`), so no reader meets a sum of
some of them.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, LiteralString
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.db import advisory
from agent_hub.pulls import age, derive, review_source

Connection = psycopg.Connection[Any]

STATES = ("draft", "conflict", "red", "review_defects", "review_missing", "waiting", "ready")
"""The states of a row, in their order of precedence, which is also the order of `sort=state`: GitHub's draft, GitHub's
merge state `conflict`, the CI of the head failed, Review 1 or Review 2 found defects at the head, none did and one is
missing there, both hold and something else is awaited (the checks, GitHub's merge state, the end of a superseded one,
or a condition of the hub's merge, `Facts.hold`), and the `merge_ready` of one that is not superseded, as
`review_source.SHOWN` answers it. No author is waived Review 2, as no merge waives it (ADR-1153)."""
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
Review 1 and Review 2 (missing on the head, or with defects), the label or title "superseded", and a release pull
request, which the hub never merges by itself. A `ready` one has none but `release`. What the hub's merge decision holds
is no word of this list, it is named with its own condition (`Facts.hold`)."""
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
    " 'ci', p.ci, 'release', p.release, 'title', p.title, 'labels', p.labels, 'merge_ready', "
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
    + ") FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    + review_source.join()
    + " LEFT JOIN hub.task tt ON tt.id = p.responsible_task WHERE p.id = ANY(%(ids)s) AND p.state = 'open'"
)
"""The open ones among the pull requests with what the central synchronizer stored of them (ADR-1137), a review as the
pages show it (`review_source.SHOWN`), and their responsible task."""


def _review(item: Mapping[str, Any], run: int) -> str | None:
    """`missing` or `defects` of Review `run` on the head, None when it holds."""
    result = item[f"review{run}_result"]
    if not item[f"review{run}_on_head"] or result is None:
        return "missing"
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
    """Work on the head is missing: a conflict, a red check, or a review that is missing or found defects."""
    awaits: str | None
    """Nothing of the work is missing and only a result is: `CHECKS` while the checks of the head run, `GITHUB` when
    they passed and GitHub has not computed the merge state for the current head and base yet. None otherwise."""
    finished: bool
    """Nothing of the work is missing and the CI of the head passed. It may still be a draft. Only such a head can wait
    for a person (ADR-3398)."""
    hold: Mapping[str, Any] | None = None
    """The condition of the hub's merge that holds a `waiting` one whose own row is `merge_ready`
    (`review_source.held_by`), None for every other."""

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


def facts(connection: Connection, pulls: Sequence[UUID], *, records: bool, now: datetime) -> dict[UUID, Facts]:
    """The open ones among `pulls` by their ID as they stand at `now`. `records` is the switch `records_decide`
    (`review_source.params`)."""
    rows = connection.execute(FACTS, {"ids": list(pulls), **review_source.params(records, now)}).fetchall()
    return {row[0]: facts_of(row) for row in rows}


LOCK: LiteralString = (
    "SELECT pg_catalog.pg_try_advisory_lock(pg_catalog.hashtextextended('core_pull_figure:' || %s::uuid, 0))"
)
UNLOCK: LiteralString = (
    "SELECT pg_catalog.pg_advisory_unlock(pg_catalog.hashtextextended('core_pull_figure:' || %s::uuid, 0))"
)


class Contended(Exception):
    """Another hub writes the rows and figures of the organization."""


@contextmanager
def held(connection: Connection, orgs: Iterable[UUID]) -> Iterator[None]:
    """Hold the rows and figures of the organizations for the block, whose transaction the caller opens in it on this
    `connection`, idle until then. The one serialization point of every writer of this module: two hubs of a deployment
    write the rows, the figures and the setting's state of an organization one after the other.

    The lock is one of the session, taken in a transaction that ended before the caller's begins, and given back after
    that one was committed or rolled back. So the snapshot of a writer is always younger than the commit of the one
    before it; under a lock taken within the transaction of `REPEATABLE READ` it can be older, since the statement that
    asks for the lock already sets it, and PostgreSQL refuses only a write to the same row (Review 2 of #4386). An
    unlock that fails closes the connection, and the lock ends with it (`agent_hub.db.advisory`).

    No request waits for it, as only the job takes it, and no writer does (ADR-1191: a statement that waits for another
    transaction has no bound): where another hub holds one of them, `Contended`, and the caller comes again. The order
    of the organizations is the same everywhere."""
    taken: list[UUID] = []
    try:
        with connection.transaction():
            for org in sorted(set(orgs)):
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
KEEP: LiteralString = (
    "INSERT INTO hub.core_pull_shown AS s (pull_id, org_id, "
    + _COLUMNS
    + ", stored_at) SELECT v.pull_id, v.org_id, v.repo_id, v.number, v.counted, v.state, v.rank, v.blockers, v.next,"
    " v.age_hours, v.release, v.task_id, v.wg_id, v.person_id, v.created_at, v.changed_at, v.wgs, v.work, v.outside,"
    " v.merge_hold, %(now)s"
    " FROM jsonb_to_recordset(%(rows)s) AS v(pull_id uuid, org_id uuid, repo_id uuid, number integer, counted boolean,"
    " state text, rank smallint, blockers text[], next text, age_hours smallint, release boolean, task_id uuid,"
    " wg_id uuid, person_id uuid, created_at timestamptz, changed_at timestamptz, wgs uuid[], work jsonb,"
    " outside jsonb, merge_hold jsonb) ORDER BY v.pull_id"
    " ON CONFLICT (pull_id) DO UPDATE SET (" + _COLUMNS + ", stored_at) = (" + _EXCLUDED + ", EXCLUDED.stored_at)"
    " WHERE (" + _OURS + ") IS DISTINCT FROM (" + _EXCLUDED + ") RETURNING s.pull_id, s.org_id"
)
"""The facts and steps of a page, each row written only when it changed."""
CURRENT_REPOS: LiteralString = (
    "SELECT c.org_id, (e.value ->> 'id')::uuid FROM hub.core_pull_counted c CROSS JOIN LATERAL"
    " jsonb_array_elements(c.repos) AS e(value) WHERE c.org_id = ANY(%s) AND (e.value ->> 'current')::boolean"
)


def _text(value: UUID | None) -> str | None:
    return None if value is None else str(value)


def store(
    connection: Connection, found: Mapping[UUID, Facts], steps: Mapping[UUID, Step], now: datetime
) -> dict[UUID, UUID]:
    """Store the facts of a page with what happens next on each (`steps`), and the figures of each organization of which
    a row changed; the caller holds `held`. The organization of each changed pull request, by its ID."""
    orgs = sorted({item.org for item in found.values()})
    current = {(org, repo) for org, repo in connection.execute(CURRENT_REPOS, (orgs,)).fetchall()}
    rows = [
        {
            "pull_id": str(ident),
            "org_id": str(item.org),
            "repo_id": str(item.repo),
            "number": item.number,
            "counted": (item.org, item.repo) in current,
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
    changed: dict[UUID, UUID] = dict(connection.execute(KEEP, {"rows": Jsonb(rows), "now": now}).fetchall())
    for org in sorted(set(changed.values())):
        refigure(connection, org, now)
    return changed


# -------------------------------------------------------------------------------------------------------- the figures

Key = tuple[UUID | None, UUID | None, str, str, str, str]
"""A figure: its workgroup, its person, its age, its kind, its name and its key."""
CELLS: LiteralString = (
    "SELECT s.wg_id, s.person_id, s.age_hours, s.release, s.state, s.next, s.repo_id, s.task_id IS NULL, count(*)"
    " FROM hub.core_pull_shown s WHERE s.org_id = %s AND s.counted GROUP BY 1, 2, 3, 4, 5, 6, 7, 8"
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


def figures(cells: Iterable[Sequence[Any]]) -> Counter[Key]:
    """Every figure over the rows of `CELLS`: each counts in the whole setting, in the workgroup of its responsible task
    and for that task's person in it; in every age it is older than; in all and in its kind."""
    found: Counter[Key] = Counter()
    for wg, person, hours, release, state, actor, repo, no_task, count in cells:
        scopes = [(None, None)] if wg is None else [(None, None), (wg, None), (wg, person)]
        ages = [ALL, *(choice for choice, least in age.AGES.items() if hours >= least)]
        names = [(OPEN, ""), (STATE, state), (ACTOR, actor), (REPO, str(repo)), *([(NO_TASK, "")] if no_task else [])]
        names += [(STATE, REVIEW)] if state in REVIEWS else []
        for scope in scopes:
            for older in ages:
                for kind in (ALL, KINDS[release]):
                    for name, key in names:
                        found[(*scope, older, kind, name, key)] += count
    return found


def refigure(connection: Connection, org_id: UUID, now: datetime) -> int:
    """Count the rows of the organization again and write each figure that changed; how many did. The caller holds
    `held`."""
    wanted = figures(connection.execute(CELLS, (org_id,)).fetchall())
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
    return len(changed)


# -------------------------------------------------------------------------------------------------------- the setting

STALE_SECONDS = 600
"""A read older than this is no current count: twice the reconciliation interval while the bucket runs low (300 s,
ADR-1137 section 3), so a reader that reads keeps every count, and one that stopped shows a dash within ten minutes. The
same holds for rows the hub no longer works out (`settle`)."""
SETTING: LiteralString = (
    "SELECT s.name, r.id, r.id IS NOT NULL AND r.read_at IS NOT NULL AND r.read_error IS NULL"
    " AND r.read_failure IS NULL AND r.reconciled_at IS NOT NULL"
    " AND r.read_at >= %(now)s - make_interval(secs => %(stale)s)"
    " FROM hub.core_pull_overview o CROSS JOIN LATERAL unnest(o.repos) WITH ORDINALITY AS s(name, position)"
    " LEFT JOIN hub.core_repo r ON r.org_id = o.org_id AND r.unlisted_at IS NULL AND r.full_name = lower(s.name)"
    " WHERE o.org_id = %(org)s ORDER BY s.position"
)
"""The repositories of the setting with their listed row and whether its read is current: read without an error or a
failure, its first reconciliation completed (ADR-1490), and not older than `STALE_SECONDS`."""
OUT: LiteralString = (
    "UPDATE hub.core_pull_shown u SET counted = false, stored_at = %(now)s FROM (SELECT s.pull_id"
    " FROM hub.core_pull_shown s JOIN hub.core_pull p ON p.id = s.pull_id"
    " WHERE s.org_id = %(org)s AND s.counted AND s.pull_id > %(after)s"
    " AND (p.state <> 'open' OR p.repo_id <> ALL(%(repos)s::uuid[])) ORDER BY s.pull_id LIMIT %(limit)s) f"
    " WHERE u.pull_id = f.pull_id RETURNING u.pull_id"
)
"""The rows that count no longer: ended, or of none of the repositories with a current count."""
IN: LiteralString = (
    "UPDATE hub.core_pull_shown u SET counted = true, stored_at = %(now)s FROM (SELECT s.pull_id"
    " FROM hub.core_pull_shown s JOIN hub.core_pull p ON p.id = s.pull_id"
    " WHERE s.org_id = %(org)s AND NOT s.counted AND s.pull_id > %(after)s"
    " AND p.state = 'open' AND p.repo_id = ANY(%(repos)s::uuid[]) ORDER BY s.pull_id LIMIT %(limit)s) f"
    " WHERE u.pull_id = f.pull_id RETURNING u.pull_id"
)
"""The rows that count from now on: open, of a repository every open pull request of which this pass worked out. In one
that only keeps its count, an uncounted row is the last one of a reopened pull request: `store` counts it again when it
is worked out, and never this statement with the facts of before."""
OPENED: LiteralString = (
    "SELECT p.number, p.id FROM hub.core_pull p WHERE p.repo_id = %(repo)s AND p.state = 'open'"
    " AND p.number > %(after)s ORDER BY p.number LIMIT %(limit)s"
)
"""One page of the open pull requests of a repository after the number `after`, by the partial index
`core_pull_open_number`."""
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


def first(connection: Connection, org_id: UUID, names: Sequence[str]) -> None:
    """The stored state of an organization's first setting until the first pass settled it: no repository is counted."""
    repos = [{"name": name, "id": None, "current": False, "worked_at": None} for name in names]
    connection.execute(FIRST, {"org": org_id, "repos": Jsonb(repos), "size": len(repos)})


def setting(connection: Connection, org_id: UUID, now: datetime) -> list[tuple[str, UUID | None, bool]]:
    """The repositories of the setting as it is now: the name, the listed row or None, whether its read is current."""
    asked = {"org": org_id, "now": now, "stale": STALE_SECONDS}
    return [(name, repo, fresh) for name, repo, fresh in connection.execute(SETTING, asked).fetchall()]


def _covered(connection: Connection, repo: UUID, worked: Collection[UUID]) -> bool:
    """Whether every open pull request of the repository is in `worked`, read `WRITE` per statement (`OPENED`). One is
    not when its page failed or was left to another hub, or when it was opened or reopened after the pass had listed the
    open ones."""
    after = 0
    while True:
        rows = connection.execute(OPENED, {"repo": repo, "after": after, "limit": WRITE}).fetchall()
        if any(pull not in worked for _number, pull in rows):
            return False
        if len(rows) < WRITE:
            return True
        after = rows[-1][0]


def _flip(connection: Connection, statement: LiteralString, asked: Mapping[str, Any]) -> bool:
    """Run `OUT` or `IN` over all of its rows, `WRITE` of them per statement; whether there was one."""
    after, found = UUID(int=0), 0
    while True:
        rows = connection.execute(statement, {**asked, "after": after, "limit": WRITE}).fetchall()
        found += len(rows)
        if len(rows) < WRITE:
            return found > 0
        after = max(row[0] for row in rows)


def settle(connection: Connection, org_id: UUID, now: datetime, *, worked: Collection[UUID]) -> bool:
    """Store which repositories of the setting have a current count, which rows count, and the figures; True when any of
    it changed. `worked` are the pull requests this pass worked out and stored.

    A repository gets a current count only here, with a current read and every open pull request of it in `worked`, and
    only then its `worked_at` moves. One of which some are missing (`_covered`) keeps the count it has for
    `STALE_SECONDS` after `worked_at`; without a current one it gets none, however young that time is. `counted_at`
    stays where it was while a repository with a current read is behind. The caller holds `held`."""
    present = setting(connection, org_id, now)
    before = connection.execute("SELECT repos FROM hub.core_pull_counted WHERE org_id = %s", (org_id,)).fetchone()
    kept = {repo["id"]: repo for repo in before[0] if repo["id"] is not None} if before is not None else {}
    done = frozenset(worked)
    read = [repo for _name, repo, fresh in present if repo is not None and fresh]
    behind = {repo for repo in read if not _covered(connection, repo, done)}
    since = now - timedelta(seconds=STALE_SECONDS)
    repos: list[dict[str, Any]] = []
    whole: list[UUID] = []
    for name, repo, fresh in present:
        entry = kept.get(_text(repo), {})
        last = entry.get("worked_at")
        if repo is not None and fresh and repo not in behind:
            whole.append(repo)
            current, last = True, now.isoformat()
        else:
            current = fresh and entry.get("current") is True and datetime.fromisoformat(entry["worked_at"]) >= since
        repos.append({"name": name, "id": _text(repo), "current": current, "worked_at": last})
    counted_now = [repo["id"] for repo in repos if repo["current"]]
    moved = [
        _flip(connection, flip, {"org": org_id, "now": now, "repos": of})
        for flip, of in ((OUT, counted_now), (IN, whole))
    ]
    changed = refigure(connection, org_id, now)
    values = {
        "org": org_id,
        "repos": Jsonb(repos),
        "size": len(repos),
        "uncounted": len(repos) - len(counted_now),
        "known": bool(counted_now),
        "at": None if behind else now,
    }
    connection.execute(COUNTED, values)
    return before is None or _said(before[0]) != _said(repos) or any(moved) or changed > 0


def _said(repos: Iterable[Mapping[str, Any]]) -> list[tuple[Any, ...]]:
    """What the reads answer of the entries: `worked_at` moves with every pass and is no news for a page."""
    return [(repo["name"], repo["id"], repo["current"]) for repo in repos]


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
    """Each repository in the setting's order: `name`, `id` of its listed row or None, `current`."""
    size: int
    uncounted: int
    known: bool
    """The hub counts at least one repository, so a figure without a row is a real 0."""
    counted_at: datetime | None

    def named(self, name: str) -> Mapping[str, Any] | None:
        """The repository `name` (`owner/name` in lower case), None when the setting does not name it."""
        return next((repo for repo in self.repos if repo["name"].lower() == name), None)


def counted(connection: Connection, org_id: UUID) -> Counted:
    """The stored state of the setting, that of an empty one without a row. Before the end of the first pass no
    repository of it is counted (`first`); `counted_at` stays null until a pass worked out every pull request."""
    row = connection.execute(
        "SELECT c.repos, c.size, c.uncounted, c.known, c.counted_at FROM hub.core_pull_counted c WHERE c.org_id = %s",
        (org_id,),
    ).fetchone()
    return Counted((), 0, 0, False, None) if row is None else Counted(tuple(row[0]), *row[1:])


def read_figures(connection: Connection, org_id: UUID, scope: Scope, older: str) -> dict[tuple[str, str, str], int]:
    """The stored figures of a scope and an age (`AGES`) by kind, name and key; one that is missing is 0."""
    query: LiteralString = (
        "SELECT f.kind, f.name, f.key, f.value FROM hub.core_pull_figure f WHERE f.org_id = %(org)s AND f.age = %(age)s"
        + scope.where("f")
    )
    rows = connection.execute(query, {"org": org_id, "age": older, **scope.params()}).fetchall()
    return {(kind, name, key): value for kind, name, key, value in rows}
