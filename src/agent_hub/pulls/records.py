"""The review columns of a core pull request from the review rows the hub keeps (docs/platform/pull-request-records.md,
"The record decides", switch `records_decide`).

`write_reviews` runs in the transaction that stores a review record (`agent_hub.records.store.decide_review`), after the
record's row of `hub.core_review` was written and while that transaction holds the pull request's row. It counts Review
1 and Review 2 of the pull request from the review records of its current head alone (`store.recorded_runs`: one record
per run and head, a Review 2 only of the policy's model, as `store.runs` counts them; the counts over all its review
records), so a return to an earlier head finds that head's records again; the rows of comments the reader parsed
before the switch stay as history and authorize nothing. It derives the computed columns as the
webhook hand-off derives them from a stored row (`handoff.derived`, with the repository's one-review waiver), writes the
review columns and the derived ones in one statement by the key, and - when the review state or the class changed -
one row of `hub.core_pull_change` of the kind `review` or `class` each, as the reader writes them, so every reader of
the pull request's changes learns of it as it learns of a review the reader parsed. The row's cause is `read`: the hub
read the review, from its record instead of from GitHub; the table knows no other cause besides a delivery and a
reconciliation.

Statements: the pull request's row by its key, the repository with its listed branches by the repository's key, the
review rows of the head's records (`store.HEAD_REVIEWS`, unique keys), their counts (`store.RECORD_COUNTS`, one index
range of `core_review_number`), the update by the key, and the
change row; the approval policy's model and, only for a Review 2 of another model, the fallback of
`store.fallback_model` (one statement). Nothing here reads GitHub.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.pulls import derive, handoff, store
from agent_hub.pulls.sync import new_id

PULL = (
    "SELECT org_id, author, state, draft, title, labels, base, head, head_sha, mergeable, mergeable_current, ci,"
    " review1_count, review1_result, review1_head_sha, review1_on_head, review2_count, review2_result,"
    " review2_head_sha, review2_on_head, review2_model, class, merge_ready, counted, release"
    " FROM hub.core_pull WHERE repo_id = %s AND number = %s FOR UPDATE"
)
"""The pull request's row (key `core_pull_repo_id_number_key`), held to the end of the transaction."""
PULL_COLUMNS = (
    "org_id",
    "author",
    "state",
    "draft",
    "title",
    "labels",
    "base",
    "head",
    "head_sha",
    "mergeable",
    "mergeable_current",
    "ci",
    "review1_count",
    "review1_result",
    "review1_head_sha",
    "review1_on_head",
    "review2_count",
    "review2_result",
    "review2_head_sha",
    "review2_on_head",
    "review2_model",
    "class",
    "merge_ready",
    "counted",
    "release",
)
REPO = (
    "SELECT r.full_name, r.alias, r.default_branch, r.one_review_authors, ARRAY(SELECT b.name FROM hub.core_branch b"
    " WHERE b.repo_id = r.id AND b.unlisted_at IS NULL ORDER BY b.name) FROM hub.core_repo r WHERE r.id = %s"
)
"""The repository with its listed branches (primary key of `hub.core_repo`, the branches by the unique index
`core_branch_repo_id_name_key` in its order)."""
WRITE = (
    "UPDATE hub.core_pull SET review1_count = %(review1_count)s, review1_result = %(review1_result)s,"
    " review1_head_sha = %(review1_head_sha)s, review2_count = %(review2_count)s,"
    " review2_result = %(review2_result)s, review2_head_sha = %(review2_head_sha)s,"
    " review2_model = %(review2_model)s, class = %(class)s, counted = %(counted)s, merge_ready = %(merge_ready)s,"
    " release = %(release)s, review1_on_head = %(review1_on_head)s, review2_on_head = %(review2_on_head)s"
    " WHERE repo_id = %(repo)s AND number = %(number)s"
)
"""The review columns and the derived ones (key `core_pull_repo_id_number_key`)."""
CHANGE = (
    "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'read')"
)


def write_reviews(connection: Any, repo_id: UUID, number: int, now: datetime) -> bool:
    """The review columns of the pull request from the review records of its head (module docstring); True when its
    review state or a derived column changed. A pull request or repository the hub does not keep changes nothing."""
    row = connection.execute(PULL, (repo_id, number)).fetchone()
    found = connection.execute(REPO, (repo_id,)).fetchone()
    if row is None or found is None:
        return False
    old = dict(zip(PULL_COLUMNS, row, strict=True))
    full_name, alias, default_branch, authors, branches = found
    repo = store.Repo(
        repo_id,
        old["org_id"],
        full_name,
        alias,
        default_branch,
        None,
        "ok",
        None,
        None,
        tuple(branches),
        None if authors is None else tuple(authors),
    )
    first, second, model = store.recorded_runs(connection, repo, str(old["base"]), number, str(old["head_sha"]))
    facts = derive.Facts(
        state=old["state"],
        draft=old["draft"],
        title=old["title"],
        labels=tuple(old["labels"] or ()),
        base=old["base"],
        head=old["head"],
        head_sha=old["head_sha"],
        mergeable=old["mergeable"],
        mergeable_current=old["mergeable_current"],
        ci=old["ci"],
        review1_result=first.result,
        review1_head_sha=first.head,
        review2_result=second.result,
        review2_head_sha=second.head,
    )
    waiver = handoff.Repo(
        repo_id,
        old["org_id"],
        derive.counting_base(branches, default_branch),
        frozenset(branches),
        None if authors is None else frozenset(login.lower() for login in authors),
    )
    new: dict[str, Any] = {
        "review1_count": first.count,
        "review1_result": first.result,
        "review1_head_sha": first.head,
        "review2_count": second.count,
        "review2_result": second.result,
        "review2_head_sha": second.head,
        "review2_model": model,
        **handoff.derived(facts, waiver, str(old["author"]), old),
    }
    if all(old[name] == value for name, value in new.items()):
        return False
    connection.execute(WRITE, {**new, "repo": repo_id, "number": number})
    before = store.review_text(
        old["review1_result"], old["review1_on_head"], old["review2_result"], old["review2_on_head"]
    )
    after = store.review_text(first.result, new["review1_on_head"], second.result, new["review2_on_head"])
    for kind, was, now_is in (("review", before, after), ("class", old["class"], new["class"])):
        if was != now_is:
            values = (derive.change_value(was), derive.change_value(now_is))
            connection.execute(CHANGE, (new_id(now), old["org_id"], repo_id, number, now, kind, *values))
    return True
