"""U-RUN-operations (docs/platform/pull-request-records.md, "How a review is recorded"): the runner's side of check
H3f - the hub's answer `review_record` read from an accepted and a rejected registration, the session's sentence of each
reason, what the pipeline keeps of an accepted answer and the field the verdict's result names from it. The hub's side
and the round trip through the hub are tested in `tests/platform/hub/operations/test_review_records.py`. Beside it, the
reason of a review comment the hub refuses with `params_invalid` (check H3b: its end, or a merge signal of the wrong
shape, ADR-2294), which names the field to change and an outdated runner only without facts."""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.github import review_once
from agent_runner.operations import failures, pipeline, record_fields, register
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


def test_an_unreported_read_keeps_the_reason_and_asks_for_no_further_read() -> None:
    """The reason stays the hub's `not_reviewer`; the step is the same verdict later, never another read."""
    said = record.unreported()
    assert said.startswith("review_record=not_reviewer: ")
    assert failures.message_text(said) == said  # printable ASCII, at most 1024 characters
    assert "Do not read the pull request again" in said
    assert "give the same verdict again in a few minutes" in said
    assert "Read it once" not in said
    assert "Read it once with github.get_pull_request" in record.message(record.NOT_REVIEWER)


def test_a_reason_names_what_the_hub_named_beside_it() -> None:
    """ADR-4405: `other_task` names the task the pull request belongs to and `stale_head` the head the hub keeps, each
    with the next step; an older hub names neither, and a field out of form is no decision."""
    task, head = "01a2825c-3cb1-7ad8-a871-9c5cbf0cf70c", "b" * 40
    told = record.message("other_task", record.names({"refused": "other_task", "task_id": task}))
    assert f"belongs to the task {task}" in told
    assert "have a session of that task give the verdict" in told
    assert "belongs to another task" in record.message("other_task")
    assert f"keeps the head {head}" in record.message("stale_head", {"head_sha": head})
    assert "github.get_pull_request" in record.message("stale_head")
    assert "keeps another head" in record.message("stale_head")
    # the kept head may be one a registration named after the read that decided
    assert "read from GitHub after" not in record.message("stale_head")
    assert "keeps no row" not in told
    assert record.parse_refused({"refused": "other_task", "task_id": task}) == "other_task"
    assert record.names({"accepted": True}) == record.names(None) == {}
    with pytest.raises(ValueError, match="decision"):
        record.parse_refused({"refused": "other_task", "task_id": "nope"})
    stale = {"refused": "stale_head", "head_sha": head}
    decided = register.parse_decision({"state": "rejected", "error_code": "params_invalid", "review_record": stale})
    op = SimpleNamespace(type=TYPE, params={"repo": "invented-org/invented-core", "number": 7}, checked=None)
    error = pipeline.Pipeline._refusal(cast(Any, None), cast(Any, op), decided)
    assert error["message"] == record.message("stale_head", {"head_sha": head})


def test_a_head_the_hub_has_not_seen_names_the_kept_head_and_the_step_that_works() -> None:
    """ADR-4405: `head_not_seen` never says that the head is outdated, names the kept one, that nothing was stored and
    the read after which the same verdict is decided anew; the pipeline's error carries exactly that sentence."""
    head = "b" * 40
    answer = {"refused": "head_not_seen", "head_sha": head}
    decided = register.parse_decision({"state": "rejected", "error_code": "params_invalid", "review_record": answer})
    assert (decided.record_refused, decided.record_named) == ("head_not_seen", {"head_sha": head})
    op = SimpleNamespace(type=TYPE, params={"repo": "invented-org/invented-core", "number": 7}, checked=None)
    said = str(pipeline.Pipeline._refusal(cast(Any, None), cast(Any, op), decided)["message"])
    assert said == record.message("head_not_seen", {"head_sha": head})
    for part in (
        f"keeps the head {head}",
        "not known to be outdated",
        "nothing is stored",
        "github.get_pull_request, at least five minutes after its last push through the platform",
        "give the same verdict again",
    ):
        assert part in said, part
    assert "keeps another head" in record.message("head_not_seen")
    assert "newer head" not in said


def test_a_visual_record_asks_for_the_details_only_of_a_hub_that_takes_them() -> None:
    changed = {"status": "modified", "path": "web/a.png", "sha": "c" * 40}
    params = {"repo": "invented-org/invented-core", "number": 7, "head_sha": "a" * 40, "outcome": "passed"}
    params["visual"] = {"base_sha": "b" * 40, "defects": 0, "files": [changed]}
    for api, details in ((record.HUB_READ - 1, None), (record.HUB_READ, True)):
        taken = record_fields.taken({"limits": {"api": api}})
        found = record_fields.fields(TYPE, params, taken)
        assert set(found) == {"visual_record"}
        assert found["visual_record"].get("details") is details


