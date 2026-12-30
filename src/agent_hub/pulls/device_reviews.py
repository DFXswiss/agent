"""`GET /v1/device/core-reviews/{owner}/{name}/{head}?number=<n>`: the review facts of one head of a pull request of a
core repository as the hub counts them, the one read of every place of a device that waits for Review 1 or Review 2
(docs/platform/pull-request-records.md, "What follows a record instead of a comment", switch `records_decide`).

While the switch `records_decide` is on, the review facts of a pull request of a listed coordinated core repository
come from its review records only (`agent_hub.records.store.decide_review`), and a comment without a record counts for
nothing. A device that waits for a review - the hold of the full suite, the facts of the label `ci`, the merge
pre-check, the obligation after a merge, the approval gate and the CI controller - then reads the review facts here
instead of the comments. The hub decides; the device applies the answer (KONZEPT E-76):

- `{records: false, reason}`: the comments decide for the repository, as before - `switch` while `records_decide` is
  off (nothing is read), `not_core` for a device of no workgroup of the core organization (`AGENT_HUB_CORE_REPOS_ORG`,
  as `GET /v1/device/core-repos`), for a repository that is no listed coordinated core repository of that
  organization, among them one the hub reads only for the overview (ADR-1516).
- `{records: true, head_sha, pull, review1, review2}`: the records decide. `pull` is null when the hub keeps no pull
  request to answer for: with `number`, that pull request; without it, the one pull request of the repository whose
  current head is `head_sha` (none, or two that share the head: null). Else `pull` names its number and its current
  head, and `review1` and `review2` are the review of that run of `head_sha` as the hub counts it - the row of
  `hub.core_review` the review record of the head wrote (`agent_hub.pulls.store.HEAD_REVIEWS`, the rows the review
  columns of `hub.core_pull` are counted from; a row of a comment has no record and is never read) - or null without
  one. A run names `at` (the time of the record), `defects` (its merge blockers, `decide_review`), `model` (the model
  of a Review 2 whose lanes name one alike, else null), `counts` (the hub counts it for its run: always for Review 1; a
  Review 2 only of the model the approval policy decides for the base, or of the base's fallback model of a task that
  fell back, `store.counted_review`) and `clean` (it counts and has no merge blocker).

With the query `follows=1` (a hub of `limits.api` 16 takes it) the answer with `records` true also holds
`review2_follows`: whether Review 2 of exactly the named pull request follows the hub's merge, by its own release, that
of its task or the setting of its
repository and base (`agent_hub.automerge.mergerules.FACT`, in the same statement) and while the switch
`hub_self_merge` is on; false without a pull request, for another head than its current one and outside the core list.
With `base=<base>` as well (`limits.api` 18) it is false, too, when the hub keeps the pull request with another base
than the one the device judges: the answer is about the base the hub read last, and GitHub may name a new one already.
The approval gate then holds no merge for a missing Review 2, only for one with a merge blocker. A runner that does not
ask gets the answer without the field.

A device that cannot read this answer, or reads one outside the contract, while the records decide holds what waits
for the review (fail closed, `agent_runner.github.review_records`): no failed read counts as a clean review.

**Outside the core list** (docs/platform/pull-request-records.md, step "All other repositories"; switch
`pull_records_all_repositories`, acting with `pull_records`, `agent_hub.records.outside.on`): while that switch is on
as well, a repository that is no listed coordinated core repository answers from the rows of `hub.pull_record_pull`
of the asking task's organization only. The route names no task, so that organization is known only for a device of
exactly one organization (`_asking_orgs`: every session of the device runs in a workgroup of it). A device of several
- a pool device, whose CI controller asks for the pull request and not for a task - reads the rows of all of them, and
they answer only while they all belong to one organization, the one that keeps the pull request, and none of the
device's organizations lists the repository; rows of two organizations answer `not_core` (`outside.kept_by_one`). An
organization that lists the repository, also for the overview only, keeps its comments: `not_core`, and none of its
rows is read. With `number`,
the row of that pull request; without it, the rows whose head is `head`. No row is `not_core`, as before: the comments
decide for such a pull request - also, read without a number, for a head that is no current head of a row, so a pull
request of the repository without a row keeps the comment procedure. One row answers `records` true with `pull` its
number and head, and `review1` and `review2` from the review records of exactly the row's head (`hub.pull_record`),
null at another head; two rows (two pull requests at one head, read without a number) answer `pull` null. A run
names `at` (the time of the record), `defects` (its merge blockers), `model` (of a Review 2 whose lanes name one
alike, else null), `counts` true (the hub keeps no base of such a pull request, so no approval policy names a model
for it, as `store.counted_review` counts a run without one) and `clean` (no merge blocker). So the hold of the full
suite and the facts of the label `ci` follow the Review 1 record there as they follow it in a core repository. With
that switch off the answer stays `not_core`, and nothing more is read.

**Statements** (ADR-1191): the device's view in one statement (`contexts.routes._device_read`), and nothing else while
the switch is off; else one statement of the facts (`BY_NUMBER`, or `BY_HEAD` without a number): the repository by the
key `core_repo_listed_name`, the pull request by the key `core_pull_repo_id_number_key` or, without a number, at most
`SAME_HEAD` rows of the index `core_pull_head_sha`, and the review rows of the head (`store.HEAD_REVIEWS` in the same
words: at most two rows by the unique indexes `pull_record_review` and `core_review_record`); only for a Review 2 of
another model than the policy's the fallback of the pull request (`store.fallback_of`, one statement of the index
`core_pull_task_pull`). Each statement stands on its own (no transaction): the facts are one snapshot of one
statement. Outside the core list, for a device of one organization, the statements of `agent_hub.records.outside`:
`LISTED` (key `core_repo_listed_name`), `BY_NUMBER` (key `pull_record_pull_key`) or
`BY_HEAD` (one range of `pull_record_pull_head`, at most `SAME_HEAD` rows), and `REVIEWS` (unique index
`pull_record_outside_review`); for a device of several, `SEVERAL_BY_NUMBER` or `SEVERAL_BY_HEAD` in the place of the
first two (the same indexes, one probe or range per organization), then `REVIEWS`. Nothing is written, no GitHub
request is made.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.automerge import mergerules
from agent_hub.crypto.encoding import format_time
from agent_hub.device.access import DeviceView
from agent_hub.features import HUB_SELF_MERGE, RECORDS_DECIDE
from agent_hub.pulls import a38_reviews, store
from agent_hub.records import outside

Connection = psycopg.Connection[Any]
SHA_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
"""A head as the hub keeps it (`hub.core_pull.head_sha`)."""
SAME_HEAD = 2
"""Pull requests read for a head named without a number: exactly one counts, so two say that it is not one."""
REASONS = ("switch", "not_core")
BASE_MAX = 255
"""The longest base a device names (`contracts/api/device-core-reviews.request.json`)."""
_FACTS = (
    "SELECT r.id, r.full_name, p.number, p.head_sha, p.base, v.run, v.head_sha, v.result, v.defects, v.model, v.at,"
    " " + mergerules.FACT + " IS NOT NULL"
    " FROM hub.core_repo r {pull}"
    f" LEFT JOIN LATERAL ({store.HEAD_REVIEWS_OF_ROW}) v ON true"
    " WHERE r.org_id = %(org)s AND r.full_name = %(name)s AND r.unlisted_at IS NULL AND r.coordinated"
)
BY_NUMBER = _FACTS.format(pull="LEFT JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = %(number)s")
"""The facts of the pull request named by its number, in one statement (ADR-1191): the listed coordinated core
repository of the organization by its name in lower case (`core_repo_listed_name`), the pull request by its key
(`core_pull_repo_id_number_key`) and the review rows of the review records of the head (`store.HEAD_REVIEWS` in the same
words: at most two rows, by the unique indexes `pull_record_review` and `core_review_record`). One row with a null pull
request when the hub keeps none, no row when the repository is no listed coordinated core repository."""
BY_HEAD = _FACTS.format(
    pull="LEFT JOIN LATERAL (SELECT q.org_id, q.repo_id, q.number, q.head_sha, q.base, q.release FROM hub.core_pull q"
    " WHERE q.head_sha = %(head)s AND q.repo_id = r.id LIMIT %(same)s) p ON true"
)
"""`BY_NUMBER` for the pull requests whose current head is the head (`core_pull_head_sha`), at most `SAME_HEAD`, each
with its review rows of that head."""


def _facts(connection: Connection, core_org: str, name: str, asked: tuple[str, int | None]) -> list[Any] | None:
    """The rows of `BY_NUMBER` or `BY_HEAD` for `asked` (`head`, number or None); None when the repository is no
    listed coordinated core repository of the organization."""
    head, number = asked
    values = {"org": core_org, "name": name, "head": head, "number": number, "same": SAME_HEAD}
    rows = connection.execute(BY_HEAD if number is None else BY_NUMBER, values).fetchall()
    return rows or None


def _pull_of(rows: Sequence[Any]) -> tuple[int, str, str] | None:
    """`(number, current head, base)` of the pull request the answer is for (module docstring) from the rows of
    `_facts`: the one pull request they name, None for none or two (two that share the head, read without a number)."""
    pulls = {(int(row[2]), str(row[3]), str(row[4])) for row in rows if row[2] is not None}
    return next(iter(pulls)) if len(pulls) == 1 else None


def _counts(connection: Connection, repo: tuple[UUID, str], pull: tuple[int, str, str], row: Sequence[Any]) -> bool:
    """Whether the hub counts the Review 2 row `row` (`store.HEAD_REVIEWS`) for its run (`store.counted_review`, as
    `store.runs` counts it): the policy's model of the base, else the fallback of the pull request."""
    repo_id, full_name = repo
    number, _current, base = pull
    review = a38_reviews.Review(2, str(row[1]), row[2], None if row[3] is None else int(row[3]), row[4])
    model = store.review2_model(full_name, base)
    if store.counted_review(review, model):
        return True
    return store.counted_review(review, model, store.fallback_of(connection, repo_id, full_name, base, number))


