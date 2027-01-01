"""Which rows of `hub.core_review` count for a pull request (docs/platform/pull-request-records.md, "With the record
deciding", switch `records_decide`).

A row of `hub.core_review` has exactly one source: a review comment the reader parsed (`comment_id`) or a review record
(`record_id`, the table's check `num_nonnulls(comment_id, record_id) = 1`). While the switch is on, only the rows of
review records count: the rows of comments parsed before stay as history and authorize nothing. After the way back
(the switch off) only the rows of comments count: the rows of records stay as history and count for nothing. This module
is the one place that condition is written; every reader that decides by the rows takes it from here:

- `row`: the condition on a row of `hub.core_review` named `v`, in the reader's own statement, so no statement is
  added and its plan stays on the index it uses (`core_review_number` on repository, number and time; the condition is
  a filter of the rows of one pull request, a few at most).
- `held`: whether a run of the review columns of `hub.core_pull` named `p` stands on a row of the counted source at
  exactly the head - the column's head is the head and a counted row of that head and run has the column's result.
  The review columns are written from the counted source at each write of the reader (`agent_hub.pulls.store`), but a
  row written before the switch changed keeps the other source's runs until its next write; a reader that decides by
  the columns reads a run through `held`, so the other source authorizes nothing in the meantime.
- `stale`: whether a run of the review columns of `p` rests on the other source (`held` false for a run with a result
  at the head): the reader's reconciliation reads such a pull request again (`agent_hub.pulls.reader._differs`), which
  writes its columns from the counted source, so every reader of the columns reads the right state after it.
- `hidden`, `join`, `join_once` and `SHOWN`: what the pages answer until then (`agent_hub.pulls.read`,
  `agent_hub.pulls.every`, `agent_hub.glance.read`); `join` tests each run once per row. A run of the columns that only
  rows of the other source hold - none of the counted source has its head, run and result - is answered as no review
  (`SHOWN`: no result, no head, not on the head, no count), and the job below holds the merge of a pull request with a
  hidden run, so a page shows the other source's reviews as history (the review comments
  of a pull request), never as its state. The switch comes as the statement's parameter `%(records)s` (`params`), so
  each statement stays one text with its one plan; a repository the hub reads only for the overview (`coordinated`
  false) has no records, and its comments count in both states.

What holds the merge of a pull request whose own row says `merge_ready` is stored in its row before a page asks (KONZEPT
E-101, ADR-1869 section 7), by the job `evaluation.hold` and the trigger of the table (`agent_hub.evaluation.hold`). The
stored `merge_ready` says only that the reviews, the checks and GitHub's merge state of the row are clean; the hub's
merge decision knows every other condition of its merge. So `SHOWN` answers `merge_ready`, its class and `merge_hold`,
the condition that holds the merge, from the columns `shown_merge_ready`, `shown_class` and `merge_hold`, and no request
reads a decision or measures the age of its facts.
"""

from __future__ import annotations

from typing import Any

HOLD_JOB = "evaluation.hold"
"""The job that stores what holds a merge (`agent_hub.evaluation.hold`), wakeable; its name stands here because modules
that job imports wake it."""
FACTS_MAX_AGE_S = 600
"""The age at which the facts of a stored decision count no longer, as the decision itself judges it
(`agent_hub.automerge.hubfacts.MAX_AGE_S`; a test keeps both equal)."""


def row(records: bool, alias: str = "v") -> str:
    """The condition on a row of `hub.core_review` named `alias` that counts while `records_decide` is `records`: of a
    review record while on, of a comment while off (module docstring)."""
    return f"{alias}.record_id IS NOT NULL" if records else f"{alias}.record_id IS NULL"


HEAD_ROWS = "FROM hub.core_review v WHERE v.repo_id = p.repo_id AND v.number = p.number AND v.head_sha = p.head_sha"
"""The review rows `v` of the head of `p`, by the index `core_review_number`."""


def _holds(run: int, records: bool) -> str:
    """Whether the row `v` of the head of `p` (`HEAD_ROWS`) is of the counted source and has the result of run `run`."""
    return f"v.run = {run} AND v.result = p.review{run}_result AND {row(records)}"


def held(run: int, records: bool) -> str:
    """Whether run `run` of the review columns of `p` stands on a counted row of exactly the head (module docstring),
    by the index `core_review_number`."""
    return f"(p.review{run}_head_sha = p.head_sha AND EXISTS (SELECT 1 {HEAD_ROWS} AND {_holds(run, records)}))"


def held_columns(records: bool) -> str:
    """Whether a row of the head (`HEAD_ROWS`) holds each run, as `held1` and `held2` of a statement that aggregates
    those rows once per row of `p`; `stale` reads them."""
    return ", ".join(f"coalesce(bool_or({_holds(run, records)}), false) AS held{run}" for run in (1, 2))


