"""U-HUB-operations (ADR-1145): check H3b of `POST /v1/device/operations` - the hub refuses a review comment that
repeats a review of the same kind for the same head with the same result (defects, for Review 2 also blocks_merge),
or whose repetition it cannot
rule out, before anything is forwarded to a device, on the facts the device names in plaintext (`review_once`), and
every type that can write a review comment without them from a device that announced `review.once` (fail closed; a
device older than ADR-1145 comments as before, ADR-1145 as amended 2026-12-15); the refusal is recorded in the operation rows
and the audit. The incident of DFXswiss/agent#1105 (the same Review 1 of head 8379f042 posted twice, 30 seconds
apart) is refused."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.device import features
from agent_hub.failover import sweep
from agent_hub.operations import jobs, reviews
from agent_hub.operations.device_state import API
from agent_hub.sessions.effects import Effects
from agent_runner.subagents.guest_features import REVIEW_CODES
from tests.platform.hub.conftest import contracts_registry
from tests.platform.hub.operations.support import NO_IDENTITY, NO_REVIEW, NOT_CONTRACT, Ops, tag

HEAD = "8379f042" + "0" * 32
"""The head of the incident (its first eight digits; the rest stands for the full SHA)."""
NEWER = "c" * 40
FIRST = 7697300374
"""The first of the two comments of the incident (`#issuecomment-7697300374`)."""
REVIEW_TYPES = ("github.comment", "web.request")


PULL = {"epoch": 1, "tag": tag("DFXswiss/agent#1105")}
"""The pull request of the incident as the device names it (the link tag of repository and number)."""
OTHER_PULL = {"epoch": 1, "tag": tag("DFXswiss/agent#1142")}
KEEP: Any = object()


def facts(
    run: str | None = "first",
    head: str | None = HEAD,
    defects: int | None = 0,
    posted: list[dict[str, Any]] | None = None,
    *,
    review: bool = True,
    pull: Any = KEEP,
    blocks_merge: bool | None = None,
) -> dict[str, Any]:
    named = (PULL if review else None) if pull is KEEP else pull
    return {
        "review": review,
        "run": run,
        "head": head,
        "defects": defects,
        "blocks_merge": blocks_merge,
        "posted": posted,
        "pull": named,
    }


def held(defects: int | None = 0, comment_id: int = FIRST, blocks_merge: bool | None = None) -> dict[str, Any]:
    return {"comment_id": comment_id, "defects": defects, "blocks_merge": blocks_merge}


def decide(ops: Ops, session: str, op_type: str, review_once: object) -> tuple[str, dict[str, Any]]:
    body = ops.request(session, op_type, review_once=review_once)
    response = ops.register(body)
    assert response.status_code == 200, response.text
    return str(body["operation_id"]), dict(response.json())


REFUSED = {"state": "rejected", "error_code": "review_duplicate"}
CODE = "review_duplicate"
CLEARED = held(2, blocks_merge=True)
"""A posted blocking Review 2 of the head with two defects."""


def test_the_incident_of_1105_is_rejected_and_audited(ops: Ops) -> None:
    """DFXswiss/agent#1105: the second Review 1 of head 8379f042 with `defects` 0 next to the first one."""
    _task, session = ops.session()
    operation, answer = decide(ops, session, "github.comment", facts(posted=[held()]))
    assert answer == REFUSED
    assert ops.operation(operation)[:2] == ("rejected", "review_duplicate")
    assert ops.transitions(operation) == [
        (1, "received", None, ops.device.id),
        (2, "rejected", "review_duplicate", None),
    ]
    (audit,) = ops.audit(operation)
    assert audit[:2] == ("operation.rejected", "rejected")
    assert audit[4] == {
        "type": "github.comment",
        "error_code": "review_duplicate",
        "duplicate_of": None,
        "local_check": "passed",
        **NO_IDENTITY,
    }
    contracts_registry().validate("audit/operation.rejected.json", audit[4])


