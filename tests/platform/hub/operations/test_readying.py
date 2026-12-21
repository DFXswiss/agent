"""WP-29b, item RG-01 of ADR-1932: when a pull request may leave draft is the hub's decision (check H3e,
`agent_hub.operations.readying`), and the hub's own writer marks it ready (`AppWriter.ready`, `agent_hub.prflow.ready`);
no runner decides or writes Ready.

The pure parts: the rule of the hub's facts (`refusal_of`), the form of `ready_target`, the answers, the gate of the
writer (`writes_for`), the registration's refusal of an older runner (`compat`), the writer's one Ready call and the
job's outcome codes."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import httpx
import pytest
from pydantic import ValidationError

from agent_hub import compat
from agent_hub.merging import policy
from agent_hub.merging.github_writer import WRITE, AppWriter
from agent_hub.operations import readying
from agent_hub.operations.device_state import API
from agent_hub.prflow import ready as ready_job
from agent_hub.prflow.plan import Assessment
from tests.platform.hub.merging.test_github_writer import REQUEST, GitHub, Tokens

HEAD = "a" * 40
TAG = "CwsLCwsLCwsLCwsLCwsLCwsLCwsLCwsLCwsLCwsLCws"
ORG = UUID("01930001-0000-7000-8000-000000000001")


def assessment(**changes: Any) -> Assessment:
    found: dict[str, Any] = {
        "head_sha": HEAD,
        "review1": "clean",
        "review2": "clean",
        "light": "pending",
        "ready_allowed": False,  # a merge condition: Ready never asks for it
        "merge_allowed": False,
    }
    return Assessment(**{**found, **changes})


def test_the_hubs_rule_is_the_rule_of_adr_1298_only() -> None:
    """A person's hold first, then Review 1, then a clean Review 2 of exactly the head; nothing of the merge (light
    checks, `ready_allowed`) decides Ready."""
    assert readying.refusal_of(assessment()) is None
    assert readying.refusal_of(assessment(holds=("draft_hold:held",))) == "draft_hold"
    assert readying.refusal_of(assessment(review1="missing", holds=("draft_hold:held",))) == "draft_hold"
    assert readying.refusal_of(assessment(review1="missing")) == "review1_missing"
    assert readying.refusal_of(assessment(review1="defects")) == "review1_missing"
    assert readying.refusal_of(assessment(review2="defects")) == "review2_defects"
    assert readying.refusal_of(assessment(review2="missing")) == "review2_missing"
    assert readying.refusal_of(assessment(review2="invalid")) == "review2_missing"
    for reason in ("draft_hold", "review1_missing", "review2_defects", "review2_missing"):
        assert reason in readying.REASONS


def test_the_target_names_everything_or_nothing() -> None:
    """`ready_target`: `wanted` true with the repository, number, head and link tag; `wanted` false with none."""
    full = readying.ReadyFacts(
        wanted=True, repo="o/r", number=7, head_sha=HEAD, pull=readying.ReadyPull(epoch=2, tag=TAG)
    )
    assert full.complete()
    assert readying.ReadyFacts(wanted=False).complete()
    assert not readying.ReadyFacts(wanted=True, repo="o/r", number=7, head_sha=HEAD).complete()
    assert not readying.ReadyFacts(wanted=False, repo="o/r").complete()
    with pytest.raises(ValidationError):
        readying.ReadyFacts(
            wanted=True, repo="o/r", number=7, head_sha="HEAD", pull=readying.ReadyPull(epoch=2, tag=TAG)
        )
    with pytest.raises(ValidationError):
        readying.ReadyFacts.model_validate({"wanted": True, "extra": 1})


def test_an_older_runner_is_never_refused_and_one_with_the_feature_must_name_the_target() -> None:
    """The check is gated on `ready.hub` (ADR-1939, ADR-1932: a hub release never needs a runner release): a
    registration without `ready_target` from a runner that did not announce it - versions 6 and 7, which still decide
    Ready with their own rule - is not decided here at all; from a runner that announced it, it is refused with the
    check's own `params_invalid`, fail closed. Other types and a target that wants nothing pass untouched, and whether
    the device announced the feature is read only for a registration without the target."""
    asked: list[bool] = []

    def announced(value: bool) -> Any:
        def read() -> bool:
            asked.append(value)
            return value

        return read

    older = readying.decide(None, readying.TYPE, None, org=ORG, wg_id=ORG, task_id=ORG, announced=announced(False))  # type: ignore[arg-type]
    assert older is None
    assert readying.decide(None, readying.TYPE, None, org=ORG, wg_id=ORG, task_id=ORG) is None  # type: ignore[arg-type]
    newer = readying.decide(None, readying.TYPE, None, org=ORG, wg_id=ORG, task_id=ORG, announced=announced(True))  # type: ignore[arg-type]
    assert newer == readying.Decision(code="params_invalid")
    assert readying.refusal(newer) == ("rejected", "params_invalid")
    assert asked == [False, True]
    unwanted = readying.ReadyFacts(wanted=False)
    assert (
        readying.decide(None, readying.TYPE, unwanted, org=ORG, wg_id=ORG, task_id=ORG, announced=announced(True))
        is None
    )  # type: ignore[arg-type]
    assert (
        readying.decide(None, "github.comment", None, org=ORG, wg_id=ORG, task_id=ORG, announced=announced(True))
        is None
    )  # type: ignore[arg-type]
    assert asked == [False, True]
    fact = compat.FACTS["ready_target"]
    assert (fact.when_missing, fact.feature, fact.types) == (compat.GATED, "ready.hub", frozenset())
    assert readying.FEATURE == "ready.hub"
    assert readying.refusal(None) is None
    assert readying.refusal(readying.Decision()) is None
    # the hub's level of the device state names the field (the runner sends it only to a hub of 9 or more)
    assert API >= 9


def test_the_answers() -> None:
    wanted = readying.ReadyFacts(
        wanted=True, repo="o/r", number=7, head_sha=HEAD, pull=readying.ReadyPull(epoch=2, tag=TAG)
    )
    assert readying.answer(readying.TYPE, wanted) == {"ready_target": {"accepted": True}}
    assert readying.answer(readying.TYPE, readying.ReadyFacts(wanted=False)) == {}
    assert readying.answer("github.comment", wanted) == {}
    refused = readying.Decision(code=readying.CODE, reason="review2_missing")
    assert readying.refused_field(refused) == {"ready_target": {"refused": "review2_missing"}}
    assert readying.refused_field(readying.Decision(code="params_invalid")) == {}
    assert readying.refused_field(None) == {}


def test_the_hub_writes_only_for_an_organization_its_writer_can_write_for() -> None:
    """`writes_for` reads memory only: the hand-over of the merge executor and its organizations."""
    try:
        policy.set_hand_over(False)
        assert not readying.writes_for(ORG)
        policy.set_hand_over(True, writable=lambda: frozenset({str(ORG).upper()}))
        assert readying.writes_for(ORG)
        policy.set_hand_over(True, writable=lambda: frozenset({"other"}))
        assert not readying.writes_for(ORG)
    finally:
        policy.set_hand_over(False)


READY_PULL = {"data": {"repository": {"pullRequest": {"id": "PR_7", "mergeQueueEntry": None}}}}


def test_the_writer_marks_ready_with_the_write_of_exactly_the_repository() -> None:
    github, tokens = GitHub(), Tokens()
    done = {"data": {"markPullRequestReadyForReview": {"clientMutationId": None}}}
    github.on("POST", "/graphql", httpx.Response(200, json=READY_PULL), httpx.Response(200, json=done))
    writer = AppWriter(tokens, access=lambda _org, _repo: True, transport=httpx.MockTransport(github))
    assert writer.ready(REQUEST).outcome == "ready"
    sent = [json.loads(request.content) for request in github.seen]
    assert "markPullRequestReadyForReview" in sent[1]["query"]
    assert sent[1]["variables"] == {"id": "PR_7"}
    assert tokens.asked[-1] == ("dfxswiss/agent", dict(WRITE))


@pytest.mark.parametrize(
    ("answers", "outcome", "code"),
    [
        ([{"data": {"repository": {"pullRequest": None}}}], "refused", "ready_pull_unknown"),
        ([READY_PULL, {"errors": [{"type": "UNPROCESSABLE", "message": "x"}]}], "refused", "graphql_error"),
    ],
)
def test_the_writer_refuses_what_github_refuses(answers: list[Any], outcome: str, code: str) -> None:
    github = GitHub()
    github.on("POST", "/graphql", *(httpx.Response(200, json=answer) for answer in answers))
    writer = AppWriter(Tokens(), access=lambda _org, _repo: True, transport=httpx.MockTransport(github))
    found = writer.ready(REQUEST)
    assert (found.outcome, found.code) == (outcome, code)


def test_a_lost_answer_of_the_mutation_is_unclear_and_outside_the_scope_nothing_is_sent() -> None:
    github = GitHub()
    github.on("POST", "/graphql", httpx.Response(200, json=READY_PULL), httpx.Response(502))
    writer = AppWriter(Tokens(), access=lambda _org, _repo: True, transport=httpx.MockTransport(github))
    assert writer.ready(REQUEST).outcome == "unclear"
    outside = GitHub()
    found = AppWriter(Tokens(), access=lambda _org, _repo: False, transport=httpx.MockTransport(outside)).ready(REQUEST)
    assert (found.outcome, found.code) == ("refused", "not_found")
    assert outside.seen == []


def test_the_jobs_outcome_codes_fit_the_run_table() -> None:
    """`hub.core_pull_intent_run.outcome` takes `refused:[a-z0-9_]{1,40}` only."""
    assert ready_job._refused("http_403") == "refused:http_403"
    assert ready_job._refused("Token-Unclear " + "x" * 80) == "refused:" + ("token_unclear_" + "x" * 80)[:40]
    assert ready_job._refused("") == "refused:unknown"
    assert ready_job.run_pass(None, None, policy.Unconfigured()) == {}  # type: ignore[arg-type]


def test_the_guard_owns_ready_and_an_unread_hold_never_passes() -> None:
    """Review 1 of #1939: develop's rule refused Ready where the trusted guard file gives it to the A38 guard, and
    fail closed where that file did not read; a person's hold passes only when it read as exactly `none`."""
    assert readying.refusal_of(assessment(guard_owns_ready=True)) == "guard_owns_ready"
    assert readying.refusal_of(assessment(guard_owns_ready=None)) == "guard_unreadable"
    # the guard first, as develop's `ready_rule.check`
    assert readying.refusal_of(assessment(guard_owns_ready=True, review1="missing")) == "guard_owns_ready"
    assert readying.refusal_of(assessment(draft_hold="held")) == "draft_hold"
    for unread in ("pending", "unavailable", "anything"):
        assert readying.refusal_of(assessment(draft_hold=unread)) == "facts_unavailable"
    assert readying.refusal_of(assessment(draft_hold="none", guard_owns_ready=False)) is None
    # Review 2 of #1939: no Review 2 model decided (the approval policy did not load) refuses, as develop's rule
    assert readying.refusal_of(assessment(review2_model_read=False)) == "review_unreadable"
    assert readying.refusal_of(assessment(review2_model_read=None)) == "review_unreadable"


