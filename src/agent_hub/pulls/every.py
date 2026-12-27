"""Every open pull request of the repositories of the organization's overview setting (ADR-1516 section 10, the owner's
order of 2026-12-22; the feature `pulls_one_page`): `GET /v1/orgs/{org}/pulls/open-all`, the full list of the one page
"Pull Requests".

The rows are exactly the pull requests `agent_hub.pulls.overview.counts` counts - every open pull request GitHub lists
of a repository of the setting whose read is current (`overview.CURRENT`), drafts, every author and base, with or
without a task -, split into the feature pull requests and the release pull requests (`kind`, the stored fact
`release`: the head branch is `develop` or `staging`, `agent_hub.pulls.derive`). Each row holds what the central
synchronizer stored (`hub.core_pull`, ADR-1137, KONZEPT E-93) and what the hub reads from it at request time:

- GitHub's facts: repository (as the setting names it), number, title, author, draft, base, created and updated time,
  and the time of the newest change the reader saw (`changed_at`: the pull request, a check of its head or one of its
  A38 review comments, `hub.core_pull.changed_at`);
- `state`, the first of `STATES` that holds, in this order of precedence: `draft` (GitHub's draft), `conflict`
  (GitHub's merge state `conflict`), `red` (the CI of the head failed), `ready` (the stored `merge_ready`: no draft,
  merge state `clean` and current, CI `success`, Review 1 and Review 2 on the head without defects), `review` (Review 1
  or Review 2 is missing on the head or found defects) and `waiting` (both reviews hold, and the checks of the head or
  GitHub's merge state are not through yet). No author is waived Review 2 here, as no merge waives it (ADR-1153,
  `agent_hub.pulls.derive.reviewed`);
- `blockers`: every stored fact that keeps the pull request from its merge (`BLOCKERS`, in that order), not only the
  first; a `ready` pull request has none but `release` for a release pull request, which the hub never merges
  by itself;
- the responsible task (`agent_hub.pulls.tasks.responsible_join`, ADR-1137 section 6) and its responsible person (the
  task's person, else its owner, an agent read as its user: the rule of `agent_hub.tasks.people.PERSON_SQL`), only for
  a task in a workgroup the caller reads (`overview.READABLE`); a task of another workgroup is named only as there
  (`task_hidden`), never with its number or person;
- `next`, who acts next (`NEXT`): `release` (an agent merges a release pull request into `staging`, only a person one
  into `main`), `merge` (a `ready` pull request: the hub's merge or a person's), `ci` (a `waiting` pull request whose
  checks still run, or whose checks passed and whose merge state GitHub has not computed yet: nobody acts), else
  `person` (the responsible person, `person_id`) or, without a responsible task the caller reads, `author` - also for a
  `waiting` pull request without any check;
- `work`, what happens next on it: the kind of its state, the next step, who has it, since when and until when
  (`agent_hub.coordinator.nextstep`, ADR-3368), read for the rows of the page by statements of their own.

The answer's `total` counts every row of the list with the same filters, in the same statement as the page, so the
figure and the list agree; `uncounted` names the repositories of the setting without a current read, whose pull
requests no row holds (as `overview.counts` names them). The filters are the hub's, checked by the route: `repo`
(an entry of the setting, any case, else `404 not_found`), `state` (`STATES`), `person` (a user: the open pull
requests whose responsible task in a workgroup the caller reads is that person's, by `overview.candidates`; `none`:
those without a responsible task, `tasks.none_where`), `age` (`AGES`: open for longer than a day, a week or 30 days;
while the feature `pulls_age_filter` is on instead `PAGE_AGES`, the page's age filter at the top: longer than 24 hours,
3 days or 7 days, ADR-1516 section 11 - one definition of age, the time since GitHub opened the pull request) and the
order `sort` (`SORTS`: `newest` and `oldest` by GitHub's creation time, `changed` by the newest change,
`state` by the order of precedence of `state`, then newest first). A page holds at most `OPEN_ALL_MAX` rows, or the
`limit` of the request (1 to `OPEN_ALL_MAX`: the preview of a page reads 10, contracts/changes/LISTS-OPEN-PULLS.md);
`after` is the ID of the last row of the page before (keyset paging in the chosen order). `total` counts the whole
list whatever the page holds. A page is read as the pull requests stand at that moment, and it starts behind the place
the row `after` has then: where a place can change (`changed`, `state`), a pull request can be on two pages or on none,
and one that enters or leaves the filter between two pages can be on none; a client keeps one row per pull request.

One statement reads the page and the total over the open pull requests of the setting's current repositories (the
partial index `core_pull_open_number`); the responsible task is joined only to the page's rows. Beside it the request
reads the workgroups the caller reads (`overview.READABLE`), with `person` the person's tasks among them
(`overview.candidates`) and with `after` whether that row is the organization's.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from typing import Any, LiteralString
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.pulls import age, overview, review_source, tasks

Connection = psycopg.Connection[Any]

OPEN_ALL_MAX = 50
"""The rows of one page."""
KINDS = ("feature", "release")
STATES = ("draft", "conflict", "red", "review", "waiting", "ready")
"""The states of a row, in their order of precedence (module docstring); `state` sorts by this order."""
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
"""What keeps a pull request from its merge, from its stored facts (module docstring): a draft, a conflict, a merge
state GitHub has not computed for the current head and base (`merge_state`), the CI of the head (failed, still
running, or no check at all), Review 1 and Review 2 (missing on the head, or with defects), the label or title
"superseded", and a release pull request, which the hub never merges by itself."""
NEXT = ("person", "author", "merge", "ci", "release")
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

_SHOWN = review_source.SHOWN
SHOWN_JOIN: LiteralString = review_source.join()
"""The tests of `review_source.SHOWN` once per row of `p` (`review_source.join`, the parameter `%(records)s`)."""
RANK: LiteralString = (
    "CASE WHEN p.draft THEN 1 WHEN p.mergeable = 'conflict' THEN 2 WHEN p.ci = 'failure' THEN 3 WHEN "
    + _SHOWN["merge_ready"]
    + " THEN 6 WHEN "
    + _SHOWN["review1_on_head"]
    + " AND "
    + _SHOWN["review1_result"]
    + " = 'no_defect' AND "
    + _SHOWN["review2_on_head"]
    + " AND "
    + _SHOWN["review2_result"]
    + " = 'no_defect' THEN 5 ELSE 4 END"
)
"""The position of the state of `p` in `STATES` (1-based), from the stored columns (module
docstring) as a page shows them (`review_source.SHOWN` over `SHOWN_JOIN`): a run held only by rows of the source the
switch `records_decide` does not count is no review, and the stored `merge_ready` with it."""
PERSON: LiteralString = (
    "coalesce((SELECT g.user_id FROM hub.agent g WHERE g.id = coalesce(tt.assignee_id, tt.owner_id)),"
    " coalesce(tt.assignee_id, tt.owner_id))"
)
"""The responsible person of the task `tt`: `agent_hub.tasks.people.PERSON_SQL` over `tt` (a test keeps both equal)."""

_ORDERS: Mapping[str, tuple[LiteralString, LiteralString]] = {
    "newest": ("o.created_at DESC, o.id DESC", "(o.created_at, o.id) < (a.created_at, a.id)"),
    "oldest": ("o.created_at ASC, o.id ASC", "(o.created_at, o.id) > (a.created_at, a.id)"),
    "changed": ("o.changed DESC, o.id DESC", "(o.changed, o.id) < (a.changed, a.id)"),
    "state": (
        "o.rank ASC, o.created_at DESC, o.id DESC",
        "(o.rank > a.rank OR (o.rank = a.rank AND (o.created_at, o.id) < (a.created_at, a.id)))",
    ),
}
"""Per order the `ORDER BY` of the page and the keyset condition after the row `a` (`after`)."""

KNOWN: LiteralString = "SELECT 1 FROM hub.core_pull WHERE id = %s AND org_id = %s"


@dataclass(frozen=True)
class Filter:
    """The filters and the order of the list (module docstring); every one optional."""

    kind: str = "feature"
    repo: str | None = None
    """`owner/name` in lower case."""
    state: str | None = None
    person: UUID | None = None
    no_task: bool = False
    age: str | None = None
    sort: str = "newest"
    after: UUID | None = None
    limit: int | None = None
    """The rows of the page, 1 to `OPEN_ALL_MAX` (the route checks it); None: `OPEN_ALL_MAX`."""


@cache
def _statement(
    *, repo: bool, state: bool, person: bool, no_task: bool, age: bool, sort: str, after: bool
) -> LiteralString:
    """The one statement of the list (module docstring) for the filters that are set."""
    order, keyset = _ORDERS[sort]
    conditions: LiteralString = ""
    if state:
        conditions += " AND " + RANK + " = %(rank)s"
    if age:
        conditions += " AND p.created_at < %(now)s - make_interval(hours => %(hours)s)"
    if person:
        conditions += " AND (p.repo_id, p.number) IN (SELECT m.repo_id, m.number FROM mine m)"
    if no_task:
        conditions += " AND " + tasks.none_where("p")
    entries = overview.ENTRIES.replace("{where}", "AND lower(s.name) = %(name)s" if repo else "")
    mine: LiteralString = ", " + overview.mine_sql() if person else ""
    after_rows: LiteralString = (
        ", a AS (SELECT p.id, p.created_at, coalesce(p.changed_at, p.read_at) AS changed, "
        + RANK
        + " AS rank FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
        + SHOWN_JOIN
        + " WHERE p.id = %(after)s)"
        if after
        else ""
    )
    page_where: LiteralString = (" WHERE " + keyset) if after else ""
    page_from: LiteralString = "open_rows o CROSS JOIN a" if after else "open_rows o"
    return (
        "WITH "
        + entries
        + mine
        + ", open_rows AS MATERIALIZED (SELECT p.id, p.created_at, coalesce(p.changed_at, p.read_at) AS changed, "
        + RANK
        + " AS rank, h.review1_hidden, h.review2_hidden FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
        + SHOWN_JOIN
        + " WHERE p.repo_id IN (SELECT e.repo_id FROM entries e WHERE e.current)"
        " AND p.state = 'open' AND p.release = %(release)s"
        + conditions
        + ")"
        + after_rows
        + ", page AS (SELECT o.id, o.changed, o.rank, o.review1_hidden, o.review2_hidden,"
        " row_number() OVER (ORDER BY "
        + order
        + ") AS position FROM "
        + page_from
        + page_where
        + " ORDER BY "
        + order
        + " LIMIT %(limit)s)"
        " SELECT (SELECT count(*) FROM open_rows), (SELECT count(*) FROM entries e WHERE NOT e.current),"
        " (SELECT count(*) FROM entries),"
        " (SELECT coalesce(jsonb_agg(x.j ORDER BY x.position), '[]'::jsonb) FROM (SELECT o.position,"
        " jsonb_build_object('id', p.id, 'repo', e.name, 'number', p.number, 'title', p.title, 'author', p.author,"
        " 'draft', p.draft, 'base', p.base, 'release', p.release, 'created_at', p.created_at, 'updated_at',"
        " p.updated_at, 'changed_at', o.changed, 'rank', o.rank, 'class', "
        + _SHOWN["class"]
        + ", 'mergeable', p.mergeable, 'mergeable_current', p.mergeable_current, 'ci', p.ci, 'review1_result', "
        + _SHOWN["review1_result"]
        + ", 'review1_on_head', "
        + _SHOWN["review1_on_head"]
        + ", 'review2_result', "
        + _SHOWN["review2_result"]
        + ", 'review2_on_head', "
        + _SHOWN["review2_on_head"]
        + ", 'task_id', t.id, 'task_number', t.number, 'task_wg', tp.wg_id,"
        " 'person', tp.person) AS j"
        " FROM page o JOIN hub.core_pull p ON p.id = o.id"
        " CROSS JOIN LATERAL (SELECT o.review1_hidden, o.review2_hidden) h JOIN entries e ON e.repo_id = p.repo_id"
        + tasks.responsible_join(repo="p.repo_id", number="p.number", title="p.title")
        + " LEFT JOIN LATERAL (SELECT t.id AS rid) rt ON true"
        " LEFT JOIN LATERAL (SELECT tt.wg_id, "
        + PERSON
        + " AS person FROM hub.task tt WHERE tt.id = rt.rid) tp ON true) x)"
    )


def _time(value: str | None) -> str | None:
    """A time as `jsonb_build_object` writes a `timestamptz`, in the format of the API."""
    return None if value is None else format_time(datetime.fromisoformat(value))


def blockers(item: Mapping[str, Any]) -> list[str]:
    """Every stored fact of the row `item` that keeps it from its merge (`BLOCKERS`, module docstring)."""
    found: list[str] = []
    if item["draft"]:
        found.append("draft")
    if item["mergeable"] == "conflict":
        found.append("conflict")
    elif item["mergeable"] is None or not item["mergeable_current"]:
        found.append("merge_state")
    found += {"failure": ["checks_red"], "pending": ["checks_running"], "none": ["checks_none"]}.get(item["ci"], [])
    if not item["ready"]:
        for review in ("review1", "review2"):
            if not item[f"{review}_on_head"] or item[f"{review}_result"] is None:
                found.append(f"{review}_missing")
            elif item[f"{review}_result"] != "no_defect":
                found.append(f"{review}_defects")
    if item["class"] == "superseded":
        found.append("superseded")
    if item["release"]:
        found.append("release")
    return found


def _running(item: Mapping[str, Any]) -> bool:
    """The checks of the head still run, or they passed and only GitHub's merge state for the current head and base is
    not computed yet: nobody acts (module docstring, `next`)."""
    if item["ci"] == "pending":
        return True
    return item["ci"] == "success" and (item["mergeable"] is None or not item["mergeable_current"])


def _next(state: str, release: bool, person: str | None, *, running: bool = False) -> str:
    """Who acts next (`NEXT`, module docstring)."""
    if release:
        return "release"
    if state == "ready":
        return "merge"
    if state == "waiting" and running:
        return "ci"
    return "author" if person is None else "person"


def _row(item: Mapping[str, Any], wgs: frozenset[str]) -> dict[str, Any]:
    """One row of the answer from the values the statement read (module docstring)."""
    state = STATES[int(item["rank"]) - 1]
    visible = item["task_id"] is not None and item["task_wg"] in wgs
    person = item["person"] if visible else None
    return {
        "id": item["id"],
        "repo": item["repo"],
        "number": int(item["number"]),
        "title": item["title"],
        "author": item["author"],
        "draft": item["draft"],
        "base": item["base"],
        "release": item["release"],
        "created_at": _time(item["created_at"]),
        "updated_at": _time(item["updated_at"]),
        "changed_at": _time(item["changed_at"]),
        "state": state,
        "blockers": blockers({**item, "ready": state == "ready"}),
        "task": (
            {"id": item["task_id"], "number": None if item["task_number"] is None else int(item["task_number"])}
            if visible
            else None
        ),
        "task_hidden": item["task_id"] is not None and not visible,
        "person_id": person,
        "next": _next(state, bool(item["release"]), person, running=_running(item)),
    }


def open_all(
    connection: Connection,
    org_id: UUID,
    user: UUID,
    found: Filter,
    *,
    now: datetime,
    records: bool = False,
) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/pulls/open-all` (module docstring) for the caller `user` at the hub's time
    `now`; `not_found` for a `repo` the setting does not name, `400 request_invalid` for an `after` that is no pull
    request of the organization. `records` is the switch `records_decide` (`review_source.params`)."""
    if found.after is not None and connection.execute(KNOWN, (found.after, org_id)).fetchone() is None:
        raise HubError("request_invalid", detail={"pointers": ["/after"]})
    wgs = overview.readable(connection, org_id, user)
    size = OPEN_ALL_MAX if found.limit is None else found.limit
    params: dict[str, Any] = {
        "org": org_id,
        "now": now,
        "stale": overview.STALE_SECONDS,
        "release": found.kind == "release",
        "limit": size + 1,
        "name": found.repo,
        "after": found.after,
        **review_source.params(records),
    }
    if found.state is not None:
        params["rank"] = STATES.index(found.state) + 1
    if found.age is not None:
        params["hours"] = HOURS[found.age]
    if found.person is not None:
        # the person's open pull requests by their stored responsible task (`overview.mine_sql`)
        params["tasks"] = overview.candidates(connection, org_id, found.person, wgs)
    query = _statement(
        repo=found.repo is not None,
        state=found.state is not None,
        person=found.person is not None,
        no_task=found.no_task,
        age=found.age is not None,
        sort=found.sort,
        after=found.after is not None,
    )
    # with a person the read runs without JIT and unprepared, as the person's reads of `overview` do (`overview.NO_JIT`,
    # `overview._prepare`): the planner's estimate of one probe per task of the person passes `jit_above_cost`, and
    # compiling took up to 2 s per request on one core (ADR-1191 V47)
    filtered = found.person is not None
    if filtered:
        connection.execute(overview.NO_JIT)
    row = connection.execute(query, params, prepare=False if filtered else None).fetchone()
    assert row is not None  # an aggregate without GROUP BY answers one row
    total, uncounted, named, items = row
    if found.repo is not None and named == 0:
        raise HubError("not_found")
    readable = frozenset(str(wg) for wg in wgs)
    page = [_row(item, readable) for item in items[:size]]
    from agent_hub.coordinator import nextstep  # noqa: PLC0415 - the coordinator reads the pulls area

    if not filtered:
        connection.execute(overview.NO_JIT)  # the statements of `nextstep` probe per task: never compiled (V47)
    work = nextstep.read(connection, {pull["id"]: pull["state"] == "ready" for pull in page}, readable, now)
    page = [{**pull, "work": work[pull["id"]]} for pull in page]
    more = len(items) > size
    return {
        "total": int(total),
        "uncounted": int(uncounted),
        "pulls": page,
        "more": more,
        "next": page[-1]["id"] if more else None,
    }