@pytest.mark.parametrize(
    "review_once",
    [
        facts(posted=[]),  # the first review of the head
        facts(posted=[held(2)]),  # a review of the head with another result (the defects were fixed in the review)
        facts(defects=3, posted=[held(0), held(2, 2)]),  # every held review names another number of defects
        facts(run="second", posted=[]),  # Review 2 after Review 1: another kind (Review 1 is not in `posted`)
        facts(review=False, run=None, head=None, defects=None),  # no review record at all
    ],
)
def test_a_first_review_another_result_another_kind_and_other_comments_are_accepted(
    ops: Ops, review_once: dict[str, Any]
) -> None:
    _task, session = ops.session()
    assert decide(ops, session, "github.comment", review_once)[1] == {"state": "accepted"}


def test_a_new_head_gets_its_own_review(ops: Ops) -> None:
    """A review comment of a former head is not in `posted` (the runner reads only those naming the current head)."""
    _task, session = ops.session()
    assert decide(ops, session, "github.comment", facts(head=NEWER, posted=[]))[1] == {"state": "accepted"}


def claims(ops: Ops, *, flag: bool = False) -> list[tuple[Any, ...]]:
    found = [
        tuple(row)
        for row in ops.desk.rows(
            "SELECT operation_id::text, run, defects, released_at IS NOT NULL, blocks_merge FROM hub.review_claim"
            " ORDER BY created_at, operation_id"
        )
    ]
    return found if flag else [row[:4] for row in found]


def test_a_review_2_that_changes_only_blocks_merge_is_no_repetition(ops: Ops) -> None:
    """Review 2 of #1145 at d8af2d57: a Review 2 with `blocks_merge` false clears an older blocking Review 2 of the same
    head (`docs/a38.md`, "Review completion"), so with the same `defects` it is another result, not a repetition - for
    the posted reviews and for the claim; the same Review 2 again is refused."""
    _task, session = ops.session()
    blocking, answer = decide(
        ops, session, "github.comment", facts(run="second", defects=2, blocks_merge=True, posted=[])
    )
    assert answer == {"state": "accepted"}
    posted = [held(2, blocks_merge=True)]
    clearing, answer = decide(
        ops, session, "github.comment", facts(run="second", defects=2, blocks_merge=False, posted=posted)
    )
    assert answer == {"state": "accepted"}
    again = facts(run="second", defects=2, blocks_merge=False, posted=[*posted, held(2, 2, blocks_merge=False)])
    assert decide(ops, session, "github.comment", again)[1] == REFUSED
    # the same again while neither is posted yet: the claim of the first holds it
    assert decide(ops, session, "github.comment", facts(run="second", defects=2, blocks_merge=False, posted=[]))[1] == (
        REFUSED
    )
    assert claims(ops, flag=True) == [
        (blocking, "second", 2, False, True),
        (clearing, "second", 2, False, False),
    ]


def test_a_review_2_without_blocks_merge_is_a_result_of_its_own(ops: Ops) -> None:
    """A Review 2 whose block names no `blocks_merge` (schema v1) is another result than one that names it, and the
    same again is refused, also by the claim (null equal to null, `NULLS NOT DISTINCT`)."""
    _task, session = ops.session()
    plain, answer = decide(ops, session, "github.comment", facts(run="second", posted=[held(0, blocks_merge=False)]))
    assert answer == {"state": "accepted"}
    assert decide(ops, session, "github.comment", facts(run="second", posted=[held(0)]))[1] == REFUSED
    assert decide(ops, session, "github.comment", facts(run="second", posted=[]))[1] == REFUSED
    assert claims(ops, flag=True) == [(plain, "second", 0, False, None)]


def test_a_first_run_ignores_blocks_merge(ops: Ops) -> None:
    """Review 1's result is its `defects` alone: a `blocks_merge` it or a posted Review 1 names changes nothing, and
    its claim names none."""
    _task, session = ops.session()
    assert decide(ops, session, "github.comment", facts(blocks_merge=True, posted=[held(0, blocks_merge=False)]))[
        1
    ] == (REFUSED)
    first, answer = decide(ops, session, "github.comment", facts(blocks_merge=True, posted=[]))
    assert answer == {"state": "accepted"}
    assert decide(ops, session, "github.comment", facts(blocks_merge=False, posted=[]))[1] == REFUSED
    assert claims(ops, flag=True) == [(first, "first", 0, False, None)]


