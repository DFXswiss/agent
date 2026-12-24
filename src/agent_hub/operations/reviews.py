"""One review comment of a kind per head: the hub's refusal (ADR-1145, the owner's finding on DFXswiss/agent#1105;
check H3b of `agent_hub.operations.register`).

On DFXswiss/agent#1105 the same Review 1 of the same head was posted twice, 30 seconds apart, because the documented
workaround for the label `ci` set after the comment was to post the comment again. The platform posts a review comment
of a kind - Review 1 (the first review run) or Review 2 (the second) - once per head of a pull request: a further one
of the same kind for the same head is refused unless its result differs. "Its result" is the integer `defects` of the
review's machine block (the A38 guard's `a38-review` block), for Review 2 together with its boolean `blocks_merge`
(`docs/a38.md`, "Review completion": a newer Review 2 with `blocks_merge` false clears an older blocking one of the
same head, so it is no repetition): a new review of the same kind and head passes only when every review of that kind
the pull request already holds for that head names another result (`result`).

A Review 2 also names its model: the `model_number` shared by every pass lane of its machine block (ADR-1145 as amended
2026-12-19, DFXswiss/agent#1839 and #1841). ADR-1153 decision 3 counts a Review 2 whose pass lanes do not name the
base's `review2_model` as missing, so the Review 2 of the policy model after one of another model with the same result
is owed, not a repetition: a Review 2 is no repetition of a posted one with the same result only when both models are
known and differ (`other_model`). An unknown model on either side keeps it a repetition (fail closed); a Review 1 names
no model, its result stays its `defects` alone.

While the switch `finding_classes` is on (ADR-2294), a Review 2 names `merge_blockers` in place of `blocks_merge`, equal
to its `defects`, so its result is its `defects` and its claim keeps `blocks_merge` null (`result_flag`). Only a posted
review the guard reads in the switch's current state is compared (`readable`): one of the other shape - posted before
the switch turned on or off on the same head - holds no result, so its replacement is owed, never a repetition, and the
live claim of the other shape (`blocks_merge` true or false against null) never holds it either.

The hub never sees the parameters of an operation (they travel in the encrypted `operation.params` event) and does not
read GitHub, so it decides on the facts the registering device read at GitHub and names in plaintext (`review_once` of
the registration, `contracts/api/device-operations.request.json`):

- `review`: the comment carries the A38 review marker, or was asked for with `a38_review: true` (for a `web.request`:
  the request's body carries the marker - a request through a vault item may write a comment on GitHub);
- `run`: `first` or `second`, the kind of the new review; `head`: the head the review's machine block names (else
  the pull request's current head), so a review of an ancestor head is held and claimed under that head; `defects`:
  the new review's number of defects; `blocks_merge`: for Review 2 its block's boolean `blocks_merge` (null when the
  block names none; always null, and ignored, for Review 1); `model` (optional, only from a runner that sees
  `limits.api` 7): for Review 2 the model number every pass lane names, null when the lanes name none or not one alike
  (always null, and ignored, for Review 1);
- `posted`: the review comments of the same kind the pull request already holds for that head - the comments of the
  pull request's author (the only ones the guard counts) whose machine block names the head -, each with its comment ID,
  its `defects` (null when its block names none), its `blocks_merge` and its `model` (as above); null when the comments
  did not read.

It refuses before anything is forwarded to a device - `rejected`, recorded in the task's operations and in the audit
row `operation.rejected` like every refusal (`refusal`):

- a type of `REVIEW_TYPES` registered without `review_once` by a device that announced the feature `review.once`
  (`agent_hub.device.features.REVIEW_ONCE`: its runner names the facts, so leaving them out is a defect): the hub
  cannot tell whether the comment is a review, so it refuses (fail closed) with `OUTDATED_CODE`, a code every runner
  knows (the lesson of the incident of 2026-12-14, `agent_hub.operations.labels`). A device that did not announce it
  runs a runner older than ADR-1145, which neither sends the facts nor can be judged: its registration without them
  passes as before ADR-1145 (ADR-1145 as amended 2026-12-15: the production incident of 2026-12-15, the hub released
  before the runners refused every comment of such a runner with a bare `params_invalid`);
- `review_once` of a review whose kind, head, defects or posted reviews are not known (null): `review_duplicate`
  (`CODE`, fail closed: the hub cannot tell that it is no repetition);
- a posted review of the same kind and head whose result equals the new one's, or whose `defects` are not known:
  `review_duplicate` - unless both are Review 2 whose models are known and differ (`other_model`);
- while the switch `records_decide` is on, a review of a pull request whose review the record decides (`recorded`):
  `ENDED_CODE` (`ended`, docs/platform/pull-request-records.md, "When the comments end"). The record of
  `review.verdict` takes the comment's place, so the comment is neither posted nor needed; a code every runner knows,
  as for `OUTDATED_CODE`, with the answer's flag `review_ended` to a device that announced `review.ended`
  (`ended_field`). Off, nothing of this applies.

Facts are what a device reports (`agent_runner.github.review_once`, which reads them and refuses no repetition itself,
KONZEPT E-76 and E-78; it refuses only a review block the guard does not read, with the guard's reason); the runner
names the existing comment in the message of the refusal (`review_once.message`).

**Two registrations** of the same review close together both read the pull request before either comment is posted,
so their facts alike name no posted review. The hub therefore keeps one live row of `hub.review_claim` per workgroup,
pull request (`pull`: the device's `crypto.pr_link_tag` of repository and number, as a link of a pull request is named;
the hub reads neither), head, kind, result (`defects` and, for Review 2, `blocks_merge`) and, for Review 2, model,
written in the registration's transaction when it accepts the operation (`claim`, after the dedupe slot): a second
operation for that row is refused with `CODE` while the first one is pending, executing or succeeded. A live row of
the same result with an unknown model, or a new review with an unknown model next to a live row of any model, holds as
well (the rule of `other_model`; checked under a lock of the pull request, head and kind, `CLAIM_LOCK`).

A row's model is unknown for two reasons, told apart by `model_read`: the registration named the key `model` and the
lanes named none alike (`model_read` true: unknown lanes, the row holds every model), or the model was never recorded -
a row written before the column existed, or from a runner before `limits.api` 7 (`model_read` false). Such an
unrecorded row holds every model while its operation is not `succeeded` (a race of two registrations), and every
review of an unknown model always; it no longer holds a Review 2 of a known model once its operation succeeded at
least `SETTLED` ago: its comment is on GitHub then, the registering runner reads it - with its model - in `posted`, and
`repeated` decides on it, fail closed as ever (ADR-1145 as amended 2026-12-19, the backfill of DFXswiss/agent#1842).
`SETTLED` covers a registration whose runner read the comments just before that comment was posted and sends its
registration late: a runner sends the body built from its pre-check facts until its registration expires
(`agent_runner.operations.pipeline.EXPIRY_S`, 600 s, also after retries and a restart), so `SETTLED` lies above it.

A review without `pull` cannot be told apart and is refused (`repeated`). When the operation fails or expires the row
is released (`release`, from `agent_hub.outbox.handlers_operation`), never deleted (KONZEPT E-66), so the review can
be posted again. The same
holds for a refusal after the claim in the registration itself: a hand-over the hub cannot route is `rejected` with
`params_lost` and releases its row (`agent_hub.operations.register._write_decision`, ADR-538 section 4b point 1).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Annotated, Any, Literal
from uuid import UUID

import psycopg
from pydantic import Field, StringConstraints, model_validator

from agent_hub.auth.fields import B64u32, Strict
from agent_hub.operations import dedupe

Connection = psycopg.Connection[Any]
Epoch = Annotated[int, Field(ge=1, le=2**31 - 1)]

CODE = "review_duplicate"
OUTDATED_CODE = "params_invalid"
"""The refusal of a registration without `review_once` (module docstring): the code a guest without ADR-1145 gets for
`review_duplicate` as well (`agent_runner.subagents.guest_features.REVIEW_CODES`)."""
ENDED_CODE = "params_invalid"
"""The refusal of a review comment whose review the record decides (`ended`): no new code, because a code a runner or
guest does not know would reach it as a bare failure (`agent_runner.subagents.guest_features.REVIEW_CODES`). The same
code and facts also refuse a merge signal of the wrong shape (`shaped`) and a registration without facts, so the hub
names this refusal with the answer's flag `review_ended` (`ended_field`) to a device that announced `review.ended`,
whose runner names `review.verdict` only on that flag (`agent_runner.operations.failures.REVIEW_ENDED`); every other
device reads the neutral reason of the code (contracts/changes/PULL-RECORDS-REVIEW-ENDED.md)."""
ENDED = "review_ended"
"""The marker of `ended` inside one registration (`agent_hub.operations.register._type_refusal`): never an answer's or a
row's code - the registration writes `ENDED_CODE` and names the flag beside it (`ended_field`, `ENDED_FIELD`)."""
ENDED_FIELD = "review_ended"
"""The answer's field and the audit detail of `ended` (contracts/changes/PULL-RECORDS-REVIEW-ENDED.md)."""
REVIEW_TYPES = frozenset({"github.comment", "web.request"})
"""Every operation type that can write a review comment on GitHub: `github.comment`, and `web.request`, whose request
with a vault item may reach the GitHub API."""
POSTED_MAX = 1000
"""At most the comments the runner reads of a pull request (`agent_runner.github.review_once.COMMENT_PAGES`)."""
Sha = Annotated[str, StringConstraints(pattern=r"^([0-9a-f]{40}|[0-9a-f]{64})$")]
Count = Annotated[int, Field(ge=0, le=2**31 - 1)]
MODEL_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$"
"""A model number of a Review 2's pass lanes (`agent_runner.github.review_once.MODEL`, the contract's pattern and the
CHECK of `hub.review_claim.model`)."""
Model = Annotated[str, StringConstraints(pattern=MODEL_PATTERN)]
CLAIM_LOCK = 742181839
"""The advisory lock of the claims of one pull request, head and kind (`claim`; DFXswiss/agent#1839)."""
SETTLED = timedelta(minutes=15)
"""How long ago the operation of a live claim whose model was never recorded (`model_read` false) must have succeeded
before it stops holding a Review 2 of a known model (`claim`, module docstring): longer, with a margin, than a runner
may send a registration built from the comments it read (`agent_runner.operations.pipeline.EXPIRY_S`, 600 s), so no
registration whose facts predate that comment arrives after it."""


