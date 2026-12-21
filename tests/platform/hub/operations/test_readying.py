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
    assert readying.refusal_of(assessment(ready_hold="held")) == "draft_hold"
    assert readying.refusal_of(assessment(review1="missing", ready_hold="held")) == "draft_hold"
    # auto-merge's own hold (`holds`, a review comment may end it, the session's account holds) decides no Ready
    assert readying.refusal_of(assessment(holds=("draft_hold:held",))) is None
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


def test_the_writer_marks_ready_with_the_write_of_exactly_the_repository() -> None:
    """`ready_scope` reads nothing of GitHub (the node ID is the central reader's, E-93) and `mark_ready` sends the
    one mutation with the write of exactly the repository."""
    github, tokens = GitHub(), Tokens()
    done = {"data": {"markPullRequestReadyForReview": {"clientMutationId": None}}}
    github.on("POST", "/graphql", httpx.Response(200, json=done))
    writer = AppWriter(tokens, access=lambda _org, _repo: True, transport=httpx.MockTransport(github))
    assert writer.ready_scope(REQUEST) is None
    assert github.seen == []
    assert writer.mark_ready(REQUEST, "PR_7").outcome == "ready"
    sent = [json.loads(request.content) for request in github.seen]
    assert len(sent) == 1
    assert "markPullRequestReadyForReview" in sent[0]["query"]
    assert sent[0]["variables"] == {"id": "PR_7"}
    assert tokens.asked[-1] == ("dfxswiss/agent", dict(WRITE))
    assert not hasattr(writer, "ready")  # Review 1 of #1939: no Ready that reads the node ID itself


def test_the_writer_refuses_what_github_refuses_and_a_lost_answer_is_unclear() -> None:
    github = GitHub()
    github.on("POST", "/graphql", httpx.Response(200, json={"errors": [{"type": "UNPROCESSABLE", "message": "x"}]}))
    writer = AppWriter(Tokens(), access=lambda _org, _repo: True, transport=httpx.MockTransport(github))
    found = writer.mark_ready(REQUEST, "PR_7")
    assert (found.outcome, found.code) == ("refused", "graphql_error")
    lost = GitHub()
    lost.on("POST", "/graphql", httpx.Response(502))
    writer = AppWriter(Tokens(), access=lambda _org, _repo: True, transport=httpx.MockTransport(lost))
    assert writer.mark_ready(REQUEST, "PR_7").outcome == "unclear"
    outside = GitHub()
    found_outside = AppWriter(Tokens(), access=lambda _org, _repo: False, transport=httpx.MockTransport(outside))
    refused = found_outside.ready_scope(REQUEST)
    assert refused is not None
    assert (refused.outcome, refused.code) == ("refused", "not_found")
    assert outside.seen == []


def test_the_jobs_outcome_codes_fit_the_run_table() -> None:
    """`hub.core_pull_intent_run.outcome` takes `refused:[a-z0-9_]{1,40}` only."""
    assert ready_job._refused("http_403") == "refused:http_403"
    assert ready_job._refused("Token-Unclear " + "x" * 80) == "refused:" + ("token_unclear_" + "x" * 80)[:40]
    assert ready_job._refused("") == "refused:unknown"
    assert ready_job.run_pass(None, None, policy.Unconfigured()) == {}  # type: ignore[arg-type]


def test_a_persons_hold_as_adr_1905_reads_it_and_an_unread_hold_never_pass() -> None:
    """ADR-1905 as merged into WP-29b: who asks is no condition, a person's hold refuses `draft_hold` as ADR-1905
    reads it (`ready_hold`), and a hold that did not read - or kept facts built before the fact - never passes. The
    draft events of the account the session acts as hold nothing (ADR-1905 section 1)."""
    assert readying.refusal_of(assessment(ready_hold="held")) == "draft_hold"
    assert readying.refusal_of(assessment(ready_hold="held", review1="missing")) == "draft_hold"  # the hold first
    for unread in ("unavailable", None, "anything", {"state": "pending"}):
        assert readying.refusal_of(assessment(ready_hold=unread)) == "facts_unavailable"
    own = {"state": "held", "holder": 4242, "else": "none"}  # the session's account set its pull request to draft
    assert readying.refusal_of(assessment(ready_hold=own), 4242) is None
    assert readying.refusal_of(assessment(ready_hold=own), 77) == "draft_hold"  # another account: a person's hold
    assert readying.refusal_of(assessment(ready_hold=own)) == "draft_hold"  # no account named (auto-merge's Ready)
    behind = {"state": "held", "holder": 4242, "else": "held"}  # a person's hold behind the session's own event
    assert readying.refusal_of(assessment(ready_hold=behind), 4242) == "draft_hold"
    assert set(readying.REASONS) >= {"draft_hold", "facts_unavailable"}
    # Review 2 of #1939: no Review 2 model decided (the approval policy did not load) refuses, as develop's rule
    assert readying.refusal_of(assessment(review2_model_read=False)) == "review_unreadable"
    assert readying.refusal_of(assessment(review2_model_read=None)) == "review_unreadable"


