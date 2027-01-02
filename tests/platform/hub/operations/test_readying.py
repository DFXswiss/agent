"""WP-29b, item RG-01 of ADR-1932: when a pull request may leave draft is the hub's decision (check H3e,
`agent_hub.operations.readying`), and the hub's coordinator-role writer marks it ready (`prflow.live.GitHubWriter`
through `pull.lifecycle`, `agent_hub.prflow.ready`);
no runner decides or writes Ready.

The pure parts: the rule of the hub's facts (`refusal_of`), the form of `ready_target`, the answers, the gate of the
writer (`writes_for`), the registration's refusal of an older runner (`compat`), the writer's one Ready call and the
job's outcome codes."""

from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError

from agent_hub import compat
from agent_hub.automerge.rules import policy as gate_policy
from agent_hub.merging import policy
from agent_hub.operations import readying
from agent_hub.operations.device_state import API
from agent_hub.prflow import live
from agent_hub.prflow import ready as ready_job
from agent_hub.prflow import store as pull_store
from agent_hub.prflow.plan import Assessment
from agent_hub.records import outside_ready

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
    # the check of the rows of the heavy runs is the one check that holds a Ready a session asks for (ADR-3478)
    assert readying.refusal_of(assessment(heavy_rows_open=True)) == "checks_not_green"
    assert readying.refusal_of(assessment(heavy_rows_open=True, review2="missing")) == "checks_not_green"
    # a verdict nobody gave or the hub could not read is no proof that no row is missing
    assert readying.refusal_of(assessment(heavy_rows_unjudged=True, light="pending")) == "checks_not_green"
    assert readying.refusal_of(assessment(heavy_rows_open=True, review1="missing")) == "review1_missing"
    assert "checks_not_green" in readying.REASONS
    assert readying.refusal_of(assessment(review2="missing")) == "review2_missing"
    assert readying.refusal_of(assessment(review2="invalid")) == "review2_missing"
    # where Review 2 follows the merge only a missing one holds nothing (ADR-1153, amendment of 2026-12-27)
    assert readying.refusal_of(assessment(review2="missing", review2_after=True)) is None
    assert readying.refusal_of(assessment(review2="defects", review2_after=True)) == "review2_defects"
    # a wait for a person, an open earlier pull request or a head without a change, after a person's hold (ADR-695)
    for waits in ("waits_for", "earlier_open", "no_change_yet"):
        assert readying.refusal_of(assessment(waits=waits)) == waits
        assert readying.refusal_of(assessment(waits=waits, review1="missing")) == waits
        assert readying.refusal_of(assessment(waits=waits, ready_hold="held")) == "draft_hold"
        assert waits in readying.REASONS
    # a missing summary block of the text, before the reviews (ADR-702, amendment of 2026-12-26)
    assert readying.refusal_of(assessment(summary_both=False)) == "summary_missing"
    assert readying.refusal_of(assessment(summary_both=False, review1="missing")) == "summary_missing"
    assert readying.refusal_of(assessment(summary_both=False, waits="waits_for")) == "waits_for"
    for reason in ("draft_hold", "summary_missing", "review1_missing", "review2_defects", "review2_missing"):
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