def _one_signal(item: Strict) -> None:
    """Exactly one of `blocks_merge` and `merge_blockers` (the contract's `oneOf`, ADR-2294): facts without either, or
    with both, are outside the contract (`request_invalid`), as facts without `blocks_merge` were before."""
    named = item.model_fields_set
    if ("blocks_merge" in named) == ("merge_blockers" in named):
        raise ValueError("exactly one of blocks_merge and merge_blockers")


class PostedReview(Strict):
    """A review comment of the same kind and head the pull request already holds: `blocks_merge`, or while the switch
    `finding_classes` is on either it or `merge_blockers` (`shaped`, ADR-2294)."""

    comment_id: Annotated[int, Field(ge=1, le=2**53 - 1)]
    defects: Count | None
    blocks_merge: bool | None = None
    merge_blockers: Count | None = None
    model: Model | None = None

    @model_validator(mode="after")
    def _signal(self) -> PostedReview:
        _one_signal(self)
        return self


class PullTag(Strict):
    """The pull request of a review comment as the device names a link of a pull request (`crypto.pr_link_tag` of
    repository and number under the workgroup key of `epoch`): the hub never reads repository or number."""

    epoch: Epoch
    tag: B64u32


class ReviewFacts(Strict):
    """`review_once` of a registration (module docstring)."""

    review: bool
    run: Literal["first", "second"] | None
    head: Sha | None
    defects: Count | None
    blocks_merge: bool | None = None
    posted: Annotated[list[PostedReview], Field(max_length=POSTED_MAX)] | None
    pull: PullTag | None
    model: Model | None = None
    merge_blockers: Count | None = None

    @model_validator(mode="after")
    def _signal(self) -> ReviewFacts:
        _one_signal(self)
        return self


