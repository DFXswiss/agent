"""ADR-1882: the preferred Review 2 model of a base - the hub decides it, the device takes the decision.

A base names `review2_model` and, beside it, a preferred model with its agent program (`review2_model_preferred`).
The hub alone decides which one Review 2 must name now (`policy.decide`): the preferred model while the release's
acceptance artifact names its program accepted and every device the hub gives gate work takes the decision (ADR-1932
section 2 as amended on 2026-12-22), else `review2_model`. The device state carries the decision
(`review2_models`) and the device's gates take it (`review2_decision`), deciding nothing of their own; before the first
device state they refuse. The acceptance is injected here; the generated artifact itself is tested in
`tests/platform/hub/agents/test_acceptance_record.py`, the real path through the hub in
`tests/platform/hub/models/test_review_child.py`."""

from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.agents import acceptance, programs, review_child
from agent_hub.automerge.rules import policy as hub
from agent_hub.automerge.rules import review as hub_review
from agent_hub.coordinator import texts
from agent_hub.coordinator.machine import Order
from agent_hub.device import runner_version
from agent_hub.features import MULTI_AGENT, Switches
from agent_hub.sessions import review2 as state_review2
from agent_runner.github import (
    a38_models,
    approval_policy,
    automerge,
    pulls,
    ready_rule,
    review2_decision,
    review_rule,
    vendor_names,
)
from tests.platform.runner.github.test_review_rule import REPO as RULE_REPO
from tests.platform.runner.github.test_review_rule import github as rule_github

FABLE, ASTRA, CODEX = "claude-fable-5-2", "gpt-6.3-astra", "codex-app-server"
REPO, HEAD = "DFXswiss/agent", "a" * 40
SWITCHES = {"dev": False, "stg": False, "prd": False}


@pytest.fixture(autouse=True)
def _no_state() -> Iterator[None]:
    review2_decision.forget()
    yield
    review2_decision.forget()


def accepting(monkeypatch: pytest.MonkeyPatch, accepted: bool, *, gates: bool = True) -> None:
    """The release's acceptance of the second program, and whether every device the hub gives gate
    work takes the hub's decision (`hub.gates_take_decision`, ADR-1932 section 2 as amended on 2026-12-22)."""
    monkeypatch.setattr(acceptance, "accepted", lambda program: accepted and program == CODEX)
    monkeypatch.setattr(hub, "gates_take_decision", lambda: gates)


def device_base(data: Any = None) -> approval_policy.BaseRule:
    found = copy.deepcopy(dict(hub.SHIPPED) if data is None else data)
    base = approval_policy.parse({**found, "environments": SWITCHES}).rule.base("develop")
    assert base is not None
    return base


def hub_base() -> hub.BaseRule:
    base = hub.load().rule.base("develop")
    assert base is not None
    return base


def second(*models: str, defects: int = 0) -> dict[str, Any]:
    """A Review 2 comment whose two pass lanes (conformity-b, logic-b) name `models` in order (one model: both)."""
    names = models if len(models) == 2 else models * 2
    lanes = [
        {"id": lane, "result": "pass", "model_number": model}
        for lane, model in zip(("conformity-b", "logic-b"), names, strict=True)
    ]
    block = json.dumps({"schema": "a38-review/v2", "defects": defects, "head": HEAD, "lanes": lanes})
    return {"body": f"<!-- A38-REVIEW:v1 -->\n```json\n{block}\n```\n<!-- /A38-REVIEW:v1 -->"}


# the hub decides


@pytest.mark.parametrize(("accepted", "model", "why"), [(False, FABLE, hub.ACCEPTANCE), (True, ASTRA, None)])
def test_the_hub_decides_from_the_acceptance(
    monkeypatch: pytest.MonkeyPatch, accepted: bool, model: str, why: Any
) -> None:
    accepting(monkeypatch, accepted)
    assert hub.decide(hub_base()) == (model, why)
    assert hub.load().review2_model(REPO, "develop") == model
    assert hub.load().decisions() == {"develop": model}
    assert state_review2.models() == {"develop": model}  # the device state's field
    for base in ("staging", "main"):  # the release bases are untouched
        assert hub.load().review2_model(REPO, base) is None
    assert hub.load().review2_model("Other/repo", "develop") is None