def test_the_kept_fact_of_the_guard_is_the_device_rule_of_develop() -> None:
    from agent_hub.automerge import hubfacts  # noqa: PLC0415

    on = {"lifecycle": {"enabled": True, "auto_ready": True}}
    assert hubfacts.guard_owns_ready(on)
    assert not hubfacts.guard_owns_ready({"lifecycle": {"enabled": False, "auto_ready": True}})
    assert not hubfacts.guard_owns_ready({"lifecycle": {"enabled": True, "auto_ready": False}})
    assert not hubfacts.guard_owns_ready({})  # no trusted file


def test_every_reason_has_its_sentence_on_the_device_and_its_value_in_the_contract() -> None:
    """The hub's reasons, the contract's enum of `ready_target.refused` and the runner's sentences name the same codes
    (the runner adds only its own `hub_outdated`)."""
    from pathlib import Path  # noqa: PLC0415

    from agent_runner.github import ready_target  # noqa: PLC0415

    root = Path(__file__).resolve().parents[4]
    contract = json.loads((root / "contracts/api/device-operations.response.json").read_text("utf-8"))
    found: list[list[str]] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            props = node.get("properties")
            target = props.get("ready_target") if isinstance(props, dict) else None
            if isinstance(target, dict) and "refused" in target.get("properties", {}):
                found.append(target["properties"]["refused"]["enum"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(contract)
    assert [set(enum) for enum in found] == [set(readying.REASONS)]
    assert set(ready_target.REFUSED_SENTENCES) == set(readying.REASONS) | {"hub_outdated"}
