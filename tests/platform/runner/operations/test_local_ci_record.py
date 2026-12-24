"""U-RUN-operations (docs/platform/pull-request-records.md, "The local CI record"): the runner's side of check H3g in
its three states - the hub's answer `local_ci_record` of an accepted and a rejected registration, what the pipeline
keeps of it, the field the comment's result names, the sentence of a refusal while the record alone counts and the
flags of the kind (`limits.local_ci_record`, `limits.local_ci_decides`) the runner follows. The hub's
side and the round trip through the hub are tested in `tests/platform/hub/operations/test_local_ci_records.py`."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.operations import local_ci_record as record
from agent_runner.operations import pipeline, record_kinds, register

TYPE = "github.comment"


def test_the_answers_of_an_accepted_registration() -> None:
    """`pull_records`: stored or refused beside the comment; `records_decide`: stored alone, no comment posted."""
    assert record.parse({"accepted": True}) == (True, None)
    assert record.parse({"accepted": True, "post": False}) == (True, None)
    assert record.parse({"refused": "stale_head"}) == (False, "stale_head")
    assert record.parse(None) == (False, None)
    for value in ({"accepted": True, "post": True}, {"accepted": False}, {"refused": "Not A Reason"}, "x"):
        with pytest.raises(ValueError, match="decision"):
            record.parse(value)
    alone = register.parse_decision({"state": "accepted", "local_ci_record": {"accepted": True, "post": False}})
    assert (alone.ci_record, alone.ci_refused, alone.ci_alone) == (True, None, True)
    beside = register.parse_decision({"state": "accepted", "local_ci_record": {"accepted": True}})
    assert (beside.ci_record, beside.ci_alone) == (True, False)


def test_a_rejection_names_its_reason_while_the_record_alone_counts() -> None:
    decided = register.parse_decision(
        {"state": "rejected", "error_code": "params_invalid", "local_ci_record": {"refused": "not_linked"}}
    )
    assert (decided.state, decided.error_code, decided.ci_refused) == ("rejected", "params_invalid", "not_linked")
    op = SimpleNamespace(type=TYPE, params={"repo": "invented-org/invented-core", "number": 7}, checked=None)
    error = pipeline.Pipeline._refusal(cast(Any, None), cast(Any, op), decided)
    assert error == {"code": "params_invalid", "message": record.refusal("not_linked")}
    assert error["message"].endswith(record.ALONE_SENTENCE)
    other = SimpleNamespace(type="review.verdict", params={}, checked=None)
    assert pipeline.Pipeline._refusal(cast(Any, None), cast(Any, other), decided)["message"] != error["message"]


def test_what_the_pipeline_keeps_and_the_result_names() -> None:
    comment = cast(Any, SimpleNamespace(type=TYPE))
    alone = pipeline._answered(comment, register.Decision("accepted", ci_record=True, ci_alone=True))
    assert alone == {"local_ci_record": {"accepted": True, "post": False}}
    assert record.alone(alone)
    assert record.result(alone) == {"local_ci_record": {"accepted": True, "posted": False}}
    beside = pipeline._answered(comment, register.Decision("accepted", ci_record=True))
    assert not record.alone(beside)
    assert record.result(beside) == {"local_ci_record": {"accepted": True}}
    refused = pipeline._answered(comment, register.Decision("accepted", ci_refused="not_core"))
    assert record.result(refused) == {"local_ci_record": {"refused": "not_core", "message": record.message("not_core")}}
    assert pipeline._answered(comment, register.Decision("accepted")) == {}
    assert not record.alone(None)
    assert record.result({"local_ci_record": "out of form"}) == {}


def test_the_facts_go_only_to_a_hub_that_publishes_the_flag_of_the_kind() -> None:
    """`limits.local_ci_record` true (the hub's `pull_records` and `pull_records_local_ci` on) and API 13: the runner
    names the facts; the flag absent, false or not exactly true, or an older API: it names nothing, as before."""
    assert record.hub_takes({"limits": {"api": 13, "local_ci_record": True}})
    assert record.hub_takes({"limits": {"api": 14, "local_ci_record": True, "local_ci_decides": False}})
    refused: list[dict[str, Any] | None] = [
        None,
        {},
        {"limits": {"api": 13}},  # an older hub of API 13: the flag absent
        {"limits": {"api": 13, "local_ci_record": False, "local_ci_decides": False}},  # a switch off
        {"limits": {"api": 13, "local_ci_record": 1}},  # not exactly true
        {"limits": {"api": 12, "local_ci_record": True}},
        {"limits": {"api": True, "local_ci_record": True}},
    ]
    for desired in refused:
        assert not record.hub_takes(desired), desired


def test_the_flags_of_the_kinds_of_record() -> None:
    """`record_kinds`: each flag counts only when exactly true; `take` keeps `<kind>_decides` of the newest state."""
    on = {"limits": {"local_ci_record": True, "local_ci_decides": True}}
    assert (record_kinds.stored(on, "local_ci"), record_kinds.decides(on, "local_ci")) == (True, True)
    stored_only = {"limits": {"local_ci_record": True, "local_ci_decides": False}}
    assert record_kinds.stored(stored_only, "local_ci")
    assert not record_kinds.decides(stored_only, "local_ci")
    off_states: list[dict[str, Any] | None] = [
        None,
        {},
        {"limits": None},
        {"limits": {"local_ci_record": "true", "local_ci_decides": 1}},
    ]
    for off in off_states:
        assert not record_kinds.stored(off, "local_ci"), off
        assert not record_kinds.decides(off, "local_ci"), off
    try:
        record_kinds.take(on)
        assert record_kinds.held("local_ci")
        record_kinds.take(None)
        assert record_kinds.held("local_ci")
        record_kinds.take(stored_only)
        assert not record_kinds.held("local_ci")
        assert not record_kinds.held("review")
    finally:
        record_kinds.take({})