def _run(row: Sequence[Any], *, counts: bool) -> dict[str, Any]:
    """One run of the answer (module docstring) from its row of `store.HEAD_REVIEWS`."""
    _run_number, _head, result, defects, model, at = row
    return {
        "at": format_time(at),
        "defects": 0 if defects is None else int(defects),
        "model": model,
        "counts": counts,
        "clean": counts and result == "no_defect",
    }


def _asking_orgs(view: DeviceView) -> tuple[UUID, ...]:
    """The organizations of the device's workgroups (every session of the device runs in one of them): one is the
    organization of the asking task; of several the route cannot tell the asking task's apart (module docstring)."""
    return tuple(UUID(item.org_id) for item in view.orgs if item.wgs)


def _outside_rows(
    connection: Connection, orgs: tuple[UUID, ...], name: str, asked: tuple[str, int | None]
) -> list[Any] | None:
    """`(id, number, head)` of the rows of the organizations `orgs` the answer outside the core list is for, at most
    `SAME_HEAD` (module docstring); `asked` is `(head, number or None)`. None: the comments decide - no organization,
    an organization lists the repository (`outside.LISTED`, also for the overview only), no row is the asked pull
    request or has the asked head, or the rows of several organizations do (`outside.kept_by_one`)."""
    head, number = asked
    if len(orgs) != 1:
        return outside.kept_by_one(connection, orgs, name, asked, SAME_HEAD) if orgs else None
    org = orgs[0]
    if outside.listed(connection, org, name) is not None:
        return None
    if number is None:
        rows = connection.execute(outside.BY_HEAD, (org, name, head, SAME_HEAD)).fetchall()
    else:
        rows = connection.execute(outside.BY_NUMBER, (org, name, number)).fetchall()
    return rows or None


