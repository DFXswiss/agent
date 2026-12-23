"""U-HUB-operations (ADR-1145): check H3b of `POST /v1/device/operations` - the hub refuses a review comment that
repeats a review of the same kind for the same head with the same result (defects, for Review 2 also blocks_merge),
or whose repetition it cannot
rule out, before anything is forwarded to a device, on the facts the device names in plaintext (`review_once`), and
every type that can write a review comment without them from a device that announced `review.once` (fail closed; a
device older than ADR-1145 comments as before, ADR-1145 as amended 2026-12-15); the refusal is recorded in the
operation rows and the audit. The incident of DFXswiss/agent#1105 (the same Review 1 of head 8379f042 posted twice,
30 seconds apart) is refused."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from agent_hub.device import features
from agent_hub.failover import sweep
from agent_hub.features import FINDING_CLASSES, Switches
from agent_hub.operations import jobs, reviews
from agent_hub.operations.device_state import API
from agent_hub.sessions.effects import Effects
from agent_runner.operations.pipeline import EXPIRY_S
from agent_runner.subagents.guest_features import REVIEW_CODES
from tests.platform import feature_switches
from tests.platform.hub.conftest import contracts_registry
from tests.platform.hub.operations.support import NO_IDENTITY, NO_REVIEW, NOT_CONTRACT, Ops, tag

ROOT = Path(__file__).resolve().parents[4]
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
    model: Any = KEEP,
) -> dict[str, Any]:
    named = (PULL if review else None) if pull is KEEP else pull
    found = {
        "review": review,
        "run": run,
        "head": head,
        "defects": defects,
        "blocks_merge": blocks_merge,
        "posted": posted,
        "pull": named,
    }
    return found if model is KEEP else {**found, "model": model}  # KEEP: a runner before `limits.api` 7 names none


def held(
    defects: int | None = 0, comment_id: int = FIRST, blocks_merge: bool | None = None, model: Any = KEEP
) -> dict[str, Any]:
    found = {"comment_id": comment_id, "defects": defects, "blocks_merge": blocks_merge}
    return found if model is KEEP else {**found, "model": model}


POLICY = "model-policy-5-2"
"""The base's `review2_model` (ADR-1153 decision 3) in these tests."""
OTHER = "model-other-5-5"


def decide(ops: Ops, session: str, op_type: str, review_once: object) -> tuple[str, dict[str, Any]]:
    body = ops.request(session, op_type, review_once=review_once)
    response = ops.register(body)
    assert response.status_code == 200, response.text
    return str(body["operation_id"]), dict(response.json())


REFUSED = {"state": "rejected", "error_code": "review_duplicate"}
CODE = "review_duplicate"
CLEARED = held(2, blocks_merge=True)
"""A posted blocking Review 2 of the head with two defects."""
CLASSES_OFF = feature_switches.without(FINDING_CLASSES)
CLASSES_ON = feature_switches.without()
classes_on = pytest.mark.parametrize("switches", [CLASSES_ON], ids=["finding-classes-on"])
"""The switch `finding_classes` on (ADR-2294): a Review 2 registers `merge_blockers` in place of `blocks_merge`."""


@pytest.fixture
def switches() -> Switches | None:
    """Every other feature on, `finding_classes` off: the rules of this module as before ADR-2294; `classes_on` marks
    the tests of the switch on."""
    return CLASSES_OFF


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


def models(ops: Ops) -> list[tuple[Any, ...]]:
    return [
        tuple(row)
        for row in ops.desk.rows(
            "SELECT operation_id::text, run, released_at IS NOT NULL, model FROM hub.review_claim"
            " ORDER BY created_at, operation_id"
        )
    ]