def _event(kind: str, actor_type: str = "User", actor_id: int = 7) -> dict[str, Any]:
    actor = {"type": actor_type, "login": f"user{actor_id}", "id": actor_id}
    return {"event": kind, "actor": actor, "created_at": "2026-12-21T10:00:00Z", "id": actor_id}


def test_the_hold_of_the_ready_rule_reads_the_timeline_as_adr_1905() -> None:
    """`draft_hold.ready_hold` (newest first): a person's `convert_to_draft` newer than a person's Ready holds, a
    person's Ready ends every older hold, a bot's or an app's event holds nothing, an entry that does not read where
    it could hide a hold - or a timeline that does not read - is `unavailable`."""
    from agent_hub.automerge.rules import draft_hold  # noqa: PLC0415

    def state(events: Any, own: int | None = None) -> str | None:
        return draft_hold.hold_for(draft_hold.ready_hold(events), own)

    held, ready = _event("convert_to_draft"), _event("ready_for_review")
    assert state([]) == "none"
    assert state([held]) == "held"
    assert state([ready, held]) == "none"
    assert state([held, ready]) == "held"
    assert state([_event("convert_to_draft", "Bot"), ready, held]) == "none"
    assert state([{"event": "commented"}, held]) == "held"
    assert state([{"event": "convert_to_draft", "actor": None}]) == "unavailable"
    assert state(["x"]) == "unavailable"
    assert state(None) == "unavailable"
    # ADR-1905 section 1: the account the operation acts as is the platform's own, its draft events hold nothing
    own = _event("convert_to_draft", actor_id=4242)
    assert draft_hold.ready_hold([own, ready]) == {"state": "held", "holder": 4242, "else": "none"}
    assert state([own, ready], 4242) == "none"  # the session set its own pull request back to draft
    assert state([own, held], 4242) == "held"  # a person's hold behind it still holds
    assert state([own, ready], 7) == "held"  # another account's request: a person's hold
    assert state([held, own], 4242) == "held"  # a person's hold newer than the session's own event
    assert state([_event("ready_for_review", actor_id=4242), held], 4242) == "held"  # its own Ready ends nothing


def test_the_owning_roles_are_h3ds() -> None:
    """Review 2 of #1939: H3e reads the task's pull request as H3d does (`merging.requests.OWN`)."""
    from agent_hub.merging import requests  # noqa: PLC0415

    assert readying.OWNING_ROLES == requests.OWNING_ROLES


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


def test_the_hold_reads_no_person_event_without_its_names_and_no_timeline_that_fails() -> None:
    """`draft_hold.ready_hold` fails closed: a person's draft event without a login or a time, and a timeline whose
    iteration fails (`TimelineUnavailable`), are `unavailable`."""
    from agent_hub.automerge.rules import draft_hold  # noqa: PLC0415

    nameless = {"event": "convert_to_draft", "actor": {"type": "User", "id": 7}, "created_at": "2026-12-21T10:00:00Z"}
    assert draft_hold.hold_for(draft_hold.ready_hold([nameless])) == "unavailable"
    timeless = {**_event("convert_to_draft"), "created_at": None}
    assert draft_hold.hold_for(draft_hold.ready_hold([timeless])) == "unavailable"

    def failing() -> Any:
        yield _event("ready_for_review")
        raise draft_hold.TimelineUnavailable

    assert draft_hold.ready_hold(failing()) == draft_hold.UNREAD


def test_the_writer_asks_again_while_its_scope_is_not_known() -> None:
    """`AppWriter.ready_scope` outside the access while the scope is not known yet raises `scope_unknown` (the job
    asks again on its next pass); once known it is a refusal that will not change."""
    from agent_hub.merging.github_writer import SCOPE_UNKNOWN, WriterError  # noqa: PLC0415

    unknown = AppWriter(Tokens(), access=lambda _org, _repo: False, known=lambda: False)
    with pytest.raises(WriterError) as raised:
        unknown.ready_scope(REQUEST)
    assert raised.value.code == SCOPE_UNKNOWN
    known = AppWriter(Tokens(), access=lambda _org, _repo: False, known=lambda: True)
    refused = known.ready_scope(REQUEST)
    assert refused is not None
    assert refused.outcome == "refused"