def test_a_hub_of_the_read_gets_it_with_the_facts() -> None:
    facts = {"repo": "invented-org/invented-core", "number": 7}
    assert record.read_field(facts, None) == {**facts, "details": True}
    read = {"operation_id": "01a2825c-3cb1-7ad8-a871-9c5cbf0cf70c", "head_sha": "a" * 40}
    given = record.read_field(facts, (read["operation_id"], read["head_sha"]))
    assert given == {**facts, "details": True, "read": read}
    assert record.hub_takes_read({"limits": {"api": record.HUB_READ}})
    assert not record.hub_takes_read({"limits": {"api": record.HUB_READ - 1}})


def test_a_refusal_of_h3f_fails_the_verdict_with_its_sentence() -> None:
    """The pipeline's error of a rejection the hub decided (`Pipeline._refusal`): a refusal of H3f names the reason's
    sentence, not the generic reason of the code."""
    op = SimpleNamespace(type=TYPE, params={"repo": "invented-org/invented-core", "number": 7}, checked=None)
    decision = register.Decision("rejected", error_code="params_invalid", record_refused="stale_head")
    error = pipeline.Pipeline._refusal(cast(Any, None), cast(Any, op), decision)
    assert error == {"code": "params_invalid", "message": record.message("stale_head")}
    plain = register.Decision("rejected", error_code="params_invalid")
    assert pipeline.Pipeline._refusal(cast(Any, None), cast(Any, op), plain)["message"] != error["message"]


HEAD = "a" * 40
FIRST = {"review": True, "run": "first", "head": HEAD, "defects": 0, "blocks_merge": None}
"""The facts of a clean Review 1: of a shape the hub takes in either state of the switch `finding_classes`."""
SECOND = {"review": True, "run": "second", "head": HEAD, "defects": 1}
OUTDATED = "the runner of this device is older than the hub"
"""The sentence of a registration without facts (`failures.hub_reason`), which names an outdated runner."""


def refused_comment(facts: dict[str, Any] | None) -> str:
    """The message of the hub's `params_invalid` without the flag `review_ended` for a `github.comment` whose
    registration named `facts` (None: it named none), as the pipeline answers it (`Pipeline._refusal`)."""
    data = None if facts is None else {"review_once": {**facts, "posted": [], "pull": {"epoch": 1, "tag": "t" * 43}}}
    checked = None if data is None else {"data": data}
    op = SimpleNamespace(
        type="github.comment", params={"repo": "invented-org/invented-core", "number": 7}, checked=checked
    )
    error = pipeline.Pipeline._refusal(
        cast(Any, None), cast(Any, op), register.Decision("rejected", error_code="params_invalid")
    )
    assert error["code"] == "params_invalid"
    message = error["message"]
    assert isinstance(message, str)
    assert failures.message_text(message) == message  # printable ASCII, at most 1024 characters
    assert "review.verdict" not in message  # never the hub's end of the comment without its flag
    return message


@pytest.fixture
def classes(monkeypatch: pytest.MonkeyPatch) -> Callable[[bool], None]:
    """Set the switch `finding_classes` of the newest device state (`review_once.held`)."""

    def held(on: bool) -> None:
        monkeypatch.setattr(review_once, "_SWITCH_HELD", [on])

    return held


@pytest.mark.parametrize("on", [True, False])
def test_a_review_2_that_names_blocks_merge_is_told_to_name_merge_blockers(
    classes: Callable[[bool], None], on: bool
) -> None:
    """The production incident of 2026-12-24 (hub e539dff8, `finding_classes` on): a Review 2 block that still names
    `blocks_merge` is refused by the hub's `reviews.shaped`, and the runner named an outdated runner instead. Now the
    sentence names the field to change and its value, equal to `defects` - also while the runner's copy of the switch
    is behind the hub's, since the hub refuses that shape only while it is on."""
    classes(on)
    for flag, defects in ((False, 0), (True, 2)):
        message = refused_comment({**SECOND, "defects": defects, "blocks_merge": flag})
        assert "its Review 2 block names blocks_merge" in message
        assert "names merge_blockers in place of blocks_merge, equal to defects" in message
        assert f'write "merge_blockers": {defects} in place of "blocks_merge"' in message
        assert OUTDATED not in message


def test_a_review_2_whose_defects_did_not_block_is_told_merge_blockers_0(classes: Callable[[bool], None]) -> None:
    """Review 1 of #2483 at 951c23e8: `blocks_merge` false with defects named defects that do not block the merge;
    under ADR-2294 such a block counts no merge blocker, so the sentence names 0, never its old `defects`, which would
    post a blocking Review 2."""
    classes(True)
    for defects in (2, None):
        message = refused_comment({**SECOND, "defects": defects, "blocks_merge": False})
        assert 'write "merge_blockers": 0 with "defects": 0 and the sentence "No defects."' in message
        assert "a defect that does not block the merge is a to-do of the review" in message
        assert '"merge_blockers": 2' not in message