def test_two_registrations_from_the_same_empty_read_post_one_review(ops: Ops) -> None:
    """The race of Review 1 of #1145: two registrations close together both read no posted review of the head; the
    hub's claim (`hub.review_claim`, written in the registration's transaction) refuses the second."""
    _task, session = ops.session()
    first, answer = decide(ops, session, "github.comment", facts(posted=[]))
    assert answer == {"state": "accepted"}
    second, answer = decide(ops, session, "github.comment", facts(posted=[]))
    assert answer == REFUSED
    assert ops.operation(second)[:2] == ("rejected", "review_duplicate")
    assert claims(ops) == [(first, "first", 0, False)]


def test_another_result_kind_head_or_pull_request_claims_its_own_row(ops: Ops) -> None:
    _task, session = ops.session()
    for review_once in (
        facts(posted=[]),
        facts(defects=2, posted=[]),
        facts(run="second", posted=[]),
        facts(head=NEWER, posted=[]),
        facts(posted=[], pull=OTHER_PULL),
    ):
        assert decide(ops, session, "github.comment", review_once)[1] == {"state": "accepted"}, review_once
    assert len(claims(ops)) == 5


@pytest.mark.parametrize("state", ["failed", "expired"])
def test_a_review_that_failed_may_be_posted_again(ops: Ops, state: str) -> None:
    """The claim is released (kept, never deleted) when its operation fails or expires."""
    _task, session = ops.session()
    first, _answer = decide(ops, session, "github.comment", facts(posted=[]))
    assert decide(ops, session, "github.comment", facts(posted=[]))[1] == REFUSED
    ops.finish(first, state)
    again, answer = decide(ops, session, "github.comment", facts(posted=[]))
    assert answer == {"state": "accepted"}
    assert claims(ops) == [(first, "first", 0, True), (again, "first", 0, False)]


@pytest.mark.parametrize(
    ("ending", "ended"),
    [("expire", ("expired", "timeout")), ("device_failed", ("failed", "device_failed"))],
)
def test_a_review_the_hub_itself_ended_may_be_posted_again(ops: Ops, ending: str, ended: tuple[str, str]) -> None:
    """Review 2 of #1145 at 9bc61ca2: the hub's own endings release the claim with the dedupe slot - the expiry job
    (`operations.expire`: accepted 30 minutes without executing) and the failover sweep (`end_operations`: the
    session's device failed) - so the review is accepted again, as after an end a device reported."""
    _task, session = ops.session()
    first, _answer = decide(ops, session, "github.comment", facts(posted=[]))
    assert decide(ops, session, "github.comment", facts(posted=[]))[1] == REFUSED
    context = ops.hub.app.state.hub
    if ending == "expire":
        ops.hub.clock.advance(30 * 60)
        assert jobs.expire(context) == 1
    else:
        with context.pool.connection() as connection, connection.transaction():
            sweep.end_operations(connection, [UUID(session)], context.clock(), Effects())
    assert ops.operation(first)[:2] == ended
    again, answer = decide(ops, session, "github.comment", facts(posted=[]))
    assert answer == {"state": "accepted"}
    assert claims(ops) == [(first, "first", 0, True), (again, "first", 0, False)]


def test_a_review_that_succeeded_keeps_its_claim(ops: Ops) -> None:
    _task, session = ops.session()
    first, _answer = decide(ops, session, "github.comment", facts(posted=[]))
    ops.finish(first, "succeeded")
    assert decide(ops, session, "github.comment", facts(posted=[]))[1] == REFUSED
    assert claims(ops) == [(first, "first", 0, False)]


def test_a_duplicate_of_the_dedupe_slot_claims_nothing(ops: Ops) -> None:
    _task, session = ops.session()
    _first, _answer = decide(ops, session, "github.comment", facts(posted=[]))
    body = ops.request(session, "github.comment", review_once=facts(defects=1, posted=[]))
    assert ops.register(body).json()["state"] == "accepted"
    held_row = ops.request(session, "github.comment", dedupe="slot", review_once=facts(defects=4, posted=[]))
    assert ops.register(held_row).json() == {"state": "accepted"}
    twin = ops.request(session, "github.comment", dedupe="slot", review_once=facts(defects=5, posted=[]))
    assert ops.register(twin).json()["state"] == "duplicate"
    assert [row[2] for row in claims(ops)] == [0, 1, 4]