def test_the_review_2_of_the_policy_model_after_one_of_another_model_is_no_repetition(ops: Ops) -> None:
    """#1839 and #1841 (ADR-1145 as amended 2026-12-19): a head holds a defect-free Review 2 of another model; the
    Review 2 the base's `review2_model` asks for (ADR-1153 decision 3) has the same result, yet it is no repetition -
    for the posted reviews and for the claim of the earlier one, which is still live. The same model and result again
    is refused, by the posted review and by the claim."""
    _task, session = ops.session()
    earlier, answer = decide(ops, session, "github.comment", facts("second", model=OTHER, posted=[]))
    assert answer == {"state": "accepted"}
    posted = [held(model=OTHER)]
    owed, answer = decide(ops, session, "github.comment", facts("second", model=POLICY, posted=posted))
    assert answer == {"state": "accepted"}
    again = facts("second", model=POLICY, posted=[*posted, held(comment_id=FIRST + 1, model=POLICY)])
    assert decide(ops, session, "github.comment", again)[1] == REFUSED
    assert decide(ops, session, "github.comment", facts("second", model=POLICY, posted=[]))[1] == REFUSED
    assert models(ops) == [(earlier, "second", False, OTHER), (owed, "second", False, POLICY)]


@pytest.mark.parametrize(
    "review_once",
    [
        facts("second", model=POLICY, posted=[held()]),  # the posted review's model is not known (older runner)
        facts("second", model=POLICY, posted=[held(model=None)]),  # its lanes named no model alike
        facts("second", model=None, posted=[held(model=OTHER)]),  # the new review's model is not known
        facts("second", posted=[held(model=OTHER)]),  # a runner before `limits.api` 7 names no model
        facts("second", model=POLICY, posted=[held(model=POLICY)]),  # the same model and result
    ],
)
def test_a_review_2_whose_model_is_unknown_or_the_same_stays_a_repetition(
    ops: Ops, review_once: dict[str, Any]
) -> None:
    _task, session = ops.session()
    assert decide(ops, session, "github.comment", review_once)[1] == REFUSED


def test_a_live_claim_of_an_unknown_model_holds_every_model_and_the_reverse(ops: Ops) -> None:
    """The claim fails closed like the posted reviews: a live row whose model is unknown holds a Review 2 of any model
    with the same result, and a Review 2 of an unknown model is held by a live row of any model; another result is
    free."""
    _task, session = ops.session()
    unknown, answer = decide(ops, session, "github.comment", facts("second", model=None, posted=[]))
    assert answer == {"state": "accepted"}
    assert decide(ops, session, "github.comment", facts("second", model=POLICY, posted=[]))[1] == REFUSED
    other, answer = decide(ops, session, "github.comment", facts("second", model=POLICY, pull=OTHER_PULL, posted=[]))
    assert answer == {"state": "accepted"}
    assert decide(ops, session, "github.comment", facts("second", pull=OTHER_PULL, posted=[]))[1] == REFUSED
    fixed, answer = decide(ops, session, "github.comment", facts("second", defects=1, model=POLICY, posted=[]))
    assert answer == {"state": "accepted"}
    assert models(ops) == [
        (unknown, "second", False, None),
        (other, "second", False, POLICY),
        (fixed, "second", False, POLICY),
    ]


def test_a_review_1_ignores_the_model(ops: Ops) -> None:
    """Review 1's result is its `defects` alone: a model it or a posted Review 1 names changes nothing, and its claim
    names none."""
    _task, session = ops.session()
    assert decide(ops, session, "github.comment", facts(model=POLICY, posted=[held(model=OTHER)]))[1] == REFUSED
    first, answer = decide(ops, session, "github.comment", facts(model=POLICY, posted=[]))
    assert answer == {"state": "accepted"}
    assert decide(ops, session, "github.comment", facts(model=OTHER, posted=[]))[1] == REFUSED
    assert models(ops) == [(first, "first", False, None)]