def test_a_review_2_whose_defects_are_unknown_is_told_merge_blockers_equal_to_defects(
    classes: Callable[[bool], None],
) -> None:
    classes(True)
    message = refused_comment({**SECOND, "defects": None, "blocks_merge": True})
    assert 'write "merge_blockers" equal to "defects" in place of "blocks_merge"' in message


@pytest.mark.parametrize("defects", [0, 1])
def test_a_review_2_of_schema_v1_is_told_schema_v2_with_merge_blockers(
    classes: Callable[[bool], None], defects: int
) -> None:
    """Review 1 of #2483 at 951c23e8: a Review 2 of schema `a38-review/v1` names neither signal, so the runner
    registers `blocks_merge` null, and the hub refuses it while the switch is on; schema v1 takes no `merge_blockers`,
    so the sentence names schema v2, never only the field."""
    classes(True)
    message = refused_comment({**SECOND, "defects": defects, "blocks_merge": None})
    assert "its Review 2 block names no merge_blockers (a block of schema a38-review/v1 takes none)" in message
    assert f'write a block of "schema": "a38-review/v2" with "merge_blockers": {defects}' in message
    assert "names blocks_merge" not in message
    assert OUTDATED not in message


def test_a_review_2_whose_merge_blockers_differ_from_its_defects_names_both(classes: Callable[[bool], None]) -> None:
    classes(True)
    message = refused_comment({**SECOND, "defects": 1, "merge_blockers": 2})
    assert "names merge_blockers 2 but defects 1" in message
    assert 'write "merge_blockers": 1' in message
    assert OUTDATED not in message


def test_merge_blockers_while_the_switch_is_off_is_told_to_name_blocks_merge(classes: Callable[[bool], None]) -> None:
    classes(False)
    for defects in (1, 3):
        message = refused_comment({**SECOND, "merge_blockers": 1, "defects": defects})
        assert (
            "while the hub's switch finding_classes is off a Review 2 block names the boolean blocks_merge" in message
        )
        assert 'write "blocks_merge" in place of "merge_blockers"' in message
        assert OUTDATED not in message


@pytest.mark.parametrize("on", [True, False])
def test_facts_of_a_shape_the_hub_takes_name_no_outdated_runner(classes: Callable[[bool], None], on: bool) -> None:
    """A clean Review 1 (and, while the switch is on, a Review 2 of the current shape) is of a shape the hub takes:
    the registration named its facts, so the runner is not outdated, and without the flag `review_ended` the code does
    not tell the hub's end of the comment either."""
    classes(on)
    cases = [FIRST, {**SECOND, "merge_blockers": 1}] if on else [FIRST]
    for facts in cases:
        message = refused_comment(facts)
        assert "its registration named the facts of the review comments" in message
        assert "so this runner is not older than the hub" in message
        assert OUTDATED not in message


@pytest.mark.parametrize("on", [True, False])
def test_a_registration_without_facts_keeps_the_outdated_runner(classes: Callable[[bool], None], on: bool) -> None:
    """The outdated-runner sentence stays where the registration named no facts of the review comments."""
    classes(on)
    message = refused_comment(None)
    assert message == failures.hub_reason("github.comment", "rejected", "params_invalid")
    assert OUTDATED in message
    assert failures.review_shape_reason("github.comment", None, on) is None


def test_the_shape_reason_is_only_that_of_a_review_comments_params_invalid(classes: Callable[[bool], None]) -> None:
    """Another code, or another type, keeps its own reason, whatever facts the pre-check names."""
    classes(True)
    data = {"review_once": {**SECOND, "blocks_merge": True, "posted": [], "pull": None}}
    op = SimpleNamespace(
        type="github.comment", params={"repo": "invented-org/invented-core", "number": 7}, checked={"data": data}
    )
    denied = register.Decision("denied", error_code="rights_denied")
    assert (
        pipeline.Pipeline._refusal(cast(Any, None), cast(Any, op), denied)["message"]
        == failures.HUB_REASONS["rights_denied"]
    )
    web = SimpleNamespace(type="web.request", params={}, checked={"data": data})
    plain = register.Decision("rejected", error_code="params_invalid")
    found = pipeline.Pipeline._refusal(cast(Any, None), cast(Any, web), plain)["message"]
    assert found == failures.hub_reason("web.request", "rejected", "params_invalid")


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
    a type no kind of record names or a kept value out of form."""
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
    # a comment may carry a visual review, whose record's answer is kept the same way (`record_fields.KINDS`)
    assert pipeline._answered(cast(Any, SimpleNamespace(type="github.comment")), stored) == {
        "review_record": {"accepted": True}
    }
    assert pipeline._answered(cast(Any, SimpleNamespace(type="task.set_title")), stored) == {}
    assert record.result(None) == {}
    assert record.result({}) == {}
    assert record.result({"review_record": "yes"}) == {}