def blocks(run: str | None, blocks_merge: bool | None) -> bool | None:
    """The `blocks_merge` that is part of a review's result: that of Review 2 (null: its block names none), never one of
    Review 1, whose result is its `defects` alone (module docstring)."""
    return blocks_merge if run == "second" else None


def counted(item: ReviewFacts | PostedReview) -> bool:
    """The review's block carries the count `merge_blockers` in place of `blocks_merge` (ADR-2294)."""
    return "merge_blockers" in item.model_fields_set


def _shaped(item: ReviewFacts, classes: bool, *, second: bool = False) -> bool:
    """`blocks_merge` alone while the switch `finding_classes` is off, as before ADR-2294. While it is on a new
    Review 2 (`second`) names `merge_blockers` alone, in place of `blocks_merge`, equal to its `defects` when read (the
    guard's rule, so its count is its result, `result_flag`); every other review exactly one of the two (Review 1
    names `blocks_merge` null as before)."""
    named = item.model_fields_set
    if not classes:
        return "blocks_merge" in named and "merge_blockers" not in named
    if second:
        known = item.merge_blockers is None or item.defects is None or item.merge_blockers == item.defects
        return "merge_blockers" in named and "blocks_merge" not in named and known
    return ("blocks_merge" in named) != ("merge_blockers" in named)