def test_the_claim_s_model_is_bound_like_the_contract(ops: Ops) -> None:
    """The CHECK of `hub.review_claim.model`: only for Review 2, and only a model number of the contract's pattern."""
    _task, session = ops.session()
    decide(ops, session, "github.comment", facts("second", model=POLICY, posted=[]))
    for value in ("x" * 129, "bad model", ""):
        with pytest.raises(Exception, match="review_claim"):
            ops.desk.execute("UPDATE hub.review_claim SET model = %s", value)
    with pytest.raises(Exception, match="review_claim"):
        ops.desk.execute("UPDATE hub.review_claim SET run = 'first'")


def model_reads(ops: Ops) -> list[tuple[Any, ...]]:
    return [
        tuple(row)
        for row in ops.desk.rows(
            "SELECT operation_id::text, model, model_read FROM hub.review_claim ORDER BY created_at, operation_id"
        )
    ]


def unrecorded(ops: Ops, session: str) -> str:
    """A live Review 2 claim whose model was never recorded, as every row written before migration
    20261219191839_review_claim_model is (model null, `model_read` false): here registered by a runner before
    `limits.api` 7, which names no key `model`; the comment it posts names the model OTHER."""
    operation, answer = decide(ops, session, "github.comment", facts("second", posted=[]))
    assert answer == {"state": "accepted"}
    assert model_reads(ops) == [(operation, None, False)]
    return operation


OWED = facts("second", model=POLICY, posted=[held(model=OTHER)])
"""The owed Review 2 of the policy model; the runner read the earlier comment with its model OTHER."""


def test_the_settled_window_lies_above_the_runners_registration_window() -> None:
    """DFXswiss/agent#1842, Review 1 (second pass): a runner sends the registration built from the comments it read
    until the registration expires (`EXPIRY_S`, also after retries and a restart), so a claim whose model was never
    recorded may stop holding only after that window: else a registration whose facts predate that claim's comment
    could arrive after `SETTLED` and post the same Review 2 twice."""
    assert timedelta(seconds=EXPIRY_S) < reviews.SETTLED


def test_a_succeeded_claim_whose_model_was_never_recorded_frees_the_owed_review_2(ops: Ops) -> None:
    """DFXswiss/agent#1842, Review 1 (the backfill): a succeeded claim is never released, and every claim written
    before the hub recorded models names none. Once its operation succeeded `SETTLED` ago its comment is on GitHub and
    in `posted`, so it no longer holds a Review 2 of a known model - the owed one of the policy model passes, and the
    posted review decides as ever (#1639, DFXswiss/app#2279)."""
    _task, session = ops.session()
    earlier = unrecorded(ops, session)
    ops.finish(earlier, "succeeded")
    ops.hub.clock.advance(reviews.SETTLED.total_seconds())
    owed, answer = decide(ops, session, "github.comment", OWED)
    assert answer == {"state": "accepted"}
    assert model_reads(ops) == [(earlier, None, False), (owed, POLICY, True)]
    # the posted review of the policy model, and the live claim of it, still refuse the same again
    again = facts("second", model=POLICY, posted=[held(model=OTHER), held(comment_id=FIRST + 1, model=POLICY)])
    assert decide(ops, session, "github.comment", again)[1] == REFUSED
    assert decide(ops, session, "github.comment", facts("second", model=POLICY, posted=[]))[1] == REFUSED
    # a review of an unknown model stays held by the unrecorded row (fail closed)
    assert decide(ops, session, "github.comment", facts("second", model=None, posted=[]))[1] == REFUSED
    assert decide(ops, session, "github.comment", facts("second", posted=[]))[1] == REFUSED


@pytest.mark.parametrize("state", ["accepted", "executing", "succeeded just now"])
def test_an_unrecorded_claim_whose_operation_has_not_settled_holds_every_model(ops: Ops, state: str) -> None:
    """The race stays closed: while the operation of an unrecorded claim is pending or executing - or succeeded less
    than `SETTLED` ago, so the runner of the new review may have read the comments before that comment was posted -
    it holds a Review 2 of every model."""
    _task, session = ops.session()
    earlier = unrecorded(ops, session)
    if state == "executing":
        assert ops.step(earlier, "executing")[0][1] == "ok"
    elif state != "accepted":
        ops.finish(earlier, "succeeded")
        ops.hub.clock.advance(reviews.SETTLED.total_seconds() - 1)
    assert decide(ops, session, "github.comment", OWED)[1] == REFUSED
    assert decide(ops, session, "github.comment", facts("second", model=POLICY, posted=[]))[1] == REFUSED