@pytest.mark.parametrize(
    "review_once",
    [
        facts(run="second", defects=1, posted=[held(1)]),  # a second Review 2 with the same result
        facts(defects=2, posted=[held(0), held(2, 2)]),  # one held review has the same result
        facts(posted=[held(None)]),  # a held review of the head whose result is unknown
        facts(posted=None),  # the comments did not read
        facts(head=None, posted=None),  # the pull request did not read
        facts(run=None, defects=None, posted=None),  # the comment's block did not read
        facts(defects=None, posted=[]),  # the comment names no number of defects
        facts(review=True, run=None, head=None, defects=None, posted=None, pull=None),  # a web request with the marker
        facts(posted=[], pull=None),  # a review that does not name its pull request
    ],
)
def test_a_repetition_or_a_fact_that_was_not_read_is_rejected(ops: Ops, review_once: dict[str, Any]) -> None:
    _task, session = ops.session()
    for op_type in REVIEW_TYPES:
        assert decide(ops, session, op_type, review_once)[1] == REFUSED, op_type


def announce_review_once(ops: Ops) -> None:
    """The scene's device announces `review.once` (a runner of ADR-1145 or later)."""
    ops.desk.execute(
        "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s",
        features.REVIEW_ONCE,
        ops.device.id,
    )


@pytest.mark.parametrize("op_type", REVIEW_TYPES)
def test_a_type_that_can_write_a_review_without_the_facts_is_rejected(ops: Ops, op_type: str) -> None:
    """A runner that announced `review.once` and leaves the facts out: the hub cannot tell whether the comment is a
    review, so it refuses - with a code every runner reads (`reviews.OUTDATED_CODE`)."""
    announce_review_once(ops)
    _task, session = ops.session()
    operation, answer = decide(ops, session, op_type, None)
    assert answer == {"state": "rejected", "error_code": "params_invalid"}
    assert ops.operation(operation)[:2] == ("rejected", "params_invalid")
    assert set(answer) <= {"state", "replayed", "error_code"}


@pytest.mark.parametrize("op_type", REVIEW_TYPES)
def test_a_runner_older_than_adr_1145_comments_as_before(ops: Ops, op_type: str) -> None:
    """The production incident of 2026-12-15 (ADR-1145 as amended): the hub was released before the runners, and every
    `github.comment` and `web.request` of a device without `review.once` - it sends no facts - was refused with a bare
    `params_invalid`. Such a device's registration without facts passes as before ADR-1145."""
    _task, session = ops.session()
    operation, answer = decide(ops, session, op_type, None)
    assert answer == {"state": "accepted"}
    assert ops.operation(operation)[:2] == ("accepted", None)
    assert claims(ops) == []


def test_the_facts_are_judged_whatever_the_device_announced(ops: Ops) -> None:
    """A device without `review.once` that names the facts gets the refusal of a repetition all the same, and a device
    that announced it gets the same decisions."""
    _task, session = ops.session()
    assert decide(ops, session, "github.comment", facts(posted=[held()]))[1] == REFUSED
    assert decide(ops, session, "github.comment", facts(posted=[]))[1] == {"state": "accepted"}
    assert decide(ops, session, "github.comment", facts(posted=[]))[1] == REFUSED  # the claim holds it
    announce_review_once(ops)
    assert decide(ops, session, "web.request", facts(posted=[held()]))[1] == REFUSED
    assert decide(ops, session, "github.comment", NO_REVIEW)[1] == {"state": "accepted"}


def test_other_types_ignore_the_facts_and_need_none(ops: Ops) -> None:
    _task, session = ops.session()
    assert decide(ops, session, "github.get_issue", None)[1] == {"state": "accepted"}
    assert decide(ops, session, "github.get_issue", facts(posted=[held()]))[1] == {"state": "accepted"}


def test_the_facts_come_only_with_a_registration_that_passed_the_local_checks(ops: Ops) -> None:
    _task, session = ops.session()
    body = ops.request(session, "github.comment", local_check="rejected", error_code="params_invalid")
    assert "review_once" not in body
    assert ops.register(body).json() == {"state": "rejected", "error_code": "params_invalid"}
    body = ops.request(
        session, "github.comment", local_check="rejected", error_code="review_duplicate", review_once=NO_REVIEW
    )
    response = ops.register(body, extensions=NOT_CONTRACT)
    assert (response.status_code, response.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/review_once"]}},
    )


