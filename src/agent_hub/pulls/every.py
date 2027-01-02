"""Every open pull request of the repositories of the organization's overview setting (ADR-1516 section 10, the owner's
order of 2026-12-22; the feature `pulls_one_page`): `GET /v1/orgs/{org}/pulls/open-all`, the full list of the one page
"Pull Requests".

The rows are exactly the pull requests `agent_hub.pulls.overview.counts` counts - every open pull request GitHub lists
of a repository of the setting with a current count, drafts, every author and base, with or without a task. The list
selects, sorts and answers what the job `coordinator.next_steps` stored (`agent_hub.pulls.shown`, ADR-1516 section 13,
KONZEPT E-101) and works out nothing:

- GitHub's facts: repository (as the setting names it), number, title, author, draft, base, created and updated time,
  and the time of the newest change the reader saw (`changed_at`: the pull request, a check of its head or one of its
  A38 review comments, `hub.core_pull.changed_at`);
- `state` (`shown.STATES`), `blockers` (`shown.BLOCKERS`), `next` (`shown.NEXT`) and `age`, the largest choice of
  `agent_hub.pulls.age.AGES` it is open for longer than;
- `merge_hold`, the condition of the hub's merge that holds a `waiting` one whose reviews, checks and merge state are
  clean (`agent_hub.evaluation.hold`), else null;
- the responsible task and its responsible person, only for a task in a workgroup the caller reads
  (`overview.READABLE`); a task of another workgroup is named only as there (`task_hidden`), never with its number or
  person;
- `work`, what happens next on it: the kind of its state, the next step, who has it, since when and until when
  (`agent_hub.coordinator.nextstep`, ADR-3368): the full answer for a caller who reads the workgroups it names, else the
  one without them. A step a page that was open during a deployment may not know yet comes as `unknown` with its word
  (`LATER_STEPS`);
- `unknown_reason`, why the hub does not know how the pull request stands at GitHub now (`READING`: never read, the
  newest read failed, or held by GitHub's rate limit), null where it does. It is the stored step of `work`, and every
  reader of the row gets it: it says something of the repository's read, not of a task.

`form` (`FORM`) asks for this answer. A request without it comes from a client from before #4386 - a page that was open
during the deployment - and gets the words that client knows until it is loaded again (`_former`): one state `review`
for `shown.REVIEWS`, no actor `session` or `hub`, and a number for every total, the stored one. Nothing is counted for
it: a set of filters the hub stores no figure for, and one that client does not know (`Filter.present`), is `409
client_outdated`, whose text asks to load the page again. So is a `person` other than `none`, here and in the three
other reads of the page: that client means the person's pull requests of every workgroup the caller reads. The filter
`state=review` of a kept address means both states of `shown.REVIEWS` with either form, with a stored figure of its own.

`total` is the stored figure with exactly the filters of the request, which the hub keeps for a scope, an age and a
kind, alone or with one of `state`, `next`, `repo` and `person=none`; null for any other set of filters, for a `repo`
without a current count and while no repository has a current count, when a page goes on by `more` and `next` alone.
`uncounted` names the repositories of the setting without a current count, whose pull requests no row holds. The filters
are the hub's, checked by the route: `kind`, `repo` and `not_repo` (only, or without, these entries of the setting, up to
`REPOS_MAX` each, any case, else `404 not_found`: a misspelled name never answers a wider list), `state`, `next`, the scope `wg` and `person` (the scopes of `agent_hub.pulls.overview`, with `form=3` a person over every
workgroup the caller reads, `none` or `hidden`), `person=none` (without a responsible task), `age` (`AGES`: open
for longer than a day, a week or 30 days; while the feature `pulls_age_filter` is on instead `PAGE_AGES`, the page's age
filter at the top, ADR-1516 section 11) and the order `sort` (`SORTS`: `newest` and `oldest` by GitHub's creation time,
`changed` by the newest change, `state` by the order of precedence of `state`, then newest first).

A page holds at most `OPEN_ALL_MAX` rows, or the `limit` of the request (1 to `OPEN_ALL_MAX`: the preview of a page
reads 10, contracts/changes/LISTS-OPEN-PULLS.md); `after` is the ID of the last row of the page before (keyset
paging in the chosen order). A page is read as the pull requests stand at that moment, and it starts behind the
place the row `after` has then: where a place can change (`changed`, `state`), a pull request can be on two pages or on
none, and one that enters or leaves the filter between two pages can be on none; a client keeps one row per pull
request.

The rows lie in two tables, those of the core repositories and those of the other repositories of the owners with a
webhook (`shown.SOURCES`). A page takes the first rows of each in the chosen order and then the first of both, so the
order, the paging and the total are the same as over one table (`_statement`).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, LiteralString
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.pulls import age, overview, persons, shown

Connection = psycopg.Connection[Any]
LOG = logging.getLogger(__name__)

OPEN_ALL_MAX = 50
"""The rows of one page."""
REPOS_MAX = 20
"""The repositories the filter `repo` names at once, and `not_repo` as well."""
READING = frozenset({"not_read_yet", "read_failed", "read_throttled"})
"""The steps of `work` that say that the hub does not know the pull request's state now: the reader's reasons of
`agent_hub.coordinator.nextstep.READING`."""
KINDS = (*shown.KINDS, shown.ALL)
AGES = {"day": 24, "week": 24 * 7, "month": 24 * 30}
"""The filter `age` of the list's own filter bar: open for longer than this many hours (while the feature
`pulls_age_filter` is off)."""
PAGE_AGES = age.AGES
"""The filter `age` while the feature `pulls_age_filter` is on (ADR-1516 section 11): the page's age filter at the top,
`24h`, `3d` and `7d` (`agent_hub.pulls.age`), in place of `AGES`; the route takes the one set or the other."""
HOURS = {**AGES, **PAGE_AGES}
"""The bound in hours of every value of either set; both mean open for longer than that since GitHub opened it."""
SORTS = ("newest", "oldest", "changed", "state")
NONE = "none"
"""`person=none`: the open pull requests without a responsible task."""
FORM = "3"
"""`form` of the present client: it knows the present words (module docstring), and a person it names counts over every
workgroup the caller reads (`agent_hub.pulls.persons`, ADR-1516 section 16)."""
FORM_WG = "2"
"""`form` of a client from before section 16: it knows the same words, and a person it names is one of a workgroup."""
FORMS = (FORM_WG, FORM)
UNKNOWN = "unknown"
LATER_STEPS = frozenset(
    {
        "session_asked",
        "review_waits_device",
        "review_refused",
        "parked",
        "session_busy",
        "session_paused",
        "session_updating",
        "session_offline",
        "no_device",
        "heavy_queue",
        "base_red",
        "rounds_pause",
    }
)
"""The steps of `work` added since the page checks the word it gets (`_work`): a page loaded before one of them refuses
the whole list for a word it does not know, but it knows the step `unknown` beside the hub's own word. A new word of
`agent_hub.coordinator.nextstep.STEPS` belongs here too."""
STATES = (*shown.STATES, shown.REVIEW)
"""The filter `state`: each state, and the former one of both `shown.REVIEWS`."""

_ORDERS: Mapping[str, tuple[LiteralString, LiteralString]] = {
    "newest": ("s.created_at DESC, s.pull_id DESC", "(s.created_at, s.pull_id) < (%(a_created)s, %(after)s)"),
    "oldest": ("s.created_at ASC, s.pull_id ASC", "(s.created_at, s.pull_id) > (%(a_created)s, %(after)s)"),
    "changed": ("s.changed_at DESC, s.pull_id DESC", "(s.changed_at, s.pull_id) < (%(a_changed)s, %(after)s)"),
    "state": (
        "s.rank ASC, s.created_at DESC, s.pull_id DESC",
        "(s.rank > %(a_rank)s OR (s.rank = %(a_rank)s AND (s.created_at, s.pull_id) < (%(a_created)s, %(after)s)))",
    ),
}
"""Per order the `ORDER BY` of the page and the keyset condition after the place of the row `after` (`KNOWN`)."""

KNOWN: LiteralString = " UNION ALL ".join(
    "SELECT s.created_at, s.changed_at, s.rank FROM "
    + source.shown
    + " s WHERE s.pull_id = %(after)s AND s.org_id = %(org)s"
    for source in shown.SOURCES
)
"""The place of the row `after` in every order; its ID is in one of the tables."""


@dataclass(frozen=True)
class Filter:
    """The filters and the order of the list (module docstring); every one optional."""

    kind: str = "feature"
    repos: tuple[str, ...] = ()
    """Only these repositories, each `owner/name` in lower case; empty: all."""
    not_repos: tuple[str, ...] = ()
    """None of these repositories, named as in `repos`."""
    state: str | None = None
    actor: str | None = None
    """`next` of the query, one of `shown.NEXT`."""
    no_task: bool = False
    age: str | None = None
    sort: str = "newest"
    after: UUID | None = None
    limit: int | None = None
    """The rows of the page, 1 to `OPEN_ALL_MAX` (the route checks it); None: `OPEN_ALL_MAX`."""
    former: bool = False
    """The answer is for a client that knows the former words only (module docstring)."""

    @property
    def present(self) -> bool:
        """It names a value only a client of the present form knows; so does the query `wg`, which the route checks."""
        return self.kind == shown.ALL or self.state in shown.REVIEWS or self.actor is not None

    def figure(self) -> tuple[str, str] | None:
        """The name and key of the stored figure with exactly these filters, None where the hub keeps none (module
        docstring). The key of `repo` is the ID of the repository, not its name here."""
        chosen = [
            (name, key)
            for name, key in (
                (shown.STATE, self.state),
                (shown.ACTOR, self.actor),
                (shown.REPO, self.repos[0] if self.repos else None),
                (shown.NO_TASK, "" if self.no_task else None),
            )
            if key is not None
        ]
        if len(self.repos) > 1 or self.not_repos:
            return None
        if len(chosen) > 1 or (self.age is not None and self.older() == shown.ALL):
            return None
        return chosen[0] if chosen else (shown.OPEN, "")

    def older(self) -> str:
        """The age of the stored figures (`shown.AGES`) with the bound of `age`, `shown.ALL` without one."""
        return next((name for name, hours in age.AGES.items() if hours == HOURS.get(self.age or "")), shown.ALL)


def _conditions(found: Filter, scope: persons.Scope) -> LiteralString:
    """The condition on the counted rows `s` of either table (`shown.SOURCES`) for the filters that are set."""
    conditions = scope.rows("s")
    if found.kind != shown.ALL:
        conditions += " AND s.release = %(release)s"
    if found.repos:
        conditions += " AND s.repo_id = ANY(%(repos)s::uuid[])"
    if found.not_repos:
        conditions += " AND s.repo_id <> ALL(%(not_repos)s::uuid[])"
    if found.state is not None:
        conditions += " AND s.state = ANY(%(states)s)"
    if found.actor is not None:
        conditions += " AND s.next = %(actor)s"
    if found.no_task:
        conditions += " AND s.task_id IS NULL"
    if found.age is not None:
        conditions += " AND s.age_hours >= %(hours)s"
    return " WHERE s.org_id = %(org)s AND s.counted" + conditions


_SHOWN: LiteralString = (
    "s.pull_id, s.repo_id, s.number, s.release, s.created_at, s.changed_at, s.state, s.rank, s.blockers, s.next,"
    " s.age_hours, s.task_id, s.wg_id, s.person_id, s.wgs, s.work, s.outside, s.merge_hold"
)
"""The stored columns of a row, in one order for both tables."""


def _statement(found: Filter, scope: persons.Scope) -> LiteralString:
    """The one statement of a page (module docstring) for the filters that are set: the first rows of each table by its
    own index, each with GitHub's facts, and of these the first ones of the page."""
    order, keyset = _ORDERS[found.sort]
    conditions = _conditions(found, scope)
    if found.after is not None:
        conditions += " AND " + keyset
    parts: LiteralString = " UNION ALL ".join(
        # GREATEST: a row the hub never read has no time of GitHub yet (`agent_hub.pulls.covered.created`)
        "(SELECT s.*, p.title, p.author, p.base, GREATEST(p.updated_at, p.created_at) AS updated_at FROM (SELECT "
        + _SHOWN
        + " FROM "
        + source.shown
        + " s"
        + conditions
        + " ORDER BY "
        + order
        + " LIMIT %(limit)s) s JOIN "
        + source.pull
        + " p ON p.id = s.pull_id)"
        for source in shown.SOURCES
    )
    return (
        "SELECT s.pull_id, s.repo_id, s.number, s.title, s.author, s.base, s.release, s.created_at, s.updated_at,"
        " s.changed_at, s.state, s.blockers, s.next, s.age_hours, s.task_id, s.wg_id, s.person_id, t.number,"
        " CASE WHEN s.wgs <@ %(readable)s::uuid[] THEN s.work ELSE s.outside END, s.merge_hold, t.state,"
        " s.work->>'step' FROM (SELECT s.* FROM ("
        + parts
        + ") s ORDER BY "
        + order
        + " LIMIT %(limit)s) s LEFT JOIN hub.task t ON t.id = s.task_id ORDER BY "
        + order
    )