@pytest.mark.parametrize(("model", "read"), [(None, True), (POLICY, True)])
def test_a_succeeded_claim_with_unknown_lanes_or_the_same_model_holds(ops: Ops, model: str | None, read: bool) -> None:
    """A claim whose registration named the key `model` keeps the rule of `other_model` after its operation succeeded:
    null there means the lanes named no model alike and holds every model; a known model holds the same model."""
    _task, session = ops.session()
    earlier, answer = decide(ops, session, "github.comment", facts("second", model=model, posted=[]))
    assert answer == {"state": "accepted"}
    assert model_reads(ops) == [(earlier, model, read)]
    ops.finish(earlier, "succeeded")
    ops.hub.clock.advance(reviews.SETTLED.total_seconds() * 10)
    assert decide(ops, session, "github.comment", facts("second", model=POLICY, posted=[]))[1] == REFUSED


def test_a_known_model_is_always_read(ops: Ops) -> None:
    """The CHECK `review_claim_model_read`: a row that names a model was written from a registration that named it."""
    _task, session = ops.session()
    decide(ops, session, "github.comment", facts("second", model=POLICY, posted=[]))
    with pytest.raises(Exception, match="review_claim_model_read"):
        ops.desk.execute("UPDATE hub.review_claim SET model_read = false")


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
        facts("second", model="bad model", posted=[]),  # a model outside the pattern
        facts("second", model="x" * 129, posted=[]),  # a model too long
        facts("second", model=7, posted=[]),
        facts("second", model=POLICY, posted=[held(model="")]),
        facts("second", model=POLICY, posted=[held(model="m" * 129)]),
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
    assert API >= 3  # the runner sends `review_once` only to a hub with `limits.api` 3 or more
    assert API >= 7  # and the model of a Review 2 only to a hub with 7 or more (ADR-1145 as amended 2026-12-19)
    schema = json.loads((ROOT / "contracts/api/device-operations.request.json").read_text())
    (passed,) = [branch for branch in schema["oneOf"] if branch["properties"]["local_check"].get("const") == "passed"]
    shapes = [ref["$ref"] for ref in passed["properties"]["review_once"]["anyOf"]]
    assert shapes == ["#/$defs/review_once_flag", "#/$defs/review_once_count"]  # ADR-2294: one shape per signal
    defs = schema["$defs"]
    for shape, signal in (("review_once_flag", "blocks_merge"), ("review_once_count", "merge_blockers")):
        review_once = defs[shape]["properties"]
        assert review_once["posted"]["anyOf"][0]["items"]["anyOf"] == [
            {"$ref": "#/$defs/review_posted_flag"},
            {"$ref": "#/$defs/review_posted_count"},
        ]
        assert signal in defs[shape]["required"]
        assert "model" not in defs[shape]["required"]  # an older runner stays valid
        assert review_once["model"]["anyOf"][0]["pattern"] == reviews.MODEL_PATTERN
    for posted in ("review_posted_flag", "review_posted_count"):
        assert defs[posted]["properties"]["model"]["anyOf"][0]["pattern"] == reviews.MODEL_PATTERN
        assert "model" not in defs[posted]["required"]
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
        # ADR-1145 as amended 2026-12-19 (#1839, #1841): a Review 2 of another known model is no repetition
        ("github.comment", reviews.ReviewFacts(**facts("second", model=POLICY, posted=[held(model=OTHER)])), None),
        ("github.comment", reviews.ReviewFacts(**facts("second", model=POLICY, posted=[held(model=POLICY)])), CODE),
        ("github.comment", reviews.ReviewFacts(**facts("second", model=POLICY, posted=[held()])), CODE),
        ("github.comment", reviews.ReviewFacts(**facts("second", model=None, posted=[held(model=OTHER)])), CODE),
        ("github.comment", reviews.ReviewFacts(**facts(model=POLICY, posted=[held(model=OTHER)])), CODE),
        ("github.comment", reviews.ReviewFacts(**facts("second", model=POLICY, posted=[held(1, model=POLICY)])), None),
        (
            "github.comment",
            reviews.ReviewFacts(**facts("second", model=POLICY, posted=[held(None, model=OTHER)])),
            CODE,
        ),
    ],
)
def test_the_rule(op_type: str, review_once: reviews.ReviewFacts | None, code: str | None) -> None:
    """With `review.once` announced; without it, only the refusal of a registration without facts falls away."""
    assert reviews.refusal(op_type, review_once, announced=True) == code
    older = None if review_once is None else code
    assert reviews.refusal(op_type, review_once, announced=False) == older