@pytest.mark.parametrize(
    "review_once",
    [
        {k: v for k, v in facts(posted=[]).items() if k != "posted"},
        {**facts(posted=[]), "url": "https://example.com"},
        facts(run="third", posted=[]),
        facts(defects=-1, posted=[]),
        facts(head="8379f042", posted=[]),
        facts(posted=[{"comment_id": 0, "defects": 0}]),
        facts(posted=[{"comment_id": 1}]),
        facts(posted=[{"comment_id": 1, "defects": 0}]),  # a posted review without its blocks_merge
        {k: v for k, v in facts(posted=[]).items() if k != "blocks_merge"},
        {**facts(run="second", posted=[]), "blocks_merge": "false"},
        {**facts(posted=[]), "review": "yes"},
        {k: v for k, v in facts(posted=[]).items() if k != "pull"},
        facts(posted=[], pull={**PULL, "repo": "DFXswiss/agent"}),
        facts(posted=[], pull={"epoch": 0, "tag": PULL["tag"]}),
    ],
)
def test_facts_outside_the_contract_are_refused(ops: Ops, review_once: dict[str, Any]) -> None:
    _task, session = ops.session()
    body = ops.request(session, "github.comment", review_once=review_once)
    response = ops.register(body, extensions=NOT_CONTRACT)
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")
    assert ops.desk.rows("SELECT count(*) FROM hub.operation") == [(0,)]


def test_the_refusal_comes_after_the_rights_and_before_the_limits_and_the_slot(ops: Ops) -> None:
    _task, session = ops.session()
    holder, _answer = ops.decide(session, dedupe="same")
    body = ops.request(session, "github.comment", dedupe="same", review_once=facts(posted=[held()]))
    assert ops.register(body).json() == REFUSED
    assert ops.slot_holder("same") == holder


def test_the_codes_and_the_interface_version() -> None:
    assert API == 3  # the runner sends `review_once` only to a hub with `limits.api` 3 or more
    assert frozenset(REVIEW_TYPES) == reviews.REVIEW_TYPES
    assert reviews.CODE == "review_duplicate"
    assert reviews.OUTDATED_CODE == "params_invalid"
    assert REVIEW_CODES[reviews.CODE] == reviews.OUTDATED_CODE  # what a guest without ADR-1145 gets as well


@pytest.mark.parametrize(
    ("op_type", "review_once", "code"),
    [
        ("github.comment", None, "params_invalid"),
        ("web.request", None, "params_invalid"),
        ("github.update_pull_request", None, None),
        ("github.comment", reviews.ReviewFacts(**facts(posted=[held()])), "review_duplicate"),
        ("github.comment", reviews.ReviewFacts(**facts(posted=[held(1)])), None),
        ("github.comment", reviews.ReviewFacts(**facts(posted=[held(None)])), "review_duplicate"),
        ("github.comment", reviews.ReviewFacts(**facts(defects=None, posted=[])), "review_duplicate"),
        ("github.comment", reviews.ReviewFacts(**facts(posted=None)), "review_duplicate"),
        (
            "github.comment",
            reviews.ReviewFacts(**facts("second", defects=2, blocks_merge=False, posted=[CLEARED])),
            None,
        ),
        ("github.comment", reviews.ReviewFacts(**facts("second", defects=2, posted=[CLEARED])), None),
        (
            "github.comment",
            reviews.ReviewFacts(**facts("second", defects=2, blocks_merge=True, posted=[CLEARED])),
            CODE,
        ),
        ("github.comment", reviews.ReviewFacts(**facts(blocks_merge=False, posted=[held(0, blocks_merge=True)])), CODE),
        ("github.comment", reviews.ReviewFacts.model_validate(NO_REVIEW), None),
    ],
)
def test_the_rule(op_type: str, review_once: reviews.ReviewFacts | None, code: str | None) -> None:
    """With `review.once` announced; without it, only the refusal of a registration without facts falls away."""
    assert reviews.refusal(op_type, review_once, announced=True) == code
    older = None if review_once is None else code
    assert reviews.refusal(op_type, review_once, announced=False) == older