def shaped(facts: ReviewFacts, *, classes: bool) -> bool:
    """The facts of a registration name the merge signal in the shape of the switch `finding_classes` (`_shaped`); a
    registration of another shape is refused with `OUTDATED_CODE` (`refusal`). A posted review may be of either shape
    (each names exactly one signal, `_one_signal`): a comment of the other shape was posted while the switch was in its
    other state, and `readable` leaves it out instead of refusing the registration that replaces it."""
    return _shaped(facts, classes, second=facts.run == "second")


def readable(item: PostedReview, run: str | None, classes: bool) -> bool:
    """A posted review the guard reads in the switch's current state (ADR-2294), so `repeated` compares it: while
    `finding_classes` is on, a Review 2 block with a boolean `blocks_merge` (a v2 block of before the switch) is no
    review the guard counts, and one with `merge_blockers` only when the count equals its `defects` (or is unread: fail
    closed); while it is off, a block with `merge_blockers` is no review the guard counts. A posted review of the other
    shape is left out: it holds no result, so the review that replaces it on the same head is no repetition of it.
    A Review 2 that names neither (schema v1, `blocks_merge` null) is read in both states, and so is every Review 1,
    whose result is its `defects` alone."""
    if run != "second":
        return True
    if counted(item):
        known = item.merge_blockers is None or item.defects is None or item.merge_blockers == item.defects
        return classes and known
    return not (classes and item.blocks_merge is not None)


def result_flag(run: str | None, item: ReviewFacts | PostedReview) -> bool | None:
    """The flag that is part of a review's result, as `repeated` compares it and the claim keeps it
    (`hub.review_claim.blocks_merge`): `blocks_merge` of a Review 2 of the older shape (`blocks`); null for a Review 2
    that carries `merge_blockers`, whose count equals its `defects` (`_shaped`, `readable`), so `defects` alone is its
    result and its claim never matches a live claim of the older shape with the same `defects` (true or false) - the
    switch can turn on or off on an unchanged head without a stranded review; null for Review 1."""
    return None if counted(item) else blocks(run, item.blocks_merge)


def model_of(run: str | None, model: str | None) -> str | None:
    """The model of a review: that of Review 2 (null: unknown), never one of Review 1 (module docstring)."""
    return model if run == "second" else None


def other_model(run: str | None, new: str | None, posted: str | None) -> bool:
    """Two reviews of the same kind, head and result are no repetition of each other only when both are Review 2 and
    both models are known and differ (module docstring, ADR-1153 decision 3); an unknown model fails closed."""
    first, second = model_of(run, new), model_of(run, posted)
    return first is not None and second is not None and first != second


def _unread_count(run: str | None, item: ReviewFacts | PostedReview) -> bool:
    """A Review 2 that carries `merge_blockers` whose count did not read (null): its result is unknown."""
    return run == "second" and counted(item) and item.merge_blockers is None