# --- the switch `finding_classes` (ADR-2294): `merge_blockers` in place of `blocks_merge` -----------------------------


def counted(
    run: str | None = "second", defects: int | None = 0, merge_blockers: Any = 0, posted: Any = None, **changes: Any
) -> dict[str, Any]:
    """`review_once` of a review whose block carries the count of merge blockers in place of `blocks_merge`."""
    found = facts(run, defects=defects, posted=posted, **changes)
    kept = {name: value for name, value in found.items() if name != "blocks_merge"}
    return {**kept, "merge_blockers": merge_blockers}


def held_counted(defects: int | None = 0, merge_blockers: int | None = 0, comment_id: int = FIRST) -> dict[str, Any]:
    """A posted review whose block carries the count of merge blockers."""
    return {"comment_id": comment_id, "defects": defects, "merge_blockers": merge_blockers}


OUTDATED = "params_invalid"


@pytest.mark.parametrize(
    ("review_once", "off", "on"),
    [
        # a Review 2 that names blocks_merge: as before with the switch off, another shape with it on
        (facts("second", defects=2, blocks_merge=True, posted=[]), None, OUTDATED),
        (counted(defects=2, merge_blockers=2, posted=[]), OUTDATED, None),
        (facts(posted=[]), None, None),  # Review 1 names blocks_merge null in both states
        (facts(posted=None, review=False, run=None, head=None, defects=None), None, None),  # no review
        (counted("first", merge_blockers=None, posted=[]), OUTDATED, None),
        (counted("first", posted=[held_counted()]), OUTDATED, CODE),  # Review 1: its defects alone, either shape
        # the result of a Review 2 with the count: its defects, which the count equals
        (counted(defects=2, merge_blockers=2, posted=[held_counted(2, 2)]), OUTDATED, CODE),
        (counted(defects=2, merge_blockers=0, posted=[]), OUTDATED, OUTDATED),  # a count unequal to the defects
        (counted(defects=2, merge_blockers=2, posted=[held_counted(2, 0)]), OUTDATED, None),  # the guard reads none
        (counted(merge_blockers=None, posted=[held_counted(0, None)]), OUTDATED, CODE),  # an unknown count: null
        (counted(posted=[held_counted(0, None)]), OUTDATED, CODE),  # a posted unknown count
        (counted(posted=[held(0)]), OUTDATED, CODE),  # schema v1 (blocks_merge null): read in both states
        # Review 2 of #2294 at 66749ee9 (D1): a posted review of the other shape is left out, so the switch turning on
        # or off on an unchanged head strands no review
        (counted(posted=[held(0, blocks_merge=False)]), OUTDATED, None),
        (counted(defects=2, merge_blockers=2, posted=[held(2, blocks_merge=True)]), OUTDATED, None),
        (facts("second", defects=2, blocks_merge=False, posted=[held_counted(2, 2)]), None, OUTDATED),
        (facts("second", blocks_merge=False, posted=[held_counted(), held(0, blocks_merge=False)]), CODE, OUTDATED),
    ],
)
def test_the_shape_of_the_merge_signal_follows_the_switch(
    review_once: dict[str, Any], off: str | None, on: str | None
) -> None:
    """Review 2 of #2294 (D1): with the switch off a registration names `blocks_merge` as before, and one that names
    `merge_blockers` is refused with `OUTDATED_CODE`; with it on a Review 2 names `merge_blockers` in place of
    `blocks_merge`, equal to its `defects`, which are its result. A posted review of either shape is valid; only one
    the guard reads in the switch's state is compared (`reviews.readable`)."""
    found = reviews.ReviewFacts(**review_once)
    assert reviews.refusal("github.comment", found, announced=True) == off  # off is the default
    assert reviews.refusal("github.comment", found, announced=True, classes=False) == off
    assert reviews.refusal("github.comment", found, announced=True, classes=True) == on