def _outside_run(run: int, blockers: int, models: Sequence[str], at: Any) -> dict[str, Any]:
    """One run of the answer outside the core list (module docstring) from its review record (`outside.REVIEWS`)."""
    named = set(models)
    return {
        "at": format_time(at),
        "defects": int(blockers),
        "model": next(iter(named)) if run == 2 and len(named) == 1 else None,
        "counts": True,
        "clean": int(blockers) == 0,
    }


def _outside(connection: Connection, view: DeviceView, asked: tuple[str, str, int | None]) -> dict[str, Any]:
    """The answer for a repository that is no listed coordinated core repository while the hub keeps the pull requests
    outside the core list (module docstring, "Outside the core list")."""
    full_name, head, number = asked
    rows = _outside_rows(connection, _asking_orgs(view), full_name.lower(), (head, number))
    if rows is None:
        return {"records": False, "reason": "not_core"}
    answer: dict[str, Any] = {"records": True, "head_sha": head, "pull": None, "review1": None, "review2": None}
    if len(rows) != 1:
        return answer
    pull_id, found, current = rows[0]
    answer["pull"] = {"number": int(found), "head_sha": str(current)}
    if current != head:
        return answer
    for run, blockers, models, at in connection.execute(outside.REVIEWS, (pull_id, head)).fetchall():
        answer[f"review{int(run)}"] = _outside_run(int(run), blockers, models, at)
    return answer