def repeated(facts: ReviewFacts, *, classes: bool = False) -> bool:
    """A review whose repetition cannot be ruled out: a fact that was not read (also a count of merge blockers), or a
    posted review the guard reads in the switch's state `classes` (`readable`; one of the other shape is left out) of
    the same kind and head with the same result - the same number of defects and, for Review 2, the same flag
    (`result_flag`) - that is not a Review 2 of another known model (`other_model`), or with an unknown number of
    defects or count."""
    unread = facts.run is None or facts.head is None or facts.defects is None or facts.pull is None
    posted_reviews = facts.posted
    if posted_reviews is None:
        return True  # the device did not read the posted reviews: a repetition cannot be ruled out (fail closed)
    if unread or _unread_count(facts.run, facts):
        return True
    flag = result_flag(facts.run, facts)
    return any(
        posted.defects is None
        or _unread_count(facts.run, posted)
        or (
            posted.defects == facts.defects
            and result_flag(facts.run, posted) == flag
            and not other_model(facts.run, facts.model, posted.model)
        )
        for posted in posted_reviews
        if readable(posted, facts.run, classes)
    )


RECORDED_PULL = (
    "SELECT 1 FROM hub.pr_link_watch w JOIN hub.core_repo r ON r.id = w.repo_id"
    " WHERE w.wg_id = %s AND w.epoch = %s AND w.tag = %s AND r.unlisted_at IS NULL AND r.coordinated"
)
"""The pull request of a review comment's link tag is one of a listed coordinated core repository: the watch of the
workgroup's link with that tag names it (`hub.pr_link_watch.repo_id`, primary key), so its review is a record while
the switch `records_decide` is on (`claim`)."""


def recorded(connection: Connection, pull: PullTag, wg_id: UUID) -> bool:
    """The review comment's pull request is one whose review the record decides (`RECORDED_PULL`); a tag no link of the
    workgroup names, or a pull request of another repository, is not (its comment still decides)."""
    return connection.execute(RECORDED_PULL, (wg_id, pull.epoch, pull.tag)).fetchone() is not None


def ended(
    connection: Connection, operation_type: str, facts: ReviewFacts | None, *, wg_id: UUID, records: bool
) -> bool:
    """Whether the hub refuses the review comment with `ENDED_CODE` (module docstring): with `records` (the switch
    `records_decide`) a review of a pull request whose review the record decides (`recorded`, one lookup by keys); off,
    or for anything else, never - the other checks decide as before."""
    if not records or operation_type not in REVIEW_TYPES or facts is None or not facts.review or facts.pull is None:
        return False
    return recorded(connection, facts.pull, wg_id)


def ended_field(ended_here: bool, *, announced: bool) -> dict[str, Any]:
    """The answer's field of `ended` (`ENDED_FIELD`), of the registration and of its repetition alike: `{"review_ended":
    true}` when check H3b ended the review comment (`ended_here`) and the device announced `review.ended`
    (`announced`), whose parser takes the field; empty otherwise, so the runner keeps the neutral reason."""
    return {ENDED_FIELD: True} if ended_here and announced else {}