@pytest.mark.parametrize(
    "review_once",
    [
        {**facts("second", posted=[]), "merge_blockers": 0},  # both signals
        {k: v for k, v in counted(posted=[]).items() if k != "merge_blockers"},  # neither
        counted(merge_blockers=-1, posted=[]),
        counted(merge_blockers=True, posted=[]),
        counted(merge_blockers="0", posted=[]),
        counted(posted=[{**held_counted(), "blocks_merge": True}]),  # a posted review with both
        counted(posted=[held_counted(merge_blockers=-1)]),
    ],
)
@pytest.mark.parametrize("switches", [CLASSES_OFF, CLASSES_ON], ids=["finding-classes-off", "finding-classes-on"])
def test_facts_with_both_signals_or_none_are_outside_the_contract(ops: Ops, review_once: dict[str, Any]) -> None:
    """Exactly one of `blocks_merge` and `merge_blockers` (the contract's two shapes), in both states of the switch."""
    _task, session = ops.session()
    body = ops.request(session, "github.comment", review_once=review_once)
    response = ops.register(body, extensions=NOT_CONTRACT)
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")
    assert ops.desk.rows("SELECT count(*) FROM hub.operation") == [(0,)]


@classes_on
def test_with_the_switch_on_a_review_2_registers_its_count_of_merge_blockers(ops: Ops) -> None:
    """With the switch on: a Review 2 with 2 merge blockers, then one of the same head with none (its defects fixed in
    the review), are two results; the second again is refused, also against the claim, which keeps `blocks_merge` null
    for a review with the count (its `defects` are its result, no new column); a Review 2 that names `blocks_merge` - a
    runner before ADR-2294 - is refused with `params_invalid`; a Review 1 registers as before."""
    _task, session = ops.session()
    blocking, answer = decide(ops, session, "github.comment", counted(defects=2, merge_blockers=2, posted=[]))
    assert answer == {"state": "accepted"}
    posted = [held_counted(2, 2)]
    clearing, answer = decide(ops, session, "github.comment", counted(defects=0, merge_blockers=0, posted=posted))
    assert answer == {"state": "accepted"}
    again = counted(defects=0, merge_blockers=0, posted=[*posted, held_counted(0, 0, comment_id=FIRST + 1)])
    assert decide(ops, session, "github.comment", again)[1] == REFUSED
    assert decide(ops, session, "github.comment", counted(defects=0, merge_blockers=0, posted=[]))[1] == REFUSED
    assert claims(ops, flag=True) == [
        (blocking, "second", 2, False, None),
        (clearing, "second", 0, False, None),
    ]
    older, answer = decide(ops, session, "github.comment", facts("second", defects=1, blocks_merge=True, posted=[]))
    assert answer == {"state": "rejected", "error_code": OUTDATED}
    assert ops.operation(older)[:2] == ("rejected", OUTDATED)
    first, answer = decide(ops, session, "github.comment", facts(posted=[]))
    assert answer == {"state": "accepted"}
    assert claims(ops, flag=True)[-1] == (first, "first", 0, False, None)


