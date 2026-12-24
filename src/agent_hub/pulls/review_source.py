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
"""

from __future__ import annotations


def row(records: bool, alias: str = "v") -> str:
    """The condition on a row of `hub.core_review` named `alias` that counts while `records_decide` is `records`: of a
    review record while on, of a comment while off (module docstring)."""
    return f"{alias}.record_id IS NOT NULL" if records else f"{alias}.record_id IS NULL"


def held(run: int, records: bool) -> str:
    """Whether run `run` of the review columns of `p` stands on a counted row of exactly the head (module docstring),
    by the index `core_review_number`."""
    return (
        f"(p.review{run}_head_sha = p.head_sha AND EXISTS (SELECT 1 FROM hub.core_review v WHERE v.repo_id = p.repo_id"
        f" AND v.number = p.number AND v.head_sha = p.head_sha AND v.run = {run} AND v.result = p.review{run}_result"
        f" AND {row(records)}))"
    )


def stale(records: bool) -> str:
    """Whether a run of the review columns of `p` with a result at the head rests on the other source (module
    docstring): a column without a result, or of another head, is no such run."""
    runs = (
        f"(p.review{run}_result IS NOT NULL AND p.review{run}_head_sha = p.head_sha AND NOT {held(run, records)})"
        for run in (1, 2)
    )
    return "(" + " OR ".join(runs) + ")"