def _row(row: Sequence[Any], names: Mapping[str, str], wgs: frozenset[UUID]) -> dict[str, Any]:
    """One row of the answer from the stored values (module docstring)."""
    ident, repo, number, title, author, base, release, created, updated, changed, state, blockers, actor, *rest = row
    hours, task, wg, person, task_number, work, hold, task_state, step = rest
    visible = task is not None and wg in wgs
    name = names[str(repo)]
    return {
        "id": str(ident),
        "repo": name,
        "number": number,
        "url": f"https://github.com/{name}/pull/{number}",
        "title": title,
        "author": author,
        "draft": state == "draft",
        "base": base,
        "release": release,
        "created_at": format_time(created),
        "updated_at": overview.time_of(updated),
        "changed_at": format_time(changed),
        "state": state,
        "blockers": blockers,
        "merge_hold": hold if state == "waiting" else None,  # a hub of the release before writes the state alone
        "unknown_reason": step if step in READING else None,
        "task": _task(task, task_number, task_state) if visible else None,
        "task_hidden": task is not None and not visible,
        "person_id": str(person) if visible else None,
        "next": actor,
        "age": age.name(hours),
        "work": _work(work),
    }


def _task(task: UUID, number: int | None, state: str | None) -> dict[str, Any]:
    """The responsible task; `state` is left out of one whose row is gone, as its number is null then."""
    found = {"id": str(task), "number": number}
    return found if state is None else {**found, "state": state}