def stand_for(ops: Ops, operation: str, flag: bool | None) -> None:
    """The live claim of `operation` as the switch's other state wrote it on the same head (`reviews.result_flag`):
    `blocks_merge` false for a Review 2 of the older shape, null for one with the count. A hub's switches are fixed per
    test hub, so the claim of the earlier state is written in place."""
    ops.desk.execute("UPDATE hub.review_claim SET blocks_merge = %s WHERE operation_id = %s", flag, UUID(operation))


@classes_on
def test_the_switch_turned_on_strands_no_review_2_of_an_unchanged_head(ops: Ops) -> None:
    """Review 2 of #2294 at 66749ee9 (D1), activation: while the switch was off, a Review 2 with 0 defects and
    `blocks_merge` false was posted and claimed; the switch turns on, the head stays. The guard no longer reads that
    comment, so its replacement with the count and the same result is owed: the posted comment is left out
    (`reviews.readable`) and its live claim (`blocks_merge` false) holds no review with the count (null). The
    replacement posted, the same again is refused - by the posted comment and, while not yet posted, by its claim."""
    _task, session = ops.session()
    earlier, answer = decide(ops, session, "github.comment", counted(posted=[]))
    assert answer == {"state": "accepted"}
    stand_for(ops, earlier, False)
    legacy = held(0, blocks_merge=False)
    replacement, answer = decide(ops, session, "github.comment", counted(posted=[legacy]))
    assert answer == {"state": "accepted"}
    duplicate = counted(posted=[legacy, held_counted(0, 0, comment_id=FIRST + 1)])
    assert decide(ops, session, "github.comment", duplicate)[1] == REFUSED
    assert decide(ops, session, "github.comment", counted(posted=[legacy]))[1] == REFUSED
    assert claims(ops, flag=True) == [
        (earlier, "second", 0, False, False),
        (replacement, "second", 0, False, None),
    ]


def test_the_switch_turned_off_strands_no_review_2_of_an_unchanged_head(ops: Ops) -> None:
    """Review 2 of #2294 at 66749ee9 (D1), deactivation: while the switch was on, a Review 2 with 0 defects and
    `merge_blockers` 0 was posted and claimed; the switch turns off, the head stays. The guard no longer reads a block
    with the count, so its replacement with `blocks_merge` false is owed: the posted comment is left out - it no longer
    makes the replacement's facts invalid - and its live claim (null) holds no review of the older shape (false). The
    replacement posted, the same again is refused - by the posted comment and, while not yet posted, by its claim."""
    _task, session = ops.session()
    legacy = facts("second", blocks_merge=False, posted=[])
    earlier, answer = decide(ops, session, "github.comment", legacy)
    assert answer == {"state": "accepted"}
    stand_for(ops, earlier, None)
    count = held_counted(0, 0)
    replacement, answer = decide(ops, session, "github.comment", {**legacy, "posted": [count]})
    assert answer == {"state": "accepted"}
    duplicate = {**legacy, "posted": [count, held(0, FIRST + 1, blocks_merge=False)]}
    assert decide(ops, session, "github.comment", duplicate)[1] == REFUSED
    assert decide(ops, session, "github.comment", {**legacy, "posted": [count]})[1] == REFUSED
    assert claims(ops, flag=True) == [
        (earlier, "second", 0, False, None),
        (replacement, "second", 0, False, False),
    ]


def test_with_the_switch_off_a_count_of_merge_blockers_is_refused(ops: Ops) -> None:
    """The module's own switches (`finding_classes` off): a registration that names `merge_blockers` is refused with
    `params_invalid` and claims nothing, as a shape the hub does not take yet."""
    _task, session = ops.session()
    operation, answer = decide(ops, session, "github.comment", counted(defects=0, merge_blockers=0, posted=[]))
    assert answer == {"state": "rejected", "error_code": OUTDATED}
    assert ops.operation(operation)[:2] == ("rejected", OUTDATED)
    assert claims(ops) == []
