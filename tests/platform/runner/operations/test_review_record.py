"""U-RUN-operations (docs/platform/pull-request-records.md, "How a review is recorded"): the runner's side of check
H3f - the hub's answer `review_record` read from an accepted and a rejected registration, the session's sentence of each
reason, what the pipeline keeps of an accepted answer and the field the verdict's result names from it. The hub's side
and the round trip through the hub are tested in `tests/platform/hub/operations/test_review_records.py`."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.operations import failures, pipeline, register
from agent_runner.operations import review_record as record

TYPE = "review.verdict"


def test_the_answer_of_an_accepted_registration() -> None:
    """An accepted answer names the stored record, the reason the hub stored none (`not_core`, `not_kept`: the verdict
    stands), or nothing; anything out of form is no decision."""
    assert record.parse({"accepted": True}) == (True, None)
    assert record.parse({"refused": "not_core"}) == (False, "not_core")
    assert record.parse({"refused": "a_later_reason"}) == (False, "a_later_reason")  # a later hub's reason is taken
    assert record.parse(None) == (False, None)
    for bad in ({"accepted": False}, {"accepted": True, "x": 1}, {"refused": "Not-A-Reason"}, "yes", 5):
        with pytest.raises(ValueError, match="decision"):
            record.parse(bad)
    decided = register.parse_decision({"state": "accepted", "review_record": {"refused": "not_kept"}})
    assert (decided.state, decided.review_record, decided.record_refused) == ("accepted", False, "not_kept")
    decided = register.parse_decision({"state": "accepted", "review_record": {"accepted": True}})
    assert (decided.review_record, decided.record_refused) == (True, None)


def test_the_answer_of_a_rejection() -> None:
    """A rejection names its reason; a reason of a later hub is taken and worded generically, only an answer out of
    form is no decision."""
    assert record.parse_refused({"refused": "stale_head"}) == "stale_head"
    assert record.parse_refused(None) is None
    assert record.parse_refused({"refused": "a_later_reason"}) == "a_later_reason"
    out_of_form: tuple[object, ...] = (
        {"refused": "Not-A-Reason"},
        {"refused": ""},
        {"refused": 5},
        {"refused": "x", "y": 1},
        {"accepted": True},
        "x",
    )
    for value in out_of_form:
        with pytest.raises(ValueError, match="decision"):
            record.parse_refused(value)
    decided = register.parse_decision(
        {"state": "rejected", "error_code": "params_invalid", "review_record": {"refused": "harm_missing"}}
    )
    found = (decided.state, decided.error_code, decided.record_refused)
    assert found == ("rejected", "params_invalid", "harm_missing")


def test_every_reason_has_its_sentence() -> None:
    for reason in record.REFUSED_SENTENCES:
        assert record.message(reason).startswith(f"review_record={reason}: ")
    assert record.message("a_later_reason") == f"review_record=a_later_reason: {record.UNKNOWN_SENTENCE}"
    assert "stays a comment" in record.message("not_core")
    # Review 2 of #2364, D3: the runner does not know whether records decide, so `not_kept` names what happened and
    # leaves the next step to the session rules (section "Review records" / "Where records decide")
    assert record.message("not_kept").endswith("so it stored no review record; the session rules say what follows.")
    assert "stays a comment" not in record.message("not_kept")


def test_a_refusal_of_h3f_fails_the_verdict_with_its_sentence() -> None:
    """The pipeline's error of a rejection the hub decided (`Pipeline._refusal`): a refusal of H3f names the reason's
    sentence, not the generic reason of the code."""
    op = SimpleNamespace(type=TYPE, params={"repo": "invented-org/invented-core", "number": 7}, checked=None)
    decision = register.Decision("rejected", error_code="params_invalid", record_refused="stale_head")
    error = pipeline.Pipeline._refusal(cast(Any, None), cast(Any, op), decision)
    assert error == {"code": "params_invalid", "message": record.message("stale_head")}
    plain = register.Decision("rejected", error_code="params_invalid")
    assert pipeline.Pipeline._refusal(cast(Any, None), cast(Any, op), plain)["message"] != error["message"]


def test_a_refused_review_comment_names_the_neutral_reason_of_its_code() -> None:
    """A review comment the hub refuses with `params_invalid` without the flag `review_ended` names the neutral reason
    of the code (`hub_reason`): the hub's end of the comment while `records_decide` is on (`reviews.ended`, answered
    without the flag to a device that did not announce `review.ended`, or by an older hub) and its refusal of a merge
    signal of the wrong shape in either state of the switch (`reviews.shaped`) carry the same code and facts, so the
    runner never guesses the end from them."""
    head = "a" * 40
    pull = {"epoch": 1, "tag": "t" * 43}
    first = {"review": True, "run": "first", "head": head, "defects": 0, "blocks_merge": None}
    second = {"review": True, "run": "second", "head": head, "defects": 1}
    cases = (
        first,  # a clean Review 1: the facts of a comment the hub ends while `records_decide` is on
        {**second, "blocks_merge": False},  # a Review 2 of the old shape while `finding_classes` is on
        {**second, "merge_blockers": 1},  # a Review 2 of the new shape while `finding_classes` is off
    )
    neutral = failures.hub_reason("github.comment", "rejected", "params_invalid")
    assert "review.verdict" not in neutral
    params = {"repo": "invented-org/invented-core", "number": 7}
    for facts in cases:
        checked = {"data": {"review_once": {**facts, "posted": [], "pull": pull}}}
        op = SimpleNamespace(type="github.comment", params=params, checked=checked)
        decision = register.Decision("rejected", error_code="params_invalid")
        error = pipeline.Pipeline._refusal(cast(Any, None), cast(Any, op), decision)
        assert error == {"code": "params_invalid", "message": neutral}


@pytest.mark.parametrize("op_type", ["github.comment", "web.request"])
def test_a_review_comment_the_hub_says_it_ended_names_the_record(op_type: str) -> None:
    """The hub's flag `review_ended` (contracts/changes/PULL-RECORDS-REVIEW-ENDED.md) and only it makes the runner name
    `review.verdict`, for `github.comment` and `web.request` alike; another type with the flag keeps the reason of its
    code."""
    params = {"repo": "invented-org/invented-core", "number": 7}
    op = SimpleNamespace(type=op_type, params=params, checked=None)
    ended = register.Decision("rejected", error_code="params_invalid", review_ended=True)
    error = pipeline.Pipeline._refusal(cast(Any, None), cast(Any, op), ended)
    assert error == {"code": "params_invalid", "message": failures.REVIEW_ENDED}
    assert "review.verdict" in failures.REVIEW_ENDED
    other = SimpleNamespace(type="task.set_title", params={}, checked=None)
    found = pipeline.Pipeline._refusal(cast(Any, None), cast(Any, other), ended)["message"]
    assert found == failures.hub_reason("task.set_title", "rejected", "params_invalid")


def test_the_flag_review_ended_of_a_refusal() -> None:
    """`review_ended` is read from a refusal as the contract's const true, only on a rejection `params_invalid` (check
    H3b); absent it is no end, any other value, the flag on another refusal or on an accepted answer is no decision."""
    decided = register.parse_decision({"state": "rejected", "error_code": "params_invalid", "review_ended": True})
    assert (decided.state, decided.error_code, decided.review_ended) == ("rejected", "params_invalid", True)
    plain = register.parse_decision({"state": "rejected", "error_code": "params_invalid"})
    assert plain.review_ended is False
    for bad in (
        {"state": "rejected", "error_code": "params_invalid", "review_ended": False},
        {"state": "rejected", "error_code": "params_invalid", "review_ended": "true"},
        {"state": "accepted", "review_ended": True},
        {"state": "denied", "error_code": "rights_denied", "review_ended": True},
        {"state": "denied", "error_code": "params_invalid", "review_ended": True},
        {"state": "rejected", "error_code": "review_duplicate", "review_ended": True},
    ):
        with pytest.raises(ValueError, match="decision"):
            register.parse_decision(bad)


def test_the_verdicts_result_names_what_the_hub_decided() -> None:
    """What the pipeline keeps of an accepted answer (`_answered`) and the field the verdict's result names from it
    (`review_record.result`): the stored record, or the reason with its sentence; nothing without a decision of H3f, for
    another type or a kept value out of form."""
    verdict = SimpleNamespace(type=TYPE)
    stored = register.Decision("accepted", review_record=True)
    unstored = register.Decision("accepted", record_refused="not_core")
    kept = pipeline._answered(cast(Any, verdict), stored)
    assert kept == {"review_record": {"accepted": True}}
    assert record.result(kept) == {"review_record": {"accepted": True}}
    kept = pipeline._answered(cast(Any, verdict), unstored)
    assert kept == {"review_record": {"refused": "not_core"}}
    assert record.result(kept) == {"review_record": {"refused": "not_core", "message": record.message("not_core")}}
    assert pipeline._answered(cast(Any, verdict), register.Decision("accepted")) == {}
    assert pipeline._answered(cast(Any, SimpleNamespace(type="github.comment")), stored) == {}
    assert record.result(None) == {}
    assert record.result({}) == {}
    assert record.result({"review_record": "yes"}) == {}
