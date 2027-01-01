"""The reads of the core repositories' pull requests (ADR-1137 section 7): each one indexed statement.

The routes (`agent_hub.pulls.routes`) check the right first and then call one of these functions, which runs exactly
one statement over the columns written at write time (class, `counted`, `merge_ready`, `ci`, `mergeable`) and only
formats what it read: the hub answers from no copy in memory, and the client computes no figure (E-58, CONTRIBUTING
"The frontend shows what the database holds"). A pull request counts and shows as `merge_ready`, and has that class,
only while the hub's stored merge decision holds it with nothing; else it is `waiting`, and `merge_hold` names the
condition (`agent_hub.pulls.review_source.held_by`), in every read, count and filter alike.

- `summary`: per listed repository of the organization its facts, its reader state with its details, its listed
  branches with their CI, `blocked` (a red `develop` or `staging`, ADR-1035 section 6: by the hub's verdict on the
  branch, by its CI only while there is none) and the counts of its open pull requests: `open` (the counted ones),
  `draft`, `conflict`, `red`, `merge_ready`, `superseded` among the counted ones by class, `release` (the open release
  pull requests, never counted) and `open_issues`; the totals over the repositories and the number of blocked
  repositories. With a `Choice` (contracts/changes/LISTS-REPOSITORIES.md) the
  repositories are filtered, ordered and cut; the totals stay those of every listed repository. Each branch has the
  stored verdict of the hub in `light`: green or red, since when and why (`agent_hub.pulls.redbranch`, ADR-4679), read
  in a second statement. Each cause there has its `repair`, and a repository its `repair_owner`
  (`agent_hub.redrepair.read`, ADR-4983), one more statement each.
- `pulls`: the pull requests of the listed repositories with every stored field of section 4 and their task, filtered
  (`Filter`), at most `PULLS_MAX` per page, newest repository row and number first; `next` names the last one for the
  next page (`after`); `limit` makes a page shorter, and the first page can count the pull requests of the filter
  (`total`, at most `TOTAL_MAX` + 1) in a second statement, only when it does not hold them all. With `counted_as` it
  lists exactly the open pull requests of one repository that a count of the overview page of a GitHub owner counts
  (`agent_hub.pulls.owner`, ADR-2895).
- `pull`: one pull request of a listed repository, addressed by its `owner/name` and number, with the checks of its
  head, the hub's judgement of its migrations (`MIGRATIONS`) and its A38 review comments; while the switches
  `pull_decision_read` and `e93_agent_db_authority` are both on also its stored decision (`hub.core_pull_decision`,
  ADR-1869 part 1), joined by its key into the same statement.
- `changes`: the change feed of `hub.core_pull_change` of the organization, oldest first by time and ID, at most
  `CHANGES_MAX` per page, after a time (`since`) or after a change (`after`, its exact time and ID).

The task of a pull request (`pulls`, `pull`) is its responsible task of section 6, the rule of
`agent_hub.pulls.tasks.responsible` joined into the route's one statement (`tasks.responsible_join`): the open task of
its newest `created` link, else the newest open task with a link in a working role (a `read`, `commented`, `reviewed`,
`updated` or `merged` link alone never counts), else the closed task of its newest `created` link, else its title's
task; `via` names the rule. The answer carries its ID, number, state, `last_activity_at`, `living` (the task is not
closed and its newest main session has not ended), `via`, `source` and `role`; `null` when no rule names a task, and
only those pass `task=none` (`tasks.none_where`: decided without the rule, over the open pull requests that no link
claims for a task, the index `core_pull_unclaimed`).

Every read is the caller's (ADR-1035 amendment 1, `agent_hub.pulls.ignores`): the pull requests the caller ignores
are left out of the summary's counts (each repository and the answer name how many open ones were left out,
`ignored`), of the list and of the change feed (`ignored=0`, the default); `ignored=1` lists only them (in the list
release or not) and only their changes. Each pull request says whether the caller ignores it (`ignored`). The overview
page of a GitHub owner counts for every member alike, so `counted_as` lists the ignored ones too.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.pulls import overview, owner, review_source, tasks
from agent_hub.pulls.ignores import IGNORED, NOT_IGNORED
from agent_hub.pulls.redbranch.store import Light, lights, shown
from agent_hub.redrepair import read as redrepair

PULLS_MAX = 1000
CHANGES_MAX = 1000
TOTAL_MAX = 1000
"""The count of a filter (`total` of `pulls`) ends at one more, which says "more than": the merged pull requests of a
repository grow for ever, and the row of each one changed since the last vacuum is read to count it, up to 316 ms for
10,000 open ones from a cold disk (ADR-1191, docs/platform/hub-call-inventory/V37.md)."""
ROWS_MAX = 50
"""The most rows a `limit` of `summary` and of `pulls` asks for: a page that loads on by itself reads short pages, and a
count (`total`) goes only with such a page, never with one of `PULLS_MAX` rows (ADR-1191)."""
BLOCKERS_MAX = 64
"""The most blockers a stored decision holds (the CHECK of `hub.core_pull_decision`), so the most a request can ask
for."""
BLOCKED_NAMES = 10
"""The names of blocked repositories an answer with `limit` carries (a list on a page has at most ten entries)."""
CLASSES = ("release", "superseded", "draft", "conflict", "red", "merge_ready", "waiting")
COUNTS = ("open", "draft", "conflict", "red", "merge_ready", "superseded", "release")
COUNTED_AS = ("open", *owner.PULL_STATES)
"""The counts of the overview page of a GitHub owner whose pull requests `counted_as` lists."""
BLOCKING = ("develop", "staging")
"""The branches whose red state makes a repository `blocked` (ADR-1035 section 6): a note for people, no merge waits for
it."""
NO_JIT: LiteralString = overview.NO_JIT
"""Run before the statement of `summary` and of `pulls`, in the route's transaction (`agent_hub.pulls.routes._read`,
`SET LOCAL` ends with it): the planner's estimate of the tests of the review columns (then up to four probes
of `core_review_number` per pull request, over every open one for the summary's `merge_ready` and over a page of
`PULLS_MAX` for the list) passes `jit_above_cost`, and compiling took 44 of the list's 61 ms in the database at 50
repositories of 1,000 open pull requests on one core, which put both reads over 100 ms (ADR-1191; as
`overview.NO_JIT` and `agent_hub.monitoring.capacity._no_jit` found for theirs)."""
PREPARE = False
"""The statement of `summary` and of `pulls` is never prepared (as `agent_hub.scheduler.reach`): PostgreSQL plans it
with its parameters each time, in less than 1 ms, and never keeps a generic plan. Prepared, a connection changed to the
generic plan after some calls: at 50 repositories of 1,000 open pull requests the list with `task=none` then took
17.5 ms where the plan for its parameters takes 5.2 ms (ADR-1191)."""

_SHOWN = review_source.SHOWN
"""The review columns, `merge_ready` and the class as a page answers them (`review_source.SHOWN` over the join
`SHOWN_JOIN`, the parameter `%(records)s` of `review_source.params`)."""
SHOWN_JOIN: LiteralString = review_source.join_once()
"""The tests `PULL_COLUMNS` reads, once per row and from one lookup of its reviews (`review_source.join_once`)."""
COUNTED_JOIN: LiteralString = review_source.join(None)
"""The same tests for a filter of `_filtered` that asks for the class or the state a row answers, whose source names
coordinated repositories only."""
CLASS_WHERE: Mapping[str, LiteralString] = {
    "merge_ready": "p.class = %(class)s AND " + _SHOWN["merge_ready"],
    "waiting": "p.class IN ('waiting', 'merge_ready') AND " + _SHOWN["class"] + " = %(class)s",
}
"""The filter `class` for the two classes a hold moves a pull request between (`review_source.SHOWN`), first by the
stored class, which the index of the list holds, so the tests run over its rows alone; every other class is the stored
one."""
READY_WHERE: Mapping[bool, LiteralString] = {
    True: "p.merge_ready = %(merge_ready)s AND " + _SHOWN["merge_ready"],
    False: _SHOWN["merge_ready"] + " = %(merge_ready)s",
}
"""The filter `merge_ready` as a row answers it."""
PULL_COLUMNS: LiteralString = (
    "p.id, r.full_name, r.alias, p.number, p.title, p.author, p.draft, p.labels, p.state, p.base, p.head, p.head_sha,"
    " p.merged_by, p.created_at, p.updated_at, p.merged_at, p.closed_at, p.review_decision, p.mergeable,"
    " p.mergeable_head_sha, p.mergeable_base_sha, p.mergeable_current, p.mergeable_pending_since, p.ci,"
    " p.ci_counts::text, "
    + ", ".join(_SHOWN[f"review{run}_{name}"] for run in (1, 2) for name in ("count", "result", "head_sha", "on_head"))
    + ", p.comments, p.comment_id, p.comment_author, p.comment_at, "
    + _SHOWN["class"]
    + ", p.counted, "
    + _SHOWN["merge_ready"]
    + ", p.release, p.read_at, p.written_by, p.delivery_seq, "
    + _SHOWN["merge_hold"]
    + ", "
    + tasks.RESPONSIBLE_COLUMNS
)
"""The columns of a pull request with its repository and responsible task (`_pull` reads them in this order).
`ci_counts` comes as its JSON text: a page decodes the texts of all its rows in one `json.loads` (`_ci_counts`)
instead of one decode per row (ADR-1191). A run of the review columns held only by rows of the source the switch
`records_decide` does not count is answered as no review, and `merge_ready` and its class with it (`_SHOWN`); so are
both while the hub's stored decision holds the pull request, and `merge_hold` names the condition
(`review_source.held_by`)."""
PULL_WIDTH = 53
"""The number of `PULL_COLUMNS`: 45 of the pull request, 8 of its task (`tasks.RESPONSIBLE_COLUMNS`)."""
TASKLESS_COLUMNS: LiteralString = PULL_COLUMNS.removesuffix(tasks.RESPONSIBLE_COLUMNS) + ", ".join(["NULL"] * 8)
"""`PULL_COLUMNS` of a page whose filter names only pull requests without a responsible task (`task=none`, `NO_TASK`):
the task is null for each of them, so the page does not look for it once more with `TASK_JOIN` (ADR-1191)."""

TASK_JOIN: LiteralString = tasks.responsible_join(repo="p.repo_id", number="p.number", title="p.title")
"""The responsible task of `p` (`agent_hub.pulls.tasks.responsible_join`, ADR-1137 section 6)."""
NO_TASK: LiteralString = tasks.none_where("p")
"""`task=none`: `p` has no responsible task (`agent_hub.pulls.tasks.none_where`): only the open pull requests that are
not claimed are looked at (index `core_pull_unclaimed`)."""
IN_ORDER: LiteralString = "SET LOCAL enable_bitmapscan = off"
"""Run before the page statement of `pulls` alone (`ANY_ORDER` after it): a bitmap scan brings rows in no order, so for
a page of `PULLS_MAX` the planner read and sorted every matching row of a repository instead of walking the index in the
order of the list to the end of the page (ADR-1191: 3,021 instead of 971 pages of the disk). Choosing the keys first and
then reading their rows needs no setting but reads a second index for each row (1,621 instead of 1,015 pages for the
closed ones)."""
ANY_ORDER: LiteralString = "SET LOCAL enable_bitmapscan TO DEFAULT"
READ_AHEAD: LiteralString = (
    "SELECT set_config('effective_io_concurrency', '64', true), set_config('enable_seqscan', 'off', true)"
)
"""Run before the page and the count of `pulls` of the caller's ignored pull requests in place of `IN_ORDER`, for the
rest of the route's transaction: their up to `ignores.IGNORE_MAX` rows lie scattered over the table, and a bitmap scan
asks the disk for the next 64 of them at once instead of waiting for each (ADR-1191, V37 has the times). Without the
second setting the planner may read the whole table for them while it has no statistics."""

COUNT_COLUMNS: LiteralString = (
    "count(*) FILTER (WHERE p.counted) AS open,"
    " count(*) FILTER (WHERE p.counted AND p.class = 'draft') AS draft,"
    " count(*) FILTER (WHERE p.counted AND p.class = 'conflict') AS conflict,"
    " count(*) FILTER (WHERE p.counted AND p.class = 'red') AS red,"
    " count(*) FILTER (WHERE p.counted AND p.class = 'superseded') AS superseded,"
    " count(*) FILTER (WHERE p.release) AS release"
)
"""The counts of the open pull requests `p` (`COUNTS`) without `merge_ready` (`READY`), over columns the index
`core_pull_open_counts` holds. The summary counts them once over the open pull requests of
the listed repositories (`c`, each repository by its own range of that index: grouped over all of them at once, the
planner may sort every open pull request in a file first, 100 ms at 50,000, ADR-1191) and once over those the caller
ignores (`x`, from the caller's few rows by `core_pull_ignore_user`, each pull request by its key) and answers the
difference: a probe per pull request would cost the summary the 100 ms it had then (ADR-1137 section 7)."""
READY_CLASSES = ("merge_ready", "superseded")
"""The classes of a counted pull request whose stored `merge_ready` can be true (`agent_hub.pulls.derive.derive` writes
both together: `superseded` and `release` come before `merge_ready`, every class between them excludes it, and a
release pull request is not counted)."""
READY: LiteralString = "p.counted AND p.class IN ('" + "', '".join(READY_CLASSES) + "') AND " + _SHOWN["merge_ready"]
"""Whether the summary counts `p` as `merge_ready`, over the tests of `READY_JOIN`: the condition every row answers, so
a pull request the hub holds is none of them. They read the review columns, which no index holds, so the summary counts
these in a read of their own (`m`) over the classes `READY_CLASSES` alone: beside the other counts they made the summary
read all 50,000 rows of the table instead of the index (ADR-1191). The ignored ones (`x`) are counted by the same
condition, so the difference never counts a pull request on one side only."""
READY_JOIN: LiteralString = review_source.join_once(None)
"""The tests `READY` reads; the summary lists coordinated repositories only."""

SUMMARY: LiteralString = (
    "WITH listed AS MATERIALIZED (SELECT r.id, r.full_name, r.alias, r.github_id, r.private, r.default_branch,"
    " r.listed_at, r.read_at, r.read_error, r.open_issues, r.reader, r.reconcile_seconds, r.reader_reset_at"
    " FROM hub.core_repo r WHERE r.org_id = %(org)s AND r.unlisted_at IS NULL AND r.coordinated),"
    " x AS (SELECT p.repo_id, "
    + COUNT_COLUMNS
    + ", count(*) FILTER (WHERE "
    + READY
    + ") AS merge_ready, count(*) AS ignored"
    " FROM hub.core_pull_ignore i JOIN hub.core_pull p ON p.id = i.core_pull_id"
    + READY_JOIN
    + " WHERE i.user_id = %(user)s AND i.removed_at IS NULL AND p.state = 'open' GROUP BY p.repo_id)"
    " SELECT r.id, r.full_name, r.alias, r.github_id, r.private, r.default_branch, r.listed_at, r.read_at,"
    " r.read_error, r.open_issues, r.reader, r.reconcile_seconds, r.reader_reset_at,"
    " c.open - coalesce(x.open, 0), c.draft - coalesce(x.draft, 0), c.conflict - coalesce(x.conflict, 0),"
    " c.red - coalesce(x.red, 0), m.merge_ready - coalesce(x.merge_ready, 0), c.superseded - coalesce(x.superseded, 0),"
    " c.release - coalesce(x.release, 0), b.branches, coalesce(x.ignored, 0)"
    " FROM listed r LEFT JOIN x ON x.repo_id = r.id CROSS JOIN LATERAL (SELECT "
    + COUNT_COLUMNS
    + " FROM hub.core_pull p"
    " WHERE p.repo_id = r.id AND p.state = 'open') c"
    " CROSS JOIN LATERAL (SELECT count(*) AS merge_ready FROM hub.core_pull p"
    + READY_JOIN
    + " WHERE p.repo_id = r.id AND p.state = 'open' AND "
    + READY
    + ") m"
    " CROSS JOIN LATERAL (SELECT coalesce(jsonb_agg(jsonb_build_object('name', b.name, 'head_sha', b.head_sha,"
    " 'ci', b.ci, 'ci_counts', b.ci_counts, 'read_at', b.read_at) ORDER BY b.listed_at, b.name), '[]'::jsonb)"
    " AS branches FROM hub.core_branch b WHERE b.repo_id = r.id AND b.unlisted_at IS NULL) b"
    " ORDER BY r.listed_at, r.id"
)
"""The summary of the core repositories (module docstring): a repository the hub reads only for the overview of
ADR-1516 (`coordinated` false) is no row of it, nor of the list, one pull request or the feed below (each reads
`r.coordinated`); only `agent_hub.pulls.overview.counts` counts its pull requests."""

MIGRATIONS: LiteralString = (
    "(SELECT f.facts ->> 'migrations_shown' FROM hub.core_pull_facts f"
    " WHERE f.repo_id = p.repo_id AND f.number = p.number AND f.head_sha = p.head_sha)"
)
"""What the build of the facts stored to be shown for the migrations of the head
(`agent_hub.automerge.hubfacts.MIGRATIONS_SHOWN`), by the key of the facts; nothing is judged here (KONZEPT E-101).
Null, not judged and never passed: no declared series, no migration, no facts of this head, or facts of a build from
before that field. Anybody who may write to the repository can post a check of that name; no client judges whose it is,
and no foreign one gives a `passed` (ADR-4550)."""
PULL_SELECT: LiteralString = (
    "SELECT "
    + PULL_COLUMNS
    + ", (SELECT coalesce(jsonb_agg(jsonb_build_object('kind', c.kind, 'name', c.name, 'workflow', c.workflow,"
    " 'status', c.status, 'conclusion', c.conclusion, 'github_id', c.github_id, 'started_at', c.started_at,"
    " 'completed_at', c.completed_at, 'updated_at', c.updated_at, 'heavy', false, 'read_at', c.read_at)"
    " ORDER BY c.kind, c.workflow, c.name), '[]'::jsonb)"
    " FROM hub.core_check c WHERE c.repo_id = p.repo_id AND c.head_sha = p.head_sha),"
    " (SELECT coalesce(jsonb_agg(jsonb_build_object('comment_id', v.comment_id, 'run', v.run, 'head_sha', v.head_sha,"
    " 'result', v.result, 'defects', v.defects, 'author', v.author, 'at', v.at, 'read_at', v.read_at)"
    " ORDER BY v.at, v.comment_id), '[]'::jsonb)"
    " FROM hub.core_review v WHERE v.repo_id = p.repo_id AND v.number = p.number AND v.comment_id IS NOT NULL), "
    + IGNORED
    + ", "
    + MIGRATIONS
)
"""`reviews` holds the review comments only (rows with a comment ID): a row with a review record as its source
(`hub.core_review.record_id`, pull request records) is no comment and is served as a record (`head_records`).
`heavy` of a check is false for every one: no heavy suite runs in the CI (ADR-4554), whatever a row from before says;
the answer keeps the field because its contract requires it."""
PULL_FROM: LiteralString = " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id" + SHOWN_JOIN
PULL_WHERE: LiteralString = (
    TASK_JOIN + " WHERE r.org_id = %(org)s AND r.unlisted_at IS NULL AND r.coordinated AND r.full_name = %(name)s"
    " AND p.number = %(number)s"
)
PULL: LiteralString = PULL_SELECT + PULL_FROM + PULL_WHERE

DECISION_COLUMNS: LiteralString = (
    "d.repo_id IS NOT NULL, d.head_sha, d.assessed_sha, d.verdict, d.blockers, d.blockers_total, d.rule_version,"
    " d.assessed_at, d.facts_built_at, d.source_changed_at"
)
"""The stored decision of `p` (`hub.core_pull_decision`, ADR-1869 part 1), in the order `_decision` reads them; the
first says whether a row exists."""
PULL_DECISION: LiteralString = (
    PULL_SELECT
    + ", "
    + DECISION_COLUMNS
    + PULL_FROM
    + " LEFT JOIN hub.core_pull_decision d ON d.repo_id = p.repo_id AND d.number = p.number"
    + PULL_WHERE
)
"""`PULL` with the stored decision while the switches `pull_decision_read` and `e93_agent_db_authority` are both on:
the one row of the pull request's key `(repo_id, number)`, a probe of the primary key of `hub.core_pull_decision`
joined into the same statement (no second statement); with either off, the route runs `PULL` unchanged."""
DECISION_COVERS = "pull_request_rules"
"""What a stored decision covers (`covers`): the pull request's own rules and the hub-wide gates (ADR-1869 section 3),
never the conditions of one merge request; a stored `merge` is no promise that a request would be merged."""

CHANGE_IGNORED: LiteralString = (
    "EXISTS (SELECT 1 FROM hub.core_pull p WHERE p.repo_id = c.repo_id AND p.number = c.number AND " + IGNORED + ")"
)
"""Whether the caller ignores the pull request of change `c` (its row by the unique `(repo_id, number)`)."""

CHANGE_COLUMNS: LiteralString = (
    "c.id, r.full_name, r.alias, c.number, c.at, c.kind, c.from_value, c.to_value, c.cause, c.delivery_seq"
)

CHANGES: LiteralString = (
    "SELECT " + CHANGE_COLUMNS + " FROM hub.core_pull_change c JOIN hub.core_repo r ON r.id = c.repo_id"
    " AND r.coordinated WHERE c.org_id = %(org)s AND NOT "
    + CHANGE_IGNORED
    + " AND {cursor} ORDER BY c.at, c.id LIMIT %(limit)s"
)
"""The feed without the caller's ignored pull requests (`ignored=0`): the index `(at, id)` in the feed's order, each
change probed against the caller's rows; a page reads its rows and the caller's ignored changes between them."""

IGNORED_CHANGES: LiteralString = (
    "SELECT " + CHANGE_COLUMNS + " FROM hub.core_pull_ignore i JOIN hub.core_pull p ON p.id = i.core_pull_id"
    " CROSS JOIN LATERAL (SELECT c.* FROM hub.core_pull_change c WHERE c.repo_id = p.repo_id AND c.number = p.number"
    " AND c.org_id = %(org)s AND {cursor} ORDER BY c.at, c.id LIMIT %(limit)s) c"
    " JOIN hub.core_repo r ON r.id = c.repo_id AND r.coordinated"
    " WHERE i.org_id = %(org)s AND i.user_id = %(user)s AND i.removed_at IS NULL ORDER BY c.at, c.id LIMIT %(limit)s"
)
"""The feed of only the caller's ignored pull requests (`ignored=1`): from the caller's at most `IGNORE_MAX` rows, per
pull request at most a page of its changes by the index `core_pull_change_pull` `(repo_id, number, at, id)`, merged in
the feed's order - never a walk over the organization's changes."""
CHANGE_CURSORS: Mapping[str, LiteralString] = {
    "none": "true",
    "since": "c.at > %(since)s",
    "after": "(c.at, c.id) > (SELECT a.at, a.id FROM hub.core_pull_change a WHERE a.id = %(after)s)",
}


@dataclass(frozen=True)
class Filter:
    """The filters of `pulls` (03-api.md section 4.20); every one optional. `state` is `open` by default. The release
    pull requests are listed only when asked for (ADR-1035 section 6): with `release=1`, or with `class=release`;
    `release=0` leaves them out also then. `ignored` lists only the pull requests the caller ignores, release or not
    unless `release` or `class` says otherwise; without it they are left out. `counted_as` (`COUNTED_AS`) takes the
    place of `state`, `release` and `ignored` (the route refuses them together) and needs `repo`: its state is read
    from each open pull request, so it is asked of one repository only."""

    repo: str | None = None
    """`owner/name` in lower case, or an alias."""
    state: str = "open"
    pull_class: str | None = None
    mergeable: str | None = None
    merge_ready: bool | None = None
    release: bool | None = None
    author: str | None = None
    no_task: bool = False
    ignored: bool = False
    counted_as: str | None = None
    after: UUID | None = None


IGNORED_ONLY: LiteralString = (
    " FROM (SELECT ARRAY(SELECT i.core_pull_id FROM hub.core_pull_ignore i WHERE i.org_id = %(org)s"
    " AND i.user_id = %(user)s AND i.removed_at IS NULL) AS ids OFFSET 0) r"
)
"""The source of a filter of only the pull requests the caller ignores in this organization: their IDs as one array
(`_filtered`), at most `ignores.IGNORE_MAX` of them, however many the caller ignores in others."""
IGNORED_PULL: LiteralString = "(SELECT p.* FROM hub.core_pull p WHERE p.id = ANY(r.ids) OFFSET 0) p"
"""Their rows, found by the IDs alone and read ahead (`READ_AHEAD`): with the state asked for beside the IDs the planner
may read every open pull request instead (ADR-1191)."""

SHOWS = ("blocked", "superseded")
EVIDENCE = ("all",)
SORTED = ("open", "merge_ready", "red", "conflict", "draft", "open_issues")
SORTS = tuple(f"{name}_{way}" for name in ("name", *SORTED) for way in ("asc", "desc"))
_DIGITS = re.compile(r"([0-9]+)")


@dataclass(frozen=True)
class Choice:
    """The repositories `summary` answers (contracts/changes/LISTS-REPOSITORIES.md), every field optional. `show`:
    only the blocked ones (a red `develop` or `staging`) or only those with superseded pull requests; `repo`: only
    this one (`owner/name` in lower case, or an alias); `sort`: one of `SORTS`, without it the order they were listed
    in; `limit`: at most so many, with `repos_total`, `reader` and `blocked_repos` in the answer; `evidence`: the
    verdict on a red branch with every stored check, row and pull request instead of the first ones of each
    (`redbranch.store.shown`)."""

    show: str | None = None
    repo: str | None = None
    sort: str | None = None
    limit: int | None = None
    evidence: bool = False


def _label(repo: Mapping[str, Any]) -> str:
    """The name a repository is shown by: its `owner/name`, or the alias while it is not mapped."""
    return str(repo["repo"] or repo["alias"] or "")


def _name_key(repo: Mapping[str, Any]) -> list[tuple[int, int, str]]:
    """The order by name with the numbers in it read as numbers (`repo-2` before `repo-10`)."""
    parts = _DIGITS.split(_label(repo).lower())
    return [(0, int(part), "") if part.isdigit() else (1, 0, part) for part in parts if part]


def _chosen(repos: Sequence[dict[str, Any]], choice: Choice) -> list[dict[str, Any]]:
    """The repositories of `choice` in its order, not yet cut. Equal ones keep the order they were listed in, and a
    repository without the figure (`open_issues` never read) stands last in both directions."""
    found = [
        repo
        for repo in repos
        if (choice.show != "blocked" or repo["blocked"])
        and (choice.show != "superseded" or repo["counts"]["superseded"] > 0)
        and (choice.repo is None or choice.repo in (repo["repo"], repo["alias"]))
    ]
    if choice.sort is None:
        return found
    name, way = choice.sort.rsplit("_", 1)
    if name == "name":
        return sorted(found, key=_name_key, reverse=way == "desc")
    known = [repo for repo in found if repo["counts"][name] is not None]
    known.sort(key=lambda repo: int(repo["counts"][name]), reverse=way == "desc")
    return known + [repo for repo in found if repo["counts"][name] is None]


def _time(value: datetime | None) -> str | None:
    return None if value is None else format_time(value)


def _json_time(value: str | None) -> str | None:
    """A time as `jsonb_build_object` writes a `timestamptz`, in the format of the API."""
    return None if value is None else format_time(datetime.fromisoformat(value))


def _task(row: Sequence[Any]) -> dict[str, Any] | None:
    """The responsible task as the routes answer it (03-api.md section 4.20): the fields ADR-1137 section 6 names."""
    found = tasks.answer(row)
    if found is None:
        return None
    return {
        "id": found["task_id"],
        **{name: found[name] for name in ("number", "state", "last_activity_at", "living", "via", "source", "role")},
    }


def _review(count: int, result: str | None, head_sha: str | None, on_head: bool) -> dict[str, Any]:
    return {"count": int(count), "result": result, "head_sha": head_sha, "on_head": on_head}


def _ci_counts(rows: Sequence[Sequence[Any]]) -> list[Any]:
    """The `ci_counts` of each row of `PULL_COLUMNS`, decoded from their JSON texts in one `json.loads` (`null` for a
    row without them)."""
    return list(json.loads("[" + ",".join("null" if row[24] is None else row[24] for row in rows) + "]"))


def _pull(row: Sequence[Any], ci_counts: Any) -> dict[str, Any]:
    """One pull request of `PULL_COLUMNS` (its first `PULL_WIDTH` values) with its decoded `ci_counts`."""
    mergeable_for = None if row[19] is None else {"head_sha": row[19], "base_sha": row[20]}
    comment = None if row[34] is None else {"id": int(row[34]), "author": row[35], "at": _time(row[36])}
    return {
        "id": str(row[0]),
        "repo": row[1],
        "alias": row[2],
        "number": int(row[3]),
        "title": row[4],
        "author": row[5],
        "draft": row[6],
        "labels": list(row[7]),
        "state": row[8],
        "base": row[9],
        "head": row[10],
        "head_sha": row[11],
        "merged_by": row[12],
        "created_at": _time(row[13]),
        "updated_at": _time(row[14]),
        "merged_at": _time(row[15]),
        "closed_at": _time(row[16]),
        "review_decision": row[17],
        "mergeable": row[18],
        "mergeable_for": mergeable_for,
        "mergeable_current": row[21],
        "mergeable_pending_since": _time(row[22]),
        "ci": row[23],
        "ci_counts": ci_counts,
        "review1": _review(row[25], row[26], row[27], row[28]),
        "review2": _review(row[29], row[30], row[31], row[32]),
        "comments": int(row[33]),
        "comment": comment,
        "class": row[37],
        "counted": row[38],
        "merge_ready": row[39],
        "merge_hold": row[44],
        "release": row[40],
        "read_at": _time(row[41]),
        "written_by": row[42],
        "delivery_seq": None if row[43] is None else int(row[43]),
        "task": _task(row[45:PULL_WIDTH]),
    }


def _branch(
    item: Mapping[str, Any], light: Light | None, repairs: Mapping[UUID, Any], *, evidence: bool = False
) -> dict[str, Any]:
    """A branch of the summary; `light` is the hub's last verdict on it, null until there is one (ADR-4679), each of its
    causes with its repair (ADR-4983)."""
    verdict = None if light is None else shown(light, repairs, whole=evidence)
    return {**item, "read_at": _json_time(item["read_at"]), "light": verdict}


def _red(branch: Mapping[str, Any]) -> bool:
    """Whether a branch of the summary is red: by the hub's verdict, by its CI only while there is none."""
    light = branch["light"]
    return bool(branch["ci"] == "failure" if light is None else light["state"] == "red")


def summary(
    connection: Any, org: UUID, user: UUID, *, now: datetime, records: bool = False, choice: Choice | None = None
) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/pulls/summary` (module docstring): the counts of `user` at `now`, without what `user`
    ignores; `records` is the switch `records_decide` (`review_source.params`). `choice` picks the repositories out of
    the rows the statement reads anyway: the totals need every one of them."""
    connection.execute(NO_JIT)
    params = {"org": org, "user": user, **review_source.params(records, now)}
    rows = connection.execute(SUMMARY, params, prepare=PREPARE).fetchall()
    verdicts = {(light.repo_id, light.branch): light for light in lights(connection, org)}
    repairs, repairers = redrepair.repairs(connection, org), redrepair.owners(connection, org)
    evidence = choice is not None and choice.evidence
    repos: list[dict[str, Any]] = []
    totals = dict.fromkeys((*COUNTS, "open_issues"), 0)
    for row in rows:
        branches = [_branch(item, verdicts.get((row[0], item["name"])), repairs, evidence=evidence) for item in row[20]]
        counts: dict[str, Any] = {name: int(value) for name, value in zip(COUNTS, row[13:20], strict=True)}
        counts["open_issues"] = row[9]
        for name, value in counts.items():
            totals[name] += value or 0
        repos.append(
            {
                "id": str(row[0]),
                "repo": row[1],
                "alias": row[2],
                "github_id": row[3],
                "private": row[4],
                "default_branch": row[5],
                "listed_at": _time(row[6]),
                "read_at": _time(row[7]),
                "read_error": row[8],
                "reader": {"state": row[10], "reconcile_seconds": row[11], "reset_at": _time(row[12])},
                "branches": branches,
                "blocked": any(item["name"] in BLOCKING and _red(item) for item in branches),
                "counts": counts,
                "ignored": int(row[21]),
                "repair_owner": repairers.get(row[0]),
            }
        )
    blocked = [repo for repo in repos if repo["blocked"]]
    answer: dict[str, Any] = {
        "repos": repos,
        "totals": totals,
        "blocked": len(blocked),
        "ignored": sum(repo["ignored"] for repo in repos),
    }
    if choice is None:
        return answer
    found = _chosen(repos, choice)
    if choice.limit is None:
        return {**answer, "repos": found}
    return {
        **answer,
        "repos": found[: choice.limit],
        "repos_total": len(found),
        # what the notes above the list say about every repository, not only about the rows answered
        "reader": next((repo["reader"] for repo in repos if repo["reader"]["state"] != "ok"), None),
        "blocked_repos": [_label(repo) for repo in blocked[:BLOCKED_NAMES]],
    }


KNOWN_PULL: LiteralString = "SELECT 1 FROM hub.core_pull WHERE id = %s AND org_id = %s"
KNOWN_CHANGE: LiteralString = "SELECT 1 FROM hub.core_pull_change WHERE id = %s AND org_id = %s"


def _after(connection: Any, query: LiteralString, org: UUID, after: UUID | None) -> None:
    """An `after` that names no row of the organization is `400 request_invalid` with its pointer: a page after
    nothing is no page (a second statement, only for a request that pages on)."""
    if after is not None and connection.execute(query, (after, org)).fetchone() is None:
        raise HubError("request_invalid", detail={"pointers": ["/after"]})


def _release(found: Filter) -> bool | None:
    """Whether the list holds only the release pull requests (True) or none of them (False); None: both, for the
    ignored ones without `release` or `class` (`Filter`). The overview page counts none of them, whatever `class`."""
    if found.counted_as is not None:
        return False
    if found.release is not None:
        return found.release
    if found.pull_class is None and found.ignored:
        return None
    return found.pull_class == "release"


def _filtered(
    org: UUID, user: UUID, found: Filter, records: bool, now: datetime
) -> tuple[LiteralString, LiteralString, dict[str, Any]]:
    """The pull requests of a filter: a source `r`, its pull requests `p` with their condition and the parameters. The
    source is the repositories (`OFFSET 0`), and the pull requests of each are read by its own range of an index
    (`LATERAL`): joined freely, the planner may walk the pull requests of every repository of every organization until
    it meets the wanted ones (ADR-1191: 91,000 rows for a page of 10 merged ones). Those indexes hold every filtered
    column, so a filter with few or no matches reads no row of the others (migrations
    `20261226162500_core_pull_ended_list` and `20261226185500_core_pull_open_list`). A statement of it is never
    prepared (`prepare=False`): a plan for any value cannot prove the condition of these partial indexes. With
    `ignored` the source is the IDs of the caller's ignored ones, few by their quota (`ignores.IGNORE_MAX`), and only
    their rows are read. The filters `class` and `merge_ready` select what a row answers at `now` (`CLASS_WHERE`,
    `READY_WHERE`), so the list of the pull requests ready to merge holds none the hub holds."""
    repos: LiteralString = (
        "SELECT r.id FROM hub.core_repo r WHERE r.org_id = %(org)s AND r.unlisted_at IS NULL AND r.coordinated"
    )
    clauses: list[LiteralString] = ["p.state = %(state)s"]
    params: dict[str, Any] = {"org": org, "user": user, "state": found.state, **review_source.params(records, now)}
    shown = found.pull_class in CLASS_WHERE or found.merge_ready is not None
    optional: tuple[tuple[LiteralString, str, object], ...] = (
        ("p.release = %(release)s", "release", _release(found)),
        (CLASS_WHERE.get(found.pull_class or "", "p.class = %(class)s"), "class", found.pull_class),
        ("p.mergeable = %(mergeable)s", "mergeable", found.mergeable),
        (READY_WHERE[found.merge_ready is True], "merge_ready", found.merge_ready),
        ("p.author = %(author)s", "author", found.author),
        (
            "(p.repo_id, p.number) < (SELECT a.repo_id, a.number FROM hub.core_pull a WHERE a.id = %(after)s)",
            "after",
            found.after,
        ),
    )
    for clause, name, value in optional:
        if value is not None:
            clauses.append(clause)
            params[name] = value
    if found.repo is not None:
        repos += " AND (r.full_name = %(repo)s OR r.alias = %(repo)s)"
        params["repo"] = found.repo
    if found.after is not None:
        # the list goes on in the repository of `after` and those below it: the ones above hold no row of a later page
        repos += " AND r.id <= (SELECT a.repo_id FROM hub.core_pull a WHERE a.id = %(after)s)"
    if found.no_task:
        clauses.append(NO_TASK)
    if found.ignored:
        source = IGNORED_ONLY
        pulls_of: LiteralString = IGNORED_PULL
        clauses.append("p.repo_id IN (" + repos + ")")
    else:
        source = " FROM (" + repos + " ORDER BY r.id DESC OFFSET 0) r"
        pulls_of = "hub.core_pull p"
        clauses.append("p.repo_id = r.id")
        if found.counted_as is None:
            clauses.append(NOT_IGNORED)
        elif found.counted_as != "open":
            # the state a pull request counts as reads the tests of the join, here over the open ones of one repository
            shown = True
            clauses.append(owner.PULL_STATE + " = %(counted_as)s")
            params["counted_as"] = found.counted_as
    if shown:
        pulls_of += COUNTED_JOIN
    return source, pulls_of + " WHERE " + " AND ".join(clauses), params


def _total(connection: Any, org: UUID, user: UUID, found: Filter, *, records: bool, now: datetime) -> int:
    """The pull requests of the filter, at most `TOTAL_MAX` + 1 (`total`). The pull requests of a repository are counted
    in no order on purpose: they come from its range of an index either way, and with one the planner sorted all of
    them first (measured with 90,000 in one repository: 39 instead of 5 ms)."""
    source, matching, params = _filtered(org, user, replace(found, after=None), records, now)
    pulls_of: LiteralString = " CROSS JOIN LATERAL (SELECT 1 FROM " + matching + " OFFSET 0) p"
    query: LiteralString = "SELECT count(*) FROM (SELECT 1" + source + pulls_of + " LIMIT %(most)s) c"
    row = connection.execute(query, {**params, "most": TOTAL_MAX + 1}, prepare=False).fetchone()
    return int(row[0])


def pulls(
    connection: Any,
    org: UUID,
    user: UUID,
    found: Filter,
    *,
    now: datetime,
    records: bool = False,
    limit: int = PULLS_MAX,
    total: bool = False,
) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/pulls` (module docstring): the list of `user` at `now`; `records` is the switch
    `records_decide` (`review_source.params`). The filters `class` and `merge_ready` select what the rows answer. A page
    holds at most `limit` pull requests; with `total` the first page also says how many the filter has (a later page
    never)."""
    _after(connection, KNOWN_PULL, org, found.after)
    source, matching, filtered = _filtered(org, user, found, records, now)
    params = {**filtered, "limit": limit + 1}
    # the page first, the responsible task only of its rows: joined over the filter, the planner may find the task of
    # every pull request of the organization before it filters (`ignored=1`: 50,000 for 500, ADR-1137 section 7).
    query: LiteralString = (
        "SELECT "
        + (TASKLESS_COLUMNS if found.no_task else PULL_COLUMNS)
        + ("" if found.counted_as is None else ", " + IGNORED)
        + " FROM (SELECT p.*"
        + source
        + " CROSS JOIN LATERAL (SELECT p.* FROM "
        + matching
        + " ORDER BY p.repo_id DESC, p.number DESC LIMIT %(limit)s) p"
        # by the source's own order where it has one, so the read ends with the repository that fills the page
        + (" ORDER BY p.repo_id DESC" if found.ignored else " ORDER BY r.id DESC")
        + ", p.number DESC LIMIT %(limit)s) p JOIN hub.core_repo r ON r.id = p.repo_id"
        + SHOWN_JOIN
        + ("" if found.no_task else TASK_JOIN)
        + " ORDER BY p.repo_id DESC, p.number DESC"
    )
    connection.execute(NO_JIT)
    connection.execute(READ_AHEAD if found.ignored else IN_ORDER)
    rows = connection.execute(query, params, prepare=PREPARE).fetchall()
    if not found.ignored:
        connection.execute(ANY_ORDER)
    page = rows[:limit]
    items = [
        {**_pull(row, counts), "ignored": found.ignored if found.counted_as is None else row[PULL_WIDTH]}
        for row, counts in zip(page, _ci_counts(page), strict=True)
    ]
    more = len(rows) > limit
    answer: dict[str, Any] = {"pulls": items, "more": more, "next": items[-1]["id"] if more else None}
    if total and found.after is None:
        answer["total"] = _total(connection, org, user, found, records=records, now=now) if more else len(items)
    return answer


def _decision(row: Sequence[Any], head_sha: str, first: int | None) -> dict[str, Any] | None:
    """The stored decision of `DECISION_COLUMNS` as the route answers it, null without a row. `on_head` says only
    that the stored head is the head the same answer names, so a decision of an older head is never shown as one of
    this head; it says nothing about how fresh the decision is: `evaluation.decide` assesses at most 100 open pull
    requests per pass of 60 s, so a complete cycle can take several passes, and `assessed_at` gives the time of the
    assessment. With `first` it holds only so many blockers and says how many are stored (`blockers_total`, kept by a
    trigger: KONZEPT E-101, migration `20261229125830_decision_blockers_total`)."""
    found, decided_sha, assessed_sha, verdict, blockers, total, rule_version, assessed_at, built_at, changed_at = row
    if not found:
        return None
    return {
        "head_sha": decided_sha,
        "assessed_sha": assessed_sha,
        "verdict": verdict,
        "blockers": list(blockers[:first]),
        **({} if first is None else {"blockers_total": total}),
        "rule_version": rule_version,
        "assessed_at": _time(assessed_at),
        "facts_built_at": _time(built_at),
        "source_changed_at": _time(changed_at),
        "on_head": decided_sha == head_sha,
        "covers": DECISION_COVERS,
    }


def pull(
    connection: Any,
    org: UUID,
    user: UUID,
    full_name: str,
    number: int,
    *,
    now: datetime,
    decision: bool = False,
    records: bool = False,
    blockers: int | None = None,
) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}` (module docstring); `not_found` for an unknown one. It answers
    also a pull request `user` ignores, and says so (`ignored`). With `decision` (the switches `pull_decision_read` and
    `e93_agent_db_authority` both on) the same one statement also reads the stored decision by its key and the answer
    carries it (`decision`), with `blockers` only its first ones. `records` is the switch `records_decide`
    (`review_source.params`)."""
    query = PULL_DECISION if decision else PULL
    params = {"org": org, "user": user, "name": full_name, "number": number, **review_source.params(records, now)}
    row = connection.execute(query, params).fetchone()
    if row is None:
        raise HubError("not_found")
    item = _pull(row, _ci_counts([row])[0])
    item["ignored"], item["migrations"] = row[PULL_WIDTH + 2 : PULL_WIDTH + 4]
    item["checks"] = [
        {
            **check,
            **{name: _json_time(check[name]) for name in ("started_at", "completed_at", "updated_at", "read_at")},
        }
        for check in row[PULL_WIDTH]
    ]
    item["reviews"] = [
        {**review, **{name: _json_time(review[name]) for name in ("at", "read_at")}} for review in row[PULL_WIDTH + 1]
    ]
    if decision:
        item["decision"] = _decision(row[PULL_WIDTH + 4 :], item["head_sha"], blockers)
    return item


def changes(
    connection: Any,
    org: UUID,
    user: UUID,
    *,
    since: datetime | None = None,
    after: UUID | None = None,
    ignored: bool = False,
) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/pulls/changes` (module docstring); `since` and `after` exclude each other (the route). The
    changes of every repository of the organization, also of one no longer listed (its rows stay, E-66), without those
    of the pull requests `user` ignores (`ignored`: only those), filtered in the statement, so a page, `more` and
    `next` count only what `user` gets."""
    _after(connection, KNOWN_CHANGE, org, after)
    cursor = "after" if after is not None else "since" if since is not None else "none"
    query = (IGNORED_CHANGES if ignored else CHANGES).format(cursor=CHANGE_CURSORS[cursor])
    params = {"org": org, "user": user, "since": since, "after": after, "limit": CHANGES_MAX + 1}
    rows = connection.execute(query, params).fetchall()
    items = [
        {
            "id": str(change_id),
            "repo": full_name,
            "alias": alias,
            "number": int(number),
            "at": format_time(at),
            "kind": kind,
            "from": old,
            "to": new,
            "cause": cause,
            "delivery_seq": None if seq is None else int(seq),
        }
        for change_id, full_name, alias, number, at, kind, old, new, cause, seq in rows[:CHANGES_MAX]
    ]
    more = len(rows) > CHANGES_MAX
    return {"changes": items, "more": more, "next": items[-1]["id"] if more else None}