def test_an_older_runner_from_gate_work_is_not_refused_and_one_with_the_feature_must_name_the_target() -> None:
    """The check is gated on `ready.hub` (ADR-1939, ADR-1932: a hub release never needs a runner release): a
    registration without `ready_target` from a runner that did not announce it - every release without the raise file
    `ADR-1939.json`, which still decides Ready with its own rule - is not decided here when its runner is of version
    `GATE_WORK_MINIMUM` or later (its rule takes the hub's Review 2 model), and refused with `runner_outdated`
    when it is below it or of an unknown version (ADR-1932, amendment of 2026-12-22 point 3); from a runner that
    announced it, it is refused with the check's own `params_invalid`, fail closed, whatever its version. Other types
    and a target that wants nothing pass untouched, and the feature and the version are read only for a registration
    without the target."""
    asked: list[bool] = []
    versions: list[int | None] = []

    def announced(value: bool) -> Any:
        def read() -> bool:
            asked.append(value)
            return value

        return read

    def version(value: int | None) -> Any:
        def read() -> int | None:
            versions.append(value)
            return value

        return read

    def decided(feature: bool, running: int | None) -> readying.Decision | None:
        return readying.decide(
            None,  # type: ignore[arg-type]
            readying.TYPE,
            None,
            org=ORG,
            wg_id=ORG,
            task_id=ORG,
            announced=announced(feature),
            version=version(running),
        )

    lowest = gate_policy.GATE_WORK_MINIMUM
    assert lowest == 7
    for passing in (lowest, lowest + 4, lowest + 10):
        assert decided(False, passing) is None
    for below in (None, lowest - 1, 1):
        outdated = decided(False, below)
        assert outdated == readying.Decision(code="runner_outdated")
        assert readying.refusal(outdated) == ("rejected", compat.CODE)
        assert readying.refused_field(outdated) == {}
    assert readying.RUNNER_OUTDATED == compat.CODE
    # the default reads no version: unknown, refused
    assert readying.decide(None, readying.TYPE, None, org=ORG, wg_id=ORG, task_id=ORG) == readying.Decision(  # type: ignore[arg-type]
        code="runner_outdated"
    )
    for any_version in (None, lowest - 1, lowest):
        newer = decided(True, any_version)
        assert newer == readying.Decision(code="params_invalid")
        assert readying.refusal(newer) == ("rejected", "params_invalid")
    assert asked == [False] * 6 + [True] * 3
    assert versions == [lowest, lowest + 4, lowest + 10, None, lowest - 1, 1]  # never read for `ready.hub`
    asked.clear()
    unwanted = readying.ReadyFacts(wanted=False)
    assert (
        readying.decide(None, readying.TYPE, unwanted, org=ORG, wg_id=ORG, task_id=ORG, announced=announced(True))  # type: ignore[arg-type]
        is None
    )
    assert (
        readying.decide(None, "github.comment", None, org=ORG, wg_id=ORG, task_id=ORG, announced=announced(True))  # type: ignore[arg-type]
        is None
    )
    assert asked == []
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