def _work(work: Mapping[str, Any] | None) -> Mapping[str, Any] | None:
    """The stored `work` in words every client takes: a step of `LATER_STEPS` as `unknown` with its word in `unknown`,
    which the present client reads as that step again (`web/src/core/repos/openAll.ts`)."""
    if work is None or work["step"] not in LATER_STEPS:
        return work
    return {**work, "step": UNKNOWN, "unknown": work["step"]}


def _former(row: Mapping[str, Any]) -> dict[str, Any]:
    """A row in the words of a client from before #4386 (module docstring): for the actors it does not know the one it
    was told then, the responsible person, or the author where the caller sees none."""
    state, actor = row["state"], row["next"]
    if state in shown.REVIEWS:
        state = shown.REVIEW
    if actor in ("session", "hub"):
        actor = "author" if row["person_id"] is None else "person"
    return {**row, "state": state, "next": actor}


def _total(connection: Connection, org_id: UUID, found: Filter, scope: persons.Scope, repo: str | None) -> int | None:
    """The stored figure with exactly the filters of `found`, None where the hub keeps none (module docstring) or has
    not counted it yet for the workgroups the caller reads (`persons.read`)."""
    figure = found.figure()
    if figure is None:
        return None
    name, key = figure
    figures = persons.read(connection, org_id, scope, found.older())
    if figures is None:
        return None
    return figures.get((found.kind, name, str(repo) if name == shown.REPO else key), 0)


