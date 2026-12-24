"""U-RUN-operations (docs/platform/pull-request-records.md, kind `release`): the runner's side of a release record - the
hub's answer kept with the checks (`pipeline._answered`) decides whether the executor of `github.comment` posts the
comment (`agent_runner.github.comments`, `agent_runner.operations.release_record`), and the decision's parser reads the
field of each answer."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.github import comments
from agent_runner.operations import pipeline, release_record
from agent_runner.operations.register import Decision, parse_decision

REPO = "invented-org/invented-core"
POSTED = {"release_record": {"accepted": True, "post": True}}
ALONE = {"release_record": {"accepted": True, "post": False}}


class Client:
    """A GitHub client that keeps every request and answers a posted comment."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def request(self, method: str, path: str, body: Any = None) -> Any:
        self.calls.append((method, path))
        return SimpleNamespace(data={"id": 5, "html_url": "https://github.com/invented-org/invented-core/pull/7"})


def _comment(checked: dict[str, Any] | None) -> tuple[dict[str, Any], list[tuple[str, str]]]:
    """The executor on a plain comment of #7 with what the pipeline kept (`checked`); its result and the requests."""
    client = Client()
    ctx = SimpleNamespace(
        params={"repo": REPO, "number": 7, "body": "Release review of the head: no findings."},
        data={},
        operation=SimpleNamespace(id="op", checked=checked),
        context=SimpleNamespace(log=SimpleNamespace(write=lambda _line: None)),
    )
    result = asyncio.run(comments.comment(ctx, client))  # type: ignore[arg-type]
    return result, client.calls


def test_while_the_record_alone_counts_nothing_is_posted() -> None:
    result, calls = _comment(ALONE)
    assert result == {"release_record": {"accepted": True, "posted": False}}
    assert calls == []


@pytest.mark.parametrize(
    ("checked", "named"),
    [
        (POSTED, {"release_record": {"accepted": True, "posted": True}}),
        (
            {"release_record": {"refused": "not_kept"}},
            {"release_record": {"refused": "not_kept", "message": release_record.message("not_kept")}},
        ),
        (None, {}),
        ({}, {}),
    ],
    ids=["stored", "not-kept", "nothing-kept", "no-record"],
)
def test_otherwise_the_comment_is_posted_and_the_result_names_the_answer(
    checked: dict[str, Any] | None, named: dict[str, Any]
) -> None:
    result, calls = _comment(checked)
    assert calls == [("POST", f"/repos/{REPO}/issues/7/comments")]
    assert result == {"comment_id": 5, "url": "https://github.com/invented-org/invented-core/pull/7", **named}


def test_a_kept_value_out_of_form_counts_as_no_answer() -> None:
    """`_kept_answer`: a kept value that is no answer of the hub - the facts of the parameters, or anything broken - is
    read as none, so the comment is posted and its result names no record."""
    for kept in (
        {"release_record": {"head_sha": "a" * 40, "type": "release_review", "outcome": "pass", "findings": 0}},
        {"release_record": {"accepted": "yes", "post": False}},
        {"release_record": {"refused": 7}},
    ):
        assert release_record.posts(kept) is True, kept
        assert release_record.result(kept, posted=True) == {}, kept


def test_the_refusal_of_a_release_record_names_its_reason() -> None:
    """`Pipeline._refusal`: a rejection by check H3f (release) gives the session the sentence of its reason, not the
    generic reason of the code; a review verdict's refusal is not read as one."""
    op = SimpleNamespace(type="github.comment", params={"repo": REPO, "number": 7}, checked=None)
    decision = Decision("rejected", error_code="params_invalid", release_record={"refused": "stale_head"})
    error = pipeline.Pipeline._refusal(cast(Any, None), cast(Any, op), decision)
    assert error == {"code": "params_invalid", "message": release_record.message("stale_head")}
    plain = Decision("rejected", error_code="params_invalid")
    assert pipeline.Pipeline._refusal(cast(Any, None), cast(Any, op), plain)["message"] != error["message"]
    verdict = SimpleNamespace(type="review.verdict", params={"repo": REPO, "number": 7}, checked=None)
    other = pipeline.Pipeline._refusal(cast(Any, None), cast(Any, verdict), decision)["message"]
    assert not other.startswith(release_record.PREFIX)


def test_the_pipeline_keeps_the_answer_of_a_comment_alone() -> None:
    comment = SimpleNamespace(type="github.comment")
    verdict = SimpleNamespace(type="review.verdict")
    decision = Decision("accepted", release_record={"accepted": True, "post": False})
    assert pipeline._answered(comment, decision) == ALONE  # type: ignore[arg-type]
    assert pipeline._answered(verdict, decision) == {}  # type: ignore[arg-type]
    assert pipeline._answered(comment, Decision("accepted")) == {}  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("answer", "field"),
    [
        ({"state": "accepted"}, None),
        ({"state": "accepted", **POSTED}, {"accepted": True, "post": True}),
        ({"state": "accepted", **ALONE}, {"accepted": True, "post": False}),
        ({"state": "accepted", "release_record": {"refused": "not_core"}}, {"refused": "not_core"}),
        (
            {"state": "rejected", "error_code": "params_invalid", "release_record": {"refused": "not_release"}},
            {"refused": "not_release"},
        ),
    ],
)
def test_the_parser_reads_each_answer(answer: dict[str, Any], field: dict[str, Any] | None) -> None:
    assert parse_decision(answer).release_record == field


@pytest.mark.parametrize(
    "answer",
    [
        {"state": "accepted", "release_record": {"accepted": True}},
        {"state": "accepted", "release_record": {"accepted": False, "post": True}},
        {"state": "accepted", "release_record": {"refused": "Not A Reason"}},
        {"state": "rejected", "error_code": "params_invalid", "release_record": {"accepted": True, "post": True}},
    ],
)
def test_an_answer_out_of_form_is_no_decision(answer: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="decision"):
        parse_decision(answer)