def test_the_hub_writes_only_for_an_organization_with_a_writer_of_the_coordinator_role(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`writes_for` reads memory only: an available writer of the coordinator role for exactly the organization
    (`prflow.live.WRITER`, `OrgWriters.writer_of`, ADR-1759 section 7) - never the merge executor's hand-over or its
    `merge` token (E-93), which a hand-over for every organization changes nothing about."""
    monkeypatch.setattr(live, "WRITER", [live.OrgWriters()])
    policy.set_hand_over(True)
    try:
        assert not readying.writes_for(ORG)
    finally:
        policy.set_hand_over(False)
    monkeypatch.setattr(live, "WRITER", [live.OrgWriters({ORG: live.GitHubWriter(lambda *_: (200, {}), {})})])
    assert readying.writes_for(ORG)
    assert not readying.writes_for(UUID(int=7))
    monkeypatch.setattr(live, "WRITER", [live.OrgWriters({ORG: live.Unconfigured()})])
    assert not readying.writes_for(ORG)


def test_the_merge_executors_writer_writes_no_ready() -> None:
    """ADR-1759 section 7, E-93: the merge executor's writer sends nothing but the approved merge (and its queue);
    Ready and the compensation back to draft are the coordinator role's `pull.lifecycle` (`live.GitHubWriter`)."""
    from agent_hub.merging import github_writer  # noqa: PLC0415

    for name in ("ready", "ready_scope", "mark_ready", "ready_node"):
        assert not hasattr(github_writer.AppWriter, name), name
    assert not hasattr(github_writer, "_READY")


def test_the_jobs_outcome_codes_fit_the_run_table() -> None:
    """`hub.core_pull_intent_run.outcome` takes `refused:[a-z0-9_]{1,40}` only."""
    assert ready_job._refused("http_403") == "refused:http_403"
    assert ready_job._refused("Token-Unclear " + "x" * 80) == "refused:" + ("token_unclear_" + "x" * 80)[:40]
    assert ready_job._refused("") == "refused:unknown"
    assert ready_job.run_pass(None, None, live.OrgWriters()) == {}  # type: ignore[arg-type]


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
    by_person = {"by": "person", "at": "2026-12-21T10:00:00Z"}
    assert draft_hold.ready_hold([own, ready]) == {
        "state": "held",
        "holder": 4242,
        "else": "none",
        "ready": by_person,
        "newest": "draft",
    }
    assert state([own, ready], 4242) == "none"  # the session set its own pull request back to draft
    assert state([own, held], 4242) == "held"  # a person's hold behind it still holds
    assert state([own, ready], 7) == "held"  # another account's request: a person's hold
    assert state([held, own], 4242) == "held"  # a person's hold newer than the session's own event
    assert state([_event("ready_for_review", actor_id=4242), held], 4242) == "held"  # its own Ready ends nothing


def test_the_kept_fact_names_who_took_the_pull_request_out_of_draft_last() -> None:
    """Review 1 of f98a351: `draft_hold.ready_hold` keeps, from the timeline the fact build already reads, who made the
    newest `ready_for_review` (`ready`): `hub` for the coordinator role's App (`dfx-agent[bot]`, ADR-1759), `person`
    for a user, `other` for any other bot or app, with its time; None when the timeline names none or the entry does
    not read - the evidence the job's compensation of an unclear Ready needs (`prflow.ready._hub_wrote`)."""
    from agent_hub.automerge.rules import draft_hold  # noqa: PLC0415

    hub = {**_event("ready_for_review", "Bot"), "actor": {"type": "Bot", "login": "dfx-agent[bot]", "id": 9}}
    other = _event("ready_for_review", "Bot")
    person = {**_event("ready_for_review"), "created_at": "2026-12-21T11:00:00Z"}
    at = "2026-12-21T10:00:00Z"
    assert draft_hold.ready_hold([hub, person])["ready"] == {"by": "hub", "at": at}
    assert draft_hold.ready_hold([person, hub])["ready"] == {"by": "person", "at": "2026-12-21T11:00:00Z"}
    assert draft_hold.ready_hold([_event("convert_to_draft"), other])["ready"] == {"by": "other", "at": at}
    assert draft_hold.ready_hold([_event("convert_to_draft")])["ready"] is None
    assert draft_hold.ready_hold([{"event": "ready_for_review", "actor": None}])["ready"] is None
    assert draft_hold.ready_hold(None)["ready"] is None
    # and the kind of the newest draft or ready event, whoever made it: a Ready the timeline misses leaves a `draft`
    assert draft_hold.ready_hold([hub, _event("convert_to_draft")])["newest"] == "ready"
    assert draft_hold.ready_hold([_event("convert_to_draft", "Bot"), person])["newest"] == "draft"
    assert draft_hold.ready_hold([{"event": "commented"}])["newest"] is None
    assert draft_hold.ready_hold(["x", hub])["newest"] is None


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
    assert set(outside_ready.REASONS) <= set(readying.REASONS)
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


NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
NEXT = "b" * 40


REPO_ID = UUID("01930001-0000-7000-8000-000000000005")


def _pull(*, state: str = "open", head_sha: str = HEAD) -> readying.Shown:
    """The reader's row of the pull request as `revert` reads it (`readying.SHOWN`)."""
    return readying.Shown(ORG, REPO_ID, 7, "invented-org/invented-repo", head_sha, state, False)


class _Shown:
    """A connection that answers only `SHOWN`, with `rows`; any other statement fails the test."""

    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows

    def execute(self, statement: str, _params: Any = None) -> Any:
        assert statement == readying.SHOWN, "read nothing more"
        return SimpleNamespace(fetchall=lambda: self.rows)


@pytest.mark.parametrize("rows", [[], [(REPO_ID, 7, ORG, "invented-org/invented-repo", HEAD, "closed", False)]])
def test_the_fallback_settles_a_pull_request_that_is_closed_or_gone(rows: list[tuple[Any, ...]]) -> None:
    """`revert`: a pull request the reader no longer keeps, or keeps closed, has nothing to compensate (`SETTLED`), and
    nothing else is read."""
    found = readying.revert(_Shown(rows), REPO_ID, 7, NEXT, readied="key", now=NOW)  # type: ignore[arg-type]
    assert found == readying.SETTLED


@pytest.mark.parametrize(
    ("done", "ended", "claimed", "answer"),
    [
        (True, True, NOW - timedelta(seconds=10), readying.OPEN),  # ended `done`, the reader not at the head yet
        (False, False, NOW - readying.CLAIM_WINDOW - timedelta(seconds=1), readying.OPEN),  # a claim in flight too long
        (True, True, NOW - 2 * pull_store.LIVE_WINDOW, readying.SETTLED),  # beyond the window
    ],
)
def test_the_fallback_waits_while_the_reader_does_not_show_the_newer_head(
    done: bool, ended: bool, claimed: datetime, answer: str
) -> None:
    """`_looked`: a Ready that wrote, or may have, while the reader's row does not show the newer head yet waits
    (`OPEN`), bounded by `store.LIVE_WINDOW` after its newest run row (`SETTLED` then)."""
    found = (HEAD, claimed, claimed, done, ended, "ready-key", False, claimed)
    pull = _pull(head_sha=HEAD)  # still the readied head, not the newer one
    assert readying._looked(None, pull, NEXT, found, {}, now=NOW, write=True) == answer  # type: ignore[arg-type]


@dataclasses.dataclass(frozen=True)
class _State:
    """The fields of `automerge.store.State` that `_reverted` reads."""

    head_key: str
    head_sha: str | None
    readied: str | None


def test_a_report_reads_whether_its_device_announced_ready_hub_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """`automerge.store._knows_hub_ready` and `_runner` (ADR-1191, #1939): a report that tells `not_ready` or decides a
    Ready for many links probes the reporting device once, its features and its runner version in one statement
    (`Prefetched.runners`), and the next report reads it again; without a device nothing is read."""
    from agent_hub.automerge import store as automerge_store  # noqa: PLC0415
    from agent_hub.device import features  # noqa: PLC0415

    probed: list[UUID] = []

    def features_and_version(_connection: Any, device: UUID) -> tuple[frozenset[str], int | None]:
        probed.append(device)
        return frozenset({features.READY_HUB}), 17

    monkeypatch.setattr(features, "features_and_version", features_and_version)
    report = automerge_store.Prefetched({}, {})
    assert [automerge_store._knows_hub_ready(None, ORG, report) for _ in range(3)] == [True] * 3  # type: ignore[arg-type]
    assert automerge_store._runner(None, ORG, report) == (True, 17)  # type: ignore[arg-type]
    assert probed == [ORG]
    assert automerge_store._knows_hub_ready(None, ORG, automerge_store.Prefetched({}, {})) is True  # type: ignore[arg-type]
    assert probed == [ORG, ORG]
    assert automerge_store._runner(None, None, report) == (False, None)  # type: ignore[arg-type]
    assert probed == [ORG, ORG]


def test_a_report_registers_the_heads_its_links_mark_readied() -> None:
    """`automerge.store._looks` (ADR-1191, #1939): a link whose state marks its own head readied is a head of
    `readying.failed`, one that marks another head a mark of `readying.revert`; a link without a state, kept facts, a
    mark or a head SHA is none."""
    from agent_hub.automerge import hubfacts  # noqa: PLC0415
    from agent_hub.automerge import store as automerge_store  # noqa: PLC0415

    kept = hubfacts.Kept(REPO_ID, 7, NEXT, {}, True, ())
    marked = automerge_store.State("waiting", head_key="h", head_sha=HEAD, readied="h")
    states = {
        ("w", 1, "none"): None,
        ("w", 1, "own"): marked,
        ("w", 1, "other"): dataclasses.replace(marked, head_key="h2", head_sha=NEXT),
        ("w", 1, "headless"): dataclasses.replace(marked, head_sha=None),
        ("w", 1, "unmarked"): dataclasses.replace(marked, readied=None),
        ("w", 1, "unkept"): marked,
    }
    looks = automerge_store._looks({key: kept for key in states if key[2] != "unkept"}, states)
    assert (looks.heads, looks.marks, looks.drafts) == ([(REPO_ID, 7, HEAD)], [(REPO_ID, 7, NEXT, "h")], [])
    drafted = dataclasses.replace(kept, facts={"draft": True})
    looks = automerge_store._looks(dict.fromkeys(states, drafted), states)
    assert looks.drafts == [(REPO_ID, 7, NEXT)] * 6  # none of them marks the head the draft is at now
    at_head = dataclasses.replace(marked, head_sha=NEXT)
    assert automerge_store._looks({("w", 1, "at"): drafted}, {("w", 1, "at"): at_head}).drafts == []


def test_a_report_reads_the_drafts_whose_tries_are_used_up_together(monkeypatch: pytest.MonkeyPatch) -> None:
    """Three finished drafts with their tries used up, one with a try left, and none marked readied: the report reads
    the attempts of all of them once and the ends of the three once. Red before: three statements for each of the
    three."""
    from agent_hub.automerge import hubfacts  # noqa: PLC0415
    from agent_hub.automerge import store as automerge_store  # noqa: PLC0415

    asked: list[tuple[str, list[int]]] = []

    def attempts_many(_connection: Any, heads: Any) -> dict[Any, int]:
        asked.append(("attempts", sorted({head[1] for head in heads})))
        return {head: 1 if head[1] == 9 else readying.MAX_ATTEMPTS for head in heads}

    def failed_many(_connection: Any, heads: Any, _now: Any) -> dict[Any, str]:
        asked.append(("failed", sorted({head[1] for head in heads})))
        return dict.fromkeys(heads, "failed")

    monkeypatch.setattr(readying, "writes_for", lambda _org: True)
    monkeypatch.setattr(readying, "attempts_many", attempts_many)
    monkeypatch.setattr(readying, "failed_many", failed_many)
    read = {"draft": True, hubfacts.READY_HOLD: "none", hubfacts.REVIEW2_MODEL_READ: True}
    kept = {("w", 1, str(n)): hubfacts.Kept(REPO_ID, n, HEAD, read, True, ()) for n in (6, 7, 8, 9)}
    looks = automerge_store._looks(kept, dict.fromkeys(kept))
    assert asked == []  # a report on which nothing asks adds no statement
    facts: Any = SimpleNamespace(draft_hold="none", head_key="h")
    connection: Any = None
    shown = [
        automerge_store._not_marked(connection, ORG, found, facts, None, now=NOW, looks=looks)
        for found in kept.values()
    ]
    assert shown == ["ready_stopped", "ready_stopped", "ready_stopped", None]
    assert asked == [("attempts", [6, 7, 8, 9]), ("failed", [6, 7, 8])]
    looks.forget(REPO_ID, 7)  # what the report wrote of one pull request is read again, of that one alone
    assert automerge_store._not_marked(connection, ORG, kept["w", 1, "7"], facts, None, now=NOW, looks=looks)
    assert asked[2:] == [("attempts", [7]), ("failed", [7])]


@pytest.mark.parametrize("registered", [True, False])
def test_a_recorded_ready_makes_the_report_read_its_pull_request_again(
    monkeypatch: pytest.MonkeyPatch, registered: bool
) -> None:
    """`automerge.store._readied`: the hub's new Ready intent changes what a later link of the same pull request reads
    in the report, so the report's looks of it are dropped (`Looks.forget`); without looks nothing is dropped."""
    from agent_hub.automerge import hubfacts  # noqa: PLC0415
    from agent_hub.automerge import store as automerge_store  # noqa: PLC0415

    monkeypatch.setattr(readying, "ordered", lambda *_args, **_kwargs: readying.RECORDED)
    looks = readying.Looks()
    forgotten: list[tuple[Any, int]] = []
    monkeypatch.setattr(looks, "forget", lambda repo, number: forgotten.append((repo, number)))
    state = automerge_store.State("waiting", head_key="h", head_sha=HEAD)
    decision = SimpleNamespace(ready="h", state=state, events=[])
    kept = hubfacts.Kept(REPO_ID, 7, HEAD, {}, True, ())
    automerge_store._readied(
        None,  # type: ignore[arg-type]
        decision,  # type: ignore[arg-type]
        None,
        kept,
        NOW,
        device=None,
        prefetched=automerge_store.Prefetched({}, {}),
        looks=looks if registered else None,
    )
    assert forgotten == ([(REPO_ID, 7)] if registered else [])


def test_auto_merges_look_at_a_ready_without_its_head_or_settled_tells_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """`automerge.store._reverted`: a state that knows no head SHA asks nothing; a conclusive `SETTLED` drops the mark
    and tells nothing (only `REVERTED` is told)."""
    from agent_hub.automerge import hubfacts  # noqa: PLC0415
    from agent_hub.automerge import store as automerge_store  # noqa: PLC0415

    asked: list[str] = []

    def revert(*_args: Any, **_kwargs: Any) -> str:
        asked.append("revert")
        return readying.SETTLED

    monkeypatch.setattr(readying, "revert", revert)
    kept = hubfacts.Kept(ORG, 7, NEXT, {}, True, ())
    headless = SimpleNamespace(state=_State("new", None, "old"), events=[])
    automerge_store._reverted(None, headless, kept, NOW)  # type: ignore[arg-type]
    assert (asked, headless.state.readied, headless.events) == ([], "old", [])
    settled = SimpleNamespace(state=_State("new", NEXT, "old"), events=[])
    automerge_store._reverted(None, settled, kept, NOW)  # type: ignore[arg-type]
    assert (asked, settled.state.readied, settled.events) == (["revert"], None, [])