def _entries(counted: shown.Counted, names: Sequence[str]) -> list[Mapping[str, Any]]:
    """The entries of the setting `names` name, `not_found` for a name it does not hold."""
    entries = [counted.named(name) for name in names]
    known = [entry for entry in entries if entry is not None]
    if len(known) < len(entries):
        raise HubError("not_found")
    return known


def open_all(
    connection: Connection, org_id: UUID, user: UUID, found: Filter, scope: persons.Scope = shown.WHOLE
) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/pulls/open-all` (module docstring) for the caller `user` and the pull requests
    of `scope`; `not_found` for a `repo` the setting does not name, `400 request_invalid` for an `after` that is no pull
    request of the organization, `409 client_outdated` for filters the former words cannot answer."""
    if found.former and (found.present or found.figure() is None):
        raise HubError("client_outdated")
    place: Sequence[Any] = (None, None, None)
    if found.after is not None:
        row = connection.execute(KNOWN, {"after": found.after, "org": org_id}).fetchone()
        if row is None:
            raise HubError("request_invalid", detail={"pointers": ["/after"]})
        place = row
    counted = shown.counted(connection, org_id)
    entries = _entries(counted, found.repos)
    left_out = _entries(counted, found.not_repos)
    wgs = overview.readable(connection, org_id, user)
    size = OPEN_ALL_MAX if found.limit is None else found.limit
    params: dict[str, Any] = {
        "org": org_id,
        "release": found.kind == "release",
        "repos": [entry["id"] for entry in entries],
        # one the hub never read has no ID and no row; a null here would leave out every pull request
        "not_repos": [entry["id"] for entry in left_out if entry["id"] is not None],
        "states": list(shown.REVIEWS) if found.state == shown.REVIEW else [found.state],
        "actor": found.actor,
        "hours": None if found.age is None else HOURS[found.age],
        "after": found.after,
        **dict(zip(("a_created", "a_changed", "a_rank"), place, strict=True)),
        "readable": wgs,
        "limit": size + 1,
        **scope.params(),
    }
    rows: list[Any] = []
    total: int | None = None
    if counted.known:
        connection.execute(overview.NO_JIT)
        rows = connection.execute(_statement(found, scope), params, prepare=False).fetchall()
        if all(entry["current"] for entry in entries):  # the pull requests of any other repository are `uncounted`
            total = _total(connection, org_id, found, scope, entries[0]["id"] if entries else None)
    if total is None and found.former:
        total = 0  # as before: nothing of what is asked for is counted, and `uncounted` says so
    names = {one["id"]: one["name"] for one in counted.repos}
    inside = [row for row in rows[:size] if str(row[1]) in names]
    if len(inside) < len(rows[:size]):  # no writer leaves such a row (`shown.held`): an error, but the page answers
        LOG.error("open-all of organization %s left out counted rows of repositories outside its setting", org_id)
    page = [_row(row, names, frozenset(wgs)) for row in inside]
    if found.former:
        page = [_former(row) for row in page]
    more = len(rows) > size
    return {
        "total": total,
        "uncounted": counted.uncounted,
        "pulls": page,
        "more": more,
        "next": str(rows[size - 1][0]) if more else None,
        "counted_at": overview.time_of(counted.counted_at),
    }