def test_a_base_without_a_preferred_model_never_asks_for_the_acceptance(monkeypatch: pytest.MonkeyPatch) -> None:
    def never(_program: str) -> bool:
        raise AssertionError("no acceptance is read for a base without a preferred model")

    monkeypatch.setattr(acceptance, "accepted", never)
    data = copy.deepcopy(dict(hub.SHIPPED))
    del data["bases"]["develop"]["review2_model_preferred"]
    base = hub.load(data).rule.base("develop")
    assert base is not None
    assert hub.decide(base) == (FABLE, None)
    assert hub.load(data).decisions() == {}


def test_a_policy_that_does_not_load_names_no_decision(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hub, "SHIPPED", {"schema": "broken"})
    assert state_review2.models() == {}


class _Unread:
    """A connection the decision must not read: no statement runs for a model that is not in effect."""

    def execute(self, *_args: Any) -> Any:
        raise AssertionError("no statement for a preferred model that is not in effect")


def test_an_accepted_program_keeps_the_base_model_while_runners_below_the_review2_version_get_gate_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADR-1932 section 2: while the hub gives gate work to runners whose GitHub gates take the base's `review2_model`
    themselves (its minimum runner version and `GATE_WORK_MINIMUM` both below `REVIEW2_MODELS_RUNNER`), an accepted
    program changes nothing. The hub names the base's model everywhere - its own gates, the device state, the
    coordinator's job and the answer of `github.get_pull_request` - and admits no reviewer of the second program.
    Before this fix the accepted program alone made the hub name the preferred model, which no review subagent could be
    started with (DFXswiss/agent#1964). Since the amendment of 2026-12-22 either condition ends it: every runner the hub
    expects takes `review2_models`, or the hub gives gate work only to such runners (`GATE_WORK_MINIMUM`), while
    `MINIMUM` stays a VM-only minimum."""
    monkeypatch.setattr(runner_version, "MINIMUM", hub.REVIEW2_MODELS_RUNNER - 1)
    monkeypatch.setattr(hub, "GATE_WORK_MINIMUM", hub.REVIEW2_MODELS_RUNNER - 1)
    monkeypatch.setattr(acceptance, "accepted", lambda program: program == CODEX)
    assert not hub.gates_take_decision()
    assert not hub.in_effect(CODEX)
    assert hub.decide(hub_base()) == (FABLE, hub.GATES)
    assert hub.decide(hub_base(), lambda program: program == CODEX) == (FABLE, hub.GATES)  # an acceptance handed in
    assert hub.load().review2_model(REPO, "develop") == FABLE
    assert hub.load().decisions() == {"develop": FABLE}
    assert state_review2.models() == {"develop": FABLE}
    switches = Switches("dev", frozenset({MULTI_AGENT}))
    reviewer = review_child.decide(
        cast(Any, _Unread()),
        task_id=UUID(int=1),
        owner=UUID(int=2),
        held=None,
        profile=review_child.PROFILE,
        model=ASTRA,
        features=switches,
    )
    assert reviewer is None  # the ordinary path, which refuses a model outside the task's pin
    # a program that is not accepted is pending for that reason first
    monkeypatch.setattr(acceptance, "accepted", lambda _program: False)
    assert hub.decide(hub_base()) == (FABLE, hub.ACCEPTANCE)
    # once every device the hub gives gate work takes the decision, the accepted program's model applies: by the gate
    # work's own minimum (the release of this amendment, `MINIMUM` unchanged) or by `MINIMUM` itself
    monkeypatch.setattr(acceptance, "accepted", lambda program: program == CODEX)
    for minimum, gate_work in (
        (hub.REVIEW2_MODELS_RUNNER - 1, hub.REVIEW2_MODELS_RUNNER),
        (hub.REVIEW2_MODELS_RUNNER, hub.REVIEW2_MODELS_RUNNER - 1),
    ):
        monkeypatch.setattr(runner_version, "MINIMUM", minimum)
        monkeypatch.setattr(hub, "GATE_WORK_MINIMUM", gate_work)
        assert hub.gates_take_decision()
        assert hub.in_effect(CODEX)
        assert hub.decide(hub_base()) == (ASTRA, None)
        assert hub.decide(hub_base(), lambda program: program == CODEX) == (ASTRA, None)
        assert hub.decide(hub_base(), lambda _program: False) == (FABLE, hub.ACCEPTANCE)
        assert state_review2.models() == {"develop": ASTRA}


def test_the_review2_runner_is_the_version_that_takes_the_decision() -> None:
    """`REVIEW2_MODELS_RUNNER` is the runner version recorded for `review2_models` (ADR-1882 in `RAISES`)."""
    found = runner_version.RAISES[hub.REVIEW2_MODELS_RUNNER]
    assert (found.adr, found.kind) == ("ADR-1882", runner_version.RULE)
    assert "review2_models" in found.reason


# the device takes the decision


def test_the_device_decides_nothing_for_a_base_with_a_preferred_model() -> None:
    base = device_base()
    assert (base.review2_model, base.review2_preferred, base.review2_program) == (FABLE, ASTRA, CODEX)
    with pytest.raises(review2_decision.DecisionMissing):  # no device state yet
        review2_decision.model("develop", base)
    assert isinstance(review2_decision.DecisionMissing("x"), approval_policy.PolicyInvalid)
    # a device state without the field (a hub before ADR-1882, or a state of another form) names no decision: the
    # device refuses visibly and takes no model of its own, also not the base's `review2_model` (ADR-820 §4, §5)
    without: tuple[dict[str, Any], ...] = ({"sessions": []}, {"state": "pending_certification"})
    for state in without:
        review2_decision.take(state)
        with pytest.raises(review2_decision.DecisionMissing):
            review2_decision.model("develop", base)
    assert review2_decision.MISSING.startswith("decision_missing review2_models: ")
    for named in (FABLE, ASTRA):
        review2_decision.take({"review2_models": {"develop": named}})
        assert review2_decision.model("develop", base) == named
    for broken in ({"develop": "claude-opus-5-5"}, {}, {"main": ASTRA}, "x"):
        review2_decision.take({"review2_models": broken})
        with pytest.raises(review2_decision.DecisionMissing):
            review2_decision.model("develop", base)
    review2_decision.take(None)  # no state keeps the last one
    with pytest.raises(review2_decision.DecisionMissing):
        review2_decision.model("develop", base)


def test_a_base_without_a_preferred_model_needs_no_device_state() -> None:
    data = copy.deepcopy(dict(hub.SHIPPED))
    del data["bases"]["develop"]["review2_model_preferred"]
    assert review2_decision.model("develop", device_base(data)) == FABLE
    plain = approval_policy.BaseRule(None, "a38", "agent")
    assert review2_decision.model("x", plain) is None


@pytest.mark.parametrize(
    ("named", "comment", "expected"),
    [
        (FABLE, second(FABLE), "clean"),  # pending -> Fable, both lanes
        (FABLE, second(ASTRA), "model"),  # never both
        (FABLE, second(FABLE, ASTRA), "model"),  # mixed lanes
        (FABLE, second("claude-opus-5-5"), "model"),
        (ASTRA, second(ASTRA), "clean"),  # accepted -> Astra, both lanes
        (ASTRA, second(FABLE), "model"),  # no silent fallback once accepted
        (ASTRA, second(ASTRA, FABLE), "model"),
        (ASTRA, second(ASTRA, defects=1), "defects"),  # a defect never switches the model
    ],
)
def test_a_review_2_counts_only_with_the_decided_model_on_every_lane(named: str, comment: Any, expected: str) -> None:
    review2_decision.take({"review2_models": {"develop": named}})
    model = review2_decision.model("develop", device_base())
    assert review_rule.review2_of("clear", comment, model, head=HEAD) == expected
    assert hub_review.review2_of("clear", comment, model, head=HEAD) == expected


def test_a_review_2_without_a_model_is_refused_and_names_the_model_to_run() -> None:
    lanes = [{"id": lane, "result": "pass"} for lane in ("conformity-b", "logic-b")]
    block = json.dumps({"schema": "a38-review/v2", "defects": 0, "head": HEAD, "lanes": lanes})
    comment = {"body": f"<!-- A38-REVIEW:v1 -->\n```json\n{block}\n```\n<!-- /A38-REVIEW:v1 -->"}
    for named in (FABLE, ASTRA):
        found = review_rule.review2_of("clear", comment, named, head=HEAD)
        code = review_rule.code(review_rule.Reviews("ok", found))
        assert code == "review2_model"
        assert f"({named})" in review_rule.refusal_text(code, named)


def test_the_merge_requirement_and_the_central_model_take_the_hubs_decision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`review_rule.requirement` (merge, auto-merge attempt, Ready rule, obligations) and `central_model` read the
    shipped models and take the hub's decision; without one they refuse as a policy that does not load."""
    shipped = json.loads(approval_policy.PATH.read_text("utf-8"))
    data = {**shipped, "environments": SWITCHES, "repositories": [*shipped["repositories"], "octo-org/*"]}
    path = tmp_path / "policy.json"
    path.write_text(json.dumps(data), "utf-8")
    monkeypatch.setattr(approval_policy, "PATH", path)
    with pytest.raises(approval_policy.PolicyInvalid):
        asyncio.run(review_rule.requirement(rule_github(), RULE_REPO, "develop"))
    assert review_rule.central_model(RULE_REPO, "develop") is None
    for named in (FABLE, ASTRA):
        review2_decision.take({"review2_models": {"develop": named}})
        assert review_rule.central_model(RULE_REPO, "develop") == named
        need = asyncio.run(review_rule.requirement(rule_github(), RULE_REPO, "develop"))
        assert need == review_rule.Requirement(named)
        assert asyncio.run(review_rule.requirement(rule_github(), RULE_REPO, "staging")) is None


def test_the_merge_refuses_as_unreadable_while_the_decision_is_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shipped = json.loads(approval_policy.PATH.read_text("utf-8"))
    data = {**shipped, "environments": SWITCHES, "repositories": ["octo-org/*"]}
    path = tmp_path / "policy.json"
    path.write_text(json.dumps(data), "utf-8")
    monkeypatch.setattr(approval_policy, "PATH", path)

    class Refused(Exception):
        def __init__(self, code: str, *, message: str) -> None:
            super().__init__(message)
            self.code = code

    # no device state, and a device state of an older hub without the field: refused visibly, never the base's model
    states: tuple[dict[str, Any] | None, ...] = (None, {"sessions": []})
    for state in states:
        review2_decision.take(state)
        with pytest.raises(Refused) as refused:
            asyncio.run(
                review_rule.refusal(rule_github(), RULE_REPO, 7, head=HEAD, base_ref="develop", failure=Refused)
            )
        assert str(refused.value).startswith("review_rule=review_unreadable: ")
        assert review2_decision.MISSING in str(refused.value)
        assert refused.value.code == "rights_denied"


def test_the_pull_request_answer_names_the_model_before_the_review_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The selection outside the coordinator: `github.get_pull_request` names `review2_model` only where the central
    policy governs Review 2 - null while the device does not know the hub's decision (wait), absent where no such rule
    applies (Review 2 as before)."""
    result = {"base": {"ref": "develop", "sha": "b" * 40}}
    assert pulls.review2_of(REPO, result) == {"review2_model": None}  # governed, decision unknown: wait
    review2_decision.take({"review2_models": {"develop": ASTRA}})
    assert pulls.review2_of(REPO, result) == {"review2_model": ASTRA}
    review2_decision.take({"review2_models": {"develop": FABLE}})
    assert pulls.review2_of(REPO, result) == {"review2_model": FABLE}
    review2_decision.forget()
    # outside the governed scope nothing changes, whether or not the device knows a decision
    for state in (None, {"review2_models": {"develop": ASTRA}}):
        review2_decision.take(state)
        assert pulls.review2_of(REPO, {"base": {"ref": "staging", "sha": "b" * 40}}) == {}
        assert pulls.review2_of(REPO, {"base": {"ref": "topic", "sha": "b" * 40}}) == {}
        assert pulls.review2_of("Other/repo", result) == {}
    # a base with a model and no preferred one is governed without any device state
    data = {**json.loads(approval_policy.PATH.read_text("utf-8")), "environments": SWITCHES}
    del data["bases"]["develop"]["review2_model_preferred"]
    path = tmp_path / "policy.json"
    path.write_text(json.dumps(data), "utf-8")
    monkeypatch.setattr(approval_policy, "PATH", path)
    review2_decision.forget()
    assert pulls.review2_of(REPO, result) == {"review2_model": FABLE}
    # a policy that does not load governs nothing
    path.write_text("{", "utf-8")
    assert pulls.review2_of(REPO, result) == {}


# the form of the policy (both copies)


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (5, "must be an object"),
        ({"model": ASTRA}, "misses keys: program"),
        ({"model": ASTRA, "program": CODEX, "extra": 1}, "unknown keys: extra"),
        ({"model": "Bad Model", "program": CODEX}, "model must be a model number"),
        ({"model": ASTRA, "program": "antigravity-cli"}, "program must be one of codex-app-server"),
        ({"model": ASTRA, "program": "claude-code"}, "program must be one of codex-app-server"),
        ({"model": FABLE, "program": CODEX}, "must name another model than review2_model"),
    ],
)
def test_a_preferred_model_out_of_form_fails_closed_on_both_sides(value: Any, message: str) -> None:
    data = copy.deepcopy(dict(hub.SHIPPED))
    data["bases"]["develop"]["review2_model_preferred"] = value
    with pytest.raises(approval_policy.PolicyInvalid, match=message):
        device_base(data)
    with pytest.raises(hub.PolicyInvalid, match=message):
        hub.parse(data)


def test_a_preferred_model_needs_the_base_model() -> None:
    data = copy.deepcopy(dict(hub.SHIPPED))
    del data["bases"]["develop"]["review2_model"]
    for parse in (device_base, hub.parse):
        with pytest.raises(ValueError, match="needs review2_model"):
            parse(data)


def test_an_override_may_leave_out_or_repeat_the_preferred_model() -> None:
    rule = approval_policy.parse({**copy.deepcopy(dict(hub.SHIPPED)), "environments": SWITCHES}).rule
    plain = {"heads": "feature", "reviews": "a38", "merge": "human", "review2_model": FABLE}
    same = {**plain, "review2_model_preferred": {"model": ASTRA, "program": CODEX}}
    for base in (plain, same):
        found = approval_policy.override(rule, {"schema": approval_policy.SCHEMA, "bases": {"develop": base}})
        develop = found.base("develop")
        assert develop is not None
        assert (develop.review2_model, develop.review2_preferred, develop.merge) == (FABLE, ASTRA, "human")


@pytest.mark.parametrize(
    ("base", "message"),
    [
        (
            {"review2_model": FABLE, "review2_model_preferred": {"model": "gpt-5.2-codex", "program": CODEX}},
            "changes the preferred Review 2 model",
        ),
        ({"review2_model": ASTRA}, "changes the Review 2 model"),
        ({"review2_model": "claude-opus-5-5"}, "changes the Review 2 model"),
    ],
)
def test_an_override_never_changes_either_model(base: dict[str, Any], message: str) -> None:
    rule = approval_policy.parse({**copy.deepcopy(dict(hub.SHIPPED)), "environments": SWITCHES}).rule
    data = {
        "schema": approval_policy.SCHEMA,
        "bases": {"develop": {"heads": "feature", "reviews": "a38", "merge": "agent", **base}},
    }
    with pytest.raises(approval_policy.PolicyInvalid, match=message):
        approval_policy.override(rule, data)


def test_every_preferred_model_is_listed_labelled_and_no_default() -> None:
    data = json.loads(approval_policy.PATH.read_text("utf-8"))
    preferred = [
        base["review2_model_preferred"] for base in data["bases"].values() if "review2_model_preferred" in base
    ]
    assert preferred, "the shipped policy names a preferred Review 2 model"
    for entry in preferred:
        assert entry["program"] == CODEX
        assert programs.allows("openai", entry["model"])
        assert entry["model"] in a38_models.PROGRAM_LABELS
    for model in a38_models.PROGRAM_LABELS:
        assert programs.offered(model)
    assert programs.FAMILY_DEFAULTS["openai"] == "gpt-5.2-codex"  # listing changes no default
    [astra] = [item for item in programs.FAMILY_MODELS["openai"] if item.model_id == ASTRA]
    assert astra.context_window == 1_050_000


# dispatch: the coordinator's Review 2 job names the model


def _order(kind: str, run: int, base: str | None = "develop") -> Order:
    at = datetime(2026, 12, 21, tzinfo=UTC)
    return Order(id=UUID(int=1), kind=kind, head=HEAD, at=at, run=run, comments=(1,), base=base)


def test_the_review_2_job_names_the_decided_model_and_review_1_stays(monkeypatch: pytest.MonkeyPatch) -> None:
    review1_before = texts.text(_order("review_1", 1), REPO, 7)
    for accepted, model in ((False, FABLE), (True, ASTRA)):
        accepting(monkeypatch, accepted)
        review2 = texts.text(_order("review_2", 2), REPO, 7)
        assert (
            f'1. Request subagent.request with the model_id "{model}" (the Review 2 model of the base now), the profile'
            ' "review", the purpose "Review 2 of DFXswiss/agent#7' in review2
        )
        # the subagent of the profile `review` writes nothing: it answers with the comment, the session posts it
        assert texts.REVIEW2_ANSWER.format(run=2) in review2
        assert texts.REVIEW2_POSTING.format(run=2) not in review2
        assert texts.REVIEW2_LOOP[-1] in review2
        assert texts.REVIEW_LOOP[-1] not in review2
    # Review 1 is unchanged by the policy: no model, whatever the acceptance says; its subagent of the profile `review`
    # answers with the comment and the session posts it (ADR-1417 section 6, amendment of 2026-12-23)
    review1 = texts.text(_order("review_1", 1), REPO, 7)
    assert review1 == review1_before
    assert 'Request subagent.request with an explicit model_id, the profile "review", the purpose' in review1
    assert texts.REVIEW2_ANSWER.format(run=1) in review1
    assert texts.REVIEW2_LOOP[-1] in review1
    assert ASTRA not in review1
    assert FABLE not in review1
    # outside the centrally governed scope (a repository the policy does not serve, a release base, no base): the
    # Review 2 job is the one before - no model, no profile, the subagent posts its own comment
    for repo, base in (("Other/repo", "develop"), (REPO, "staging"), (REPO, None)):
        text = texts.text(_order("review_2", 2, base), repo, 7)
        assert "Request subagent.request with an explicit model_id, the purpose" in text
        assert "profile" not in text
        assert texts.REVIEW2_POSTING.format(run=2) in text
        assert texts.REVIEW2_ANSWER.format(run=2) not in text
        assert texts.REVIEW_LOOP[-1] in text
        assert texts.REVIEW2_LOOP[-1] not in text
    # and the policy that does not load governs nothing either
    monkeypatch.setattr(hub, "SHIPPED", {"schema": "broken"})
    text = texts.text(_order("review_2", 2), REPO, 7)
    assert "Request subagent.request with an explicit model_id, the purpose" in text
    assert texts.REVIEW2_POSTING.format(run=2) in text


# the record: truthful lanes of a session the hub recorded


def _lanes(model: str) -> list[dict[str, Any]]:
    found = a38_models.expected(model)
    assert found is not None
    return [
        {"id": lane, "result": "pass", "status": "complete", **found, "prompt": "Review this in full."}
        for lane in ("conformity-b", "logic-b")
    ]


def _record(lanes: list[dict[str, Any]]) -> str:
    payload = {"schema": "a38-review/v2", "head": HEAD, "passes": 1, "defects": 0, "lanes": lanes}
    payload["blocks_merge"] = False
    return f"<!-- A38-REVIEW:v1 -->\n```json\n{json.dumps(payload)}\n```\n<!-- /A38-REVIEW:v1 -->"


def test_an_astra_record_names_the_provider_and_label_of_the_family() -> None:
    assert a38_models.expected(ASTRA) == {"provider": "OpenAI", "model": "GPT-6.3 Astra", "model_number": ASTRA}
    assert a38_models.provider_of("gpt-5.2-codex") == "OpenAI"
    assert a38_models.expected("gpt-5.2-codex") is None  # no label: a review record may not name it


def test_both_lanes_of_a_first_program_task_pass_with_its_fable_review_subagent() -> None:
    reasons, permitted = a38_models.verdict(_record(_lanes(FABLE)), ["claude-opus-5-5", FABLE])
    assert reasons == []
    assert permitted == sorted(["Anthropic", "Claude Fable 5.2", FABLE])


def test_an_astra_record_passes_only_with_an_astra_subagent_session_of_the_task() -> None:
    reasons, permitted = a38_models.verdict(_record(_lanes(ASTRA)), [ASTRA])
    assert reasons == []
    assert permitted == sorted(["OpenAI", "GPT-6.3 Astra", ASTRA])
    reasons, permitted = a38_models.verdict(_record(_lanes(ASTRA)), ["claude-opus-5-5", FABLE])
    assert len(reasons) == 2
    assert permitted == []
    mixed = _lanes(FABLE)[:1] + _lanes(ASTRA)[1:]
    reasons, _ = a38_models.verdict(_record(mixed), [FABLE])
    assert reasons
    assert reasons[0].startswith("lane logic-b: ")


def test_the_name_rule_lets_the_verified_astra_texts_through_only_in_the_record() -> None:
    permitted = frozenset({"OpenAI", "GPT-6.3 Astra", ASTRA})
    text = (
        "EN:\nSecond review with GPT-6.3 Astra\nNo defects.\n\nDE:\nZweiter Review mit GPT-6.3 Astra\nKeine Mängel.\n\n"
        "<details>\n<summary>Details</summary>\n\n"
        "Provider: OpenAI\nModel: GPT-6.3 Astra\nModel number: gpt-6.3-astra\n\n"
        + _record(_lanes(ASTRA))
        + "\n\n</details>"
    )
    assert vendor_names.findings(text, permitted) == []
    assert vendor_names.findings(text) != []
    prose = text.replace("No defects.", "GPT-6.3 Astra found nothing.")
    assert vendor_names.findings(prose, permitted) != []


def test_the_ready_rule_refuses_visibly_while_the_decision_is_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Ready rule of a base with a preferred model refuses with `decision_missing review2_models` while the device
    holds no decision of the hub (ADR-820 sections 4 and 5), like the merge's review rule. The real path: the shipped
    policy with its preferred model serving the repository, the device's branches, its trusted file and the rule's own
    `need_of`; only GitHub is faked (the repository and its files, `rule_github`)."""
    shipped = json.loads(approval_policy.PATH.read_text("utf-8"))
    assert "review2_model_preferred" in shipped["bases"]["develop"]  # the base names a preferred model
    data = {**shipped, "environments": SWITCHES, "repositories": ["octo-org/*"]}
    path = tmp_path / "policy.json"
    path.write_text(json.dumps(data), "utf-8")
    monkeypatch.setattr(approval_policy, "PATH", path)
    pull = {"head": {"sha": HEAD}, "node_id": "PR_node", "base": {"ref": "develop", "repo": {"default_branch": "main"}}}

    class Refused(Exception):
        def __init__(self, code: str, *, message: str) -> None:
            super().__init__(message)
            self.code = code

    # no device state, and a device state of an older hub without the field: refused visibly, never the base's model
    states: tuple[dict[str, Any] | None, ...] = (None, {"sessions": []})
    for state in states:
        review2_decision.forget()
        review2_decision.take(state)
        github = rule_github()
        with pytest.raises(Refused) as refused:
            asyncio.run(ready_rule.refusal(github, RULE_REPO, 7, pull=pull, failure=Refused))
        assert refused.value.code == "rights_denied"
        assert str(refused.value).startswith("ready_rule=review_unreadable: ")
        assert str(refused.value).endswith(f"({review2_decision.MISSING})")
        # ADR-1905: the rule reads a person's draft hold (the issue timeline) first and no longer the trusted guard file
        # (`guard_owns_ready` is withdrawn), then the approval policy before it judges the reviews
        assert github.calls[0] == f"/repos/{RULE_REPO}/issues/7/timeline"
        assert f"/repos/{RULE_REPO}/contents/{automerge.CONFIG_PATH}" not in github.calls
    # with the hub's decision the requirement the rule judges by is that model, never `review_unreadable`
    for named in (FABLE, ASTRA):
        review2_decision.take({"review2_models": {"develop": named}})
        need = asyncio.run(ready_rule.need_of(rule_github(), RULE_REPO, "develop"))
        assert need == review_rule.Requirement(named)
    assert ready_rule.refusal_text("review_unreadable") == ready_rule.refusal_text("review_unreadable", None, None)