@dataclass(frozen=True)
class Follows:
    """The question whether Review 2 follows the merge (`follows=1`); `base` the base the device judges, None from a
    runner that names none."""

    base: str | None = None


def device_reviews(
    connection: Connection,
    view: DeviceView,
    core_org: str | None,
    asked: tuple[str, str, int | None],
    *,
    switches: Any,
    follows: Follows | None = None,
) -> dict[str, Any]:
    """The answer of the route (module docstring); `asked` is `(owner/name in any case, head, number or None)`,
    `switches` the hub's features and `follows` the question for `review2_follows`, None when it is not asked."""
    answer = _reviews(connection, view, core_org, asked, switches=switches)
    kept = answer.pop("review2_follows", None)
    if follows is not None and answer["records"] is True:
        same = kept is not None and follows.base in (None, kept)
        answer["review2_follows"] = same and switches.enabled(HUB_SELF_MERGE)
    return answer


def _reviews(
    connection: Connection,
    view: DeviceView,
    core_org: str | None,
    asked: tuple[str, str, int | None],
    *,
    switches: Any,
) -> dict[str, Any]:
    """The answer, with the base the hub keeps as `review2_follows` where a release or the setting says so for the
    current head, whatever the switch."""
    full_name, head, number = asked
    if not switches.enabled(RECORDS_DECIDE):
        return {"records": False, "reason": "switch"}
    org = None if core_org is None else view.org(core_org)
    rows = None
    if core_org is not None and org is not None and org.wgs:
        rows = _facts(connection, core_org, full_name.lower(), (head, number))
    if rows is None:
        return _outside(connection, view, asked) if outside.on(switches) else {"records": False, "reason": "not_core"}
    repo = (rows[0][0], str(rows[0][1]))
    pull = _pull_of(rows)
    answer: dict[str, Any] = {"records": True, "head_sha": head, "pull": None, "review1": None, "review2": None}
    if pull is None:
        return answer
    answer["pull"] = {"number": pull[0], "head_sha": pull[1]}
    if pull[1] == head and rows[0][11] is True:
        answer["review2_follows"] = pull[2]
    for found in rows:
        if found[5] is None:  # the pull request has no review record of the head
            continue
        row = found[5:11]
        run = int(row[0])
        answer[f"review{run}"] = _run(row, counts=run == 1 or _counts(connection, repo, pull, row))
    return answer