def claim(
    connection: Connection,
    operation_type: str,
    facts: ReviewFacts | None,
    *,
    wg_id: UUID,
    operation: UUID,
    now: datetime,
    records: bool = False,
) -> bool:
    """Record the review of an operation the hub accepts (module docstring, "Two registrations"): one live row of
    `hub.review_claim` per workgroup, pull request, head, kind, result - `defects` and, for Review 2, `blocks_merge`
    (`blocks`; null for Review 1, equal to null in the unique index `review_claim_live`, `NULLS NOT DISTINCT`) - and,
    for Review 2, model (`model_of`; null for Review 1 and when unknown) and `model_read` (the registration named the
    key `model`); False when another operation holds the same result - one still pending, executing or succeeded - that
    is not a Review 2 of another known model (`other_model`: a live row with an unknown model holds every model, and a
    review with an unknown model is held by a live row of any model; read under `CLAIM_LOCK` of the pull request, head
    and kind, so two such registrations are serialized), so this one is refused with `CODE`. A live row whose model
    was never recorded (`model_read` false) stops holding a Review 2 of a known model once its operation succeeded
    `SETTLED` ago or earlier (module docstring); a row without its operation holds. Every other operation claims
    nothing (True). With `records` (the switch `records_decide`), a review comment of a pull request whose review the
    record decides (`recorded`) claims nothing either: the uniqueness of the review record of its run and head
    (`hub.pull_record`, `agent_hub.records.store.insert_record`, `review_recorded`) takes the claim's place, and the
    comment decides nothing."""
    if operation_type not in REVIEW_TYPES or facts is None or not facts.review or facts.pull is None:
        return True  # no review, or one `refusal` refused already (`repeated`: a review without `pull`)
    if records and recorded(connection, facts.pull, wg_id):
        return True
    # ADR-2294: null for a review that carries `merge_blockers` (its count is its `defects`), so a live claim of the
    # other shape on the same head never holds it (`result_flag`)
    flag = result_flag(facts.run, facts)
    model = model_of(facts.run, facts.model)
    read = "model" in facts.model_fields_set
    pull = facts.pull
    connection.execute(
        "SELECT pg_catalog.pg_advisory_xact_lock(%s, pg_catalog.hashtext(%s))",
        (CLAIM_LOCK, f"{wg_id}/{pull.tag}/{facts.head}/{facts.run}"),
    )
    held = connection.execute(
        "SELECT 1 FROM hub.review_claim c LEFT JOIN hub.operation o ON o.id = c.operation_id"
        " WHERE c.wg_id = %(wg)s AND c.tag = %(tag)s AND c.head = %(head)s AND c.run = %(run)s"
        " AND c.defects = %(defects)s AND c.blocks_merge IS NOT DISTINCT FROM %(flag)s AND c.released_at IS NULL"
        " AND (%(model)s::text IS NULL OR c.model = %(model)s OR (c.model IS NULL AND (c.model_read"
        " OR o.state IS DISTINCT FROM 'succeeded' OR o.finished_at IS NULL OR o.finished_at > %(settled)s)))"
        " LIMIT 1",
        {
            "wg": wg_id,
            "tag": pull.tag,
            "head": facts.head,
            "run": facts.run,
            "defects": facts.defects,
            "flag": flag,
            "model": model,
            "settled": now - SETTLED,
        },
    ).fetchone()
    if held is not None:
        return False
    row = connection.execute(
        "INSERT INTO hub.review_claim"
        " (operation_id, wg_id, epoch, tag, head, run, defects, blocks_merge, model, model_read, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " ON CONFLICT (wg_id, tag, head, run, defects, blocks_merge, model)"
        " WHERE released_at IS NULL DO NOTHING RETURNING operation_id",
        (operation, wg_id, pull.epoch, pull.tag, facts.head, facts.run, facts.defects, flag, model, read, now),
    ).fetchone()
    return row is not None


def release(connection: Connection, operation: UUID, now: datetime) -> None:
    """The operation failed or expired: its review row stops holding (`released_at`, kept - the hub deletes nothing,
    KONZEPT E-66), so the review can be posted again."""
    connection.execute(
        "UPDATE hub.review_claim SET released_at = %s WHERE operation_id = %s AND released_at IS NULL", (now, operation)
    )


def release_ended(connection: Connection, operation: UUID, now: datetime) -> None:
    """An operation ended without success - a device reported `failed` or `expired`, or the hub itself ended it
    (`operations.jobs.expire`: accepted too long without executing; `failover.sweep.end_operations`: its session's
    device failed): its dedupe slot is freed (`dedupe.release`) and its review claim released (`release`), so the
    request, and the review, can be sent again. Every ending of the hub goes through here, so no claim stays live after
    its operation ended (Review 2 of #1145)."""
    dedupe.release(connection, operation)
    release(connection, operation, now)


def refusal(operation_type: str, facts: ReviewFacts | None, *, announced: bool, classes: bool = False) -> str | None:
    """The error code of the hub's refusal for a repeated review comment, None when it does not refuse (module
    docstring): `OUTDATED_CODE` without facts from a device that `announced` the feature `review.once` (none from
    another device, older than ADR-1145) and for facts whose merge signal is not in the shape of the switch
    `finding_classes` (`classes`, `shaped`, ADR-2294), `CODE` for a review that repeats one of the same kind and head -
    whatever the device announced."""
    if operation_type not in REVIEW_TYPES:
        return None
    if facts is None:
        return OUTDATED_CODE if announced else None
    if not shaped(facts, classes=classes):
        return OUTDATED_CODE
    if not facts.review:
        return None
    return CODE if repeated(facts, classes=classes) else None