def stale(rows: str) -> str:
    """Whether a run of the review columns of `p` with a result at the head rests on the other source (module
    docstring): a column without a result, or of another head, is no such run. `rows` is the alias of the aggregate
    with `held_columns`: a statement over every pull request of a repository looks its reviews up once each, and never
    as an `EXISTS` per run, for which the planner reads the reviews of every repository into a hash (ADR-1191).
    `at_head` stands in both places, as in `held`: a result without a head of its own is unknown (NULL) either way."""
    runs = []
    for run in (1, 2):
        at_head = f"p.review{run}_head_sha = p.head_sha"
        runs.append(f"(p.review{run}_result IS NOT NULL AND {at_head} AND NOT ({at_head} AND {rows}.held{run}))")
    return "(" + " OR ".join(runs) + ")"


def counted(coordinated: str | None = "r.coordinated") -> str:
    """The condition on a row `v` of the counted source by the statement's parameter `%(records)s` (the switch): a
    review record while on in a coordinated repository (`coordinated`, the expression of the repository's flag; None for
    a statement that reads coordinated repositories only), a comment otherwise (module docstring)."""
    on = "%(records)s::boolean" if coordinated is None else f"(%(records)s::boolean AND coalesce({coordinated}, false))"
    return f"((v.record_id IS NOT NULL) = {on})"


def hidden(run: int, coordinated: str | None = "r.coordinated") -> str:
    """Whether run `run` of the review columns of `p` is held only by rows of the other source (module docstring): no
    counted row of the column's head and run has its result, and a row of the other source has. A run without a result,
    or held by no row at all, is not hidden. Each test is one lookup by the index `core_review_number`, the second only
    when the first finds nothing."""
    match = (
        "FROM hub.core_review v WHERE v.repo_id = p.repo_id AND v.number = p.number"
        f" AND v.head_sha = p.review{run}_head_sha AND v.run = {run} AND v.result = p.review{run}_result"
    )
    source = counted(coordinated)
    return (
        f"(CASE WHEN p.review{run}_result IS NULL THEN false WHEN EXISTS (SELECT 1 {match} AND {source}) THEN false"
        f" ELSE EXISTS (SELECT 1 {match} AND NOT {source}) END)"
    )


def join(coordinated: str | None = "r.coordinated") -> str:
    """The join of a page's statement that tests `hidden` once per row of `p`, as `h.review1_hidden` and
    `h.review2_hidden` (the review columns of `SHOWN` read them); `OFFSET 0` keeps the planner from copying the tests
    into every column that reads them."""
    return (
        f" CROSS JOIN LATERAL (SELECT {hidden(1, coordinated)} AS review1_hidden,"
        f" {hidden(2, coordinated)} AS review2_hidden OFFSET 0) h"
    )


def join_once(coordinated: str | None = "r.coordinated") -> str:
    """`join` with the same tests from one lookup of the pull request's review rows by the index
    `core_review_number`, where `hidden` takes two to four: a run is hidden when it has rows of its column's head and
    result and none of them is of the counted source (`bool_or` is false; without such a row it is unknown, and the run
    is not hidden). For a statement that tests thousands of pull requests (`agent_hub.pulls.read`, ADR-1191)."""
    tests = ", ".join(
        f"(bool_or({counted(coordinated)}) FILTER (WHERE v.run = {run} AND v.head_sha = p.review{run}_head_sha"
        f" AND v.result = p.review{run}_result)) IS FALSE AS review{run}_hidden"
        for run in (1, 2)
    )
    return (
        f" CROSS JOIN LATERAL (SELECT {tests} FROM hub.core_review v"
        " WHERE v.repo_id = p.repo_id AND v.number = p.number OFFSET 0) h"
    )


def _shown() -> dict[str, str]:
    """The expressions a page reads in place of the review columns of `p`, over the tests of `join` or `join_once`, and
    of `merge_ready` and the class, as the background stored them, by the columns' names (module docstring)."""
    found: dict[str, str] = {}
    for run in (1, 2):
        gone = f"h.review{run}_hidden"
        found[f"review{run}_count"] = f"(CASE WHEN {gone} THEN 0 ELSE p.review{run}_count END)"
        found[f"review{run}_result"] = f"(CASE WHEN {gone} THEN NULL ELSE p.review{run}_result END)"
        found[f"review{run}_head_sha"] = f"(CASE WHEN {gone} THEN NULL ELSE p.review{run}_head_sha END)"
        found[f"review{run}_on_head"] = f"(p.review{run}_on_head AND NOT {gone})"
    found["merge_ready"] = "p.shown_merge_ready"
    found["merge_hold"] = "p.merge_hold"
    found["class"] = "p.shown_class"
    return found


SHOWN = _shown()
"""The expressions of `_shown` by the columns' names; a statement that reads one of a review joins `join` or
`join_once`."""


def params(records: bool) -> dict[str, Any]:
    """The statement parameter of `join` and `join_once`: the switch that `counted` reads (`%(records)s`)."""
    return {"records": records}
