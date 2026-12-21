"""ADR-1882: the preferred Review 2 model of a base and its automatic fallback, on the device and on the hub.

A base names `review2_model` and, beside it, a preferred model with its agent program (`review2_model_preferred`).
Review 2 must name the preferred model only while its program is ready - the release's attack-suite gate record passed
for its pinned binary and a review subagent of a first-program task may run it -, else `review2_model`. Exactly one
model counts at a time, the device and the hub decide alike, and the coordinator's Review 2 job names that model.

The readiness is injected here (`readiness=`, or `program_pending` patched); the release's own record is read only to
compare the hub's copy with the device's reading of it, never to assert its value."""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from agent_hub.agents import acceptance, combinations, programs
from agent_hub.automerge.rules import policy as hub
from agent_hub.automerge.rules import review as hub_review
from agent_hub.coordinator import texts
from agent_hub.coordinator.machine import Order
from agent_runner.errors import RunnerError
from agent_runner.github import a38_models, approval_policy, review_rule, vendor_names
from agent_runner.vm import golden
from tests.platform.runner.github.test_review_rule import REPO as RULE_REPO
from tests.platform.runner.github.test_review_rule import github as rule_github

FABLE, ASTRA, CODEX = "claude-fable-5-2", "gpt-6.3-astra", "codex-app-server"
REPO, HEAD = "DFXswiss/agent", "a" * 40
SWITCHES = {"dev": False, "stg": False, "prd": False}


def pending(_program: str) -> str | None:
    return approval_policy.ACCEPTANCE


def no_subagent(_program: str) -> str | None:
    return approval_policy.REVIEW_SUBAGENT


def ready(_program: str) -> str | None:
    return None


def device(readiness: Any, data: Any = None) -> approval_policy.Policy:
    found = copy.deepcopy(dict(hub.SHIPPED) if data is None else data)
    return approval_policy.parse({**found, "environments": SWITCHES}, readiness=readiness)


def second(*models: str, defects: int = 0) -> dict[str, Any]:
    """A Review 2 comment whose two pass lanes (conformity-b, logic-b) name `models` in order (one model: both)."""
    names = models if len(models) == 2 else models * 2
    lanes = [
        {"id": lane, "result": "pass", "model_number": model}
        for lane, model in zip(("conformity-b", "logic-b"), names, strict=True)
    ]
    block = json.dumps({"schema": "a38-review/v2", "defects": defects, "head": HEAD, "lanes": lanes})
    return {"body": f"<!-- A38-REVIEW:v1 -->\n```json\n{block}\n```\n<!-- /A38-REVIEW:v1 -->"}


# the decision (both sides)


@pytest.mark.parametrize(
    ("readiness", "model", "why"),
    [
        (pending, FABLE, approval_policy.ACCEPTANCE),  # the codex approval is pending: automatically the fallback
        (no_subagent, FABLE, approval_policy.REVIEW_SUBAGENT),  # accepted, but no review subagent of it can start
        (ready, ASTRA, None),  # accepted and startable: automatically the preferred model
    ],
)
def test_the_effective_model_follows_the_readiness_on_the_device_and_the_hub(
    readiness: Any, model: str, why: Any
) -> None:
    mine, theirs = device(readiness).rule.base("develop"), hub.load(readiness=readiness).rule.base("develop")
    assert mine is not None
    assert theirs is not None
    assert (mine.review2_model, mine.review2_pending) == (model, why)
    assert (theirs.review2_model, theirs.review2_pending) == (model, why)
    assert (mine.review2_preferred, mine.review2_program, mine.review2_fallback) == (ASTRA, CODEX, FABLE)
    # the release bases are untouched: no reviews, no model
    for base in ("staging", "main"):
        found = device(readiness).rule.base(base)
        assert found is not None
        assert found.review2_model is None
        assert found.review2_preferred is None


def test_the_readiness_asks_only_for_the_preferred_program_and_never_for_a_base_without_one() -> None:
    asked: list[str] = []

    def record(program: str) -> str | None:
        asked.append(program)
        return None

    device(record)
    assert asked == [CODEX]
    data = copy.deepcopy(dict(hub.SHIPPED))
    del data["bases"]["develop"]["review2_model_preferred"]
    asked.clear()
    base = device(record, data).rule.base("develop")
    assert asked == []
    assert base is not None
    assert base.review2_model == FABLE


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
        device(ready, data)
    with pytest.raises(hub.PolicyInvalid, match=message):
        hub.parse(data, readiness=ready)


def test_a_preferred_model_needs_the_fallback_model() -> None:
    data = copy.deepcopy(dict(hub.SHIPPED))
    del data["bases"]["develop"]["review2_model"]
    for parse in (lambda found: device(ready, found), lambda found: hub.parse(found, readiness=ready)):
        with pytest.raises(ValueError, match="needs review2_model"):
            parse(data)


# exactly one model counts (the merge rule, auto-merge's fact, Ready, obligations: `review2_of`)


@pytest.mark.parametrize(
    ("readiness", "comment", "expected"),
    [
        (pending, second(FABLE), "clean"),  # pending -> Fable, both lanes
        (pending, second(ASTRA), "model"),  # never both: the preferred model does not count while pending
        (pending, second(FABLE, ASTRA), "model"),  # mixed lanes
        (pending, second("claude-opus-5-5"), "model"),  # another model
        (ready, second(ASTRA), "clean"),  # approved -> Astra, both lanes
        (ready, second(FABLE), "model"),  # no silent fallback once the program is ready
        (ready, second(ASTRA, FABLE), "model"),
        (ready, second(ASTRA, defects=1), "defects"),  # a defect is a defect, never a reason to switch the model
        (no_subagent, second(ASTRA), "model"),
    ],
)
def test_a_review_2_counts_only_with_the_effective_model_on_every_lane(
    readiness: Any, comment: Any, expected: str
) -> None:
    mine = device(readiness).rule.base("develop")
    theirs = hub.load(readiness=readiness).rule.base("develop")
    assert mine is not None
    assert theirs is not None
    assert review_rule.review2_of("clear", comment, mine.review2_model, head=HEAD) == expected
    assert hub_review.review2_of("clear", comment, theirs.review2_model, head=HEAD) == expected
    need = hub_review.requirement_of(True, None, theirs)
    assert need == hub_review.Requirement(mine.review2_model)


def test_a_review_2_without_a_model_is_refused_and_names_the_model_to_run(monkeypatch: pytest.MonkeyPatch) -> None:
    for readiness, model in ((pending, FABLE), (ready, ASTRA)):
        base = device(readiness).rule.base("develop")
        assert base is not None
        lanes = [{"id": lane, "result": "pass"} for lane in ("conformity-b", "logic-b")]
        block = json.dumps({"schema": "a38-review/v2", "defects": 0, "head": HEAD, "lanes": lanes})
        comment = {"body": f"<!-- A38-REVIEW:v1 -->\n```json\n{block}\n```\n<!-- /A38-REVIEW:v1 -->"}
        found = review_rule.review2_of("clear", comment, base.review2_model, head=HEAD)
        assert found == "model"
        code = review_rule.code(review_rule.Reviews("ok", found))
        assert code == "review2_model"
        assert f"({model})" in review_rule.refusal_text(code, base.review2_model)


def test_the_merge_requirement_and_the_central_model_follow_the_readiness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`review_rule.requirement` (merge, auto-merge attempt, Ready rule, obligations) and `central_model` read the
    shipped file and decide the model by `program_pending` of the release."""

    shipped = json.loads(approval_policy.PATH.read_text("utf-8"))
    data = {**shipped, "environments": SWITCHES, "repositories": [*shipped["repositories"], "octo-org/*"]}
    path = tmp_path / "policy.json"
    path.write_text(json.dumps(data), "utf-8")
    monkeypatch.setattr(approval_policy, "PATH", path)
    for readiness, model in ((pending, FABLE), (no_subagent, FABLE), (ready, ASTRA)):
        monkeypatch.setattr(approval_policy, "program_pending", readiness)
        assert review_rule.central_model(RULE_REPO, "develop") == model
        need = asyncio.run(review_rule.requirement(rule_github(), RULE_REPO, "develop"))
        assert need == review_rule.Requirement(model)
        assert asyncio.run(review_rule.requirement(rule_github(), RULE_REPO, "staging")) is None
        monkeypatch.setattr(hub, "program_pending", readiness)
        assert hub.load().review2_model(REPO, "develop") == model


# a repository's override keeps the central decision


def test_an_override_may_leave_out_or_repeat_the_preferred_model_and_takes_the_central_decision() -> None:
    for readiness, model in ((pending, FABLE), (ready, ASTRA)):
        rule = device(readiness).rule
        plain = {"heads": "feature", "reviews": "a38", "merge": "human", "review2_model": FABLE}
        same = {**plain, "review2_model_preferred": {"model": ASTRA, "program": CODEX}}
        for base in (plain, same):
            found = approval_policy.override(rule, {"schema": approval_policy.SCHEMA, "bases": {"develop": base}})
            develop = found.base("develop")
            assert develop is not None
            assert (develop.review2_model, develop.merge, develop.review2_preferred) == (model, "human", ASTRA)


@pytest.mark.parametrize(
    ("base", "message"),
    [
        (
            {"review2_model": FABLE, "review2_model_preferred": {"model": "gpt-5.2-codex", "program": CODEX}},
            "changes the preferred Review 2 model",
        ),
        ({"review2_model": ASTRA}, "changes the Review 2 model"),  # an override never chooses the preferred model
        ({"review2_model": "claude-opus-5-5"}, "changes the Review 2 model"),
    ],
)
def test_an_override_never_changes_either_model(base: dict[str, Any], message: str) -> None:
    rule = device(ready).rule
    data = {
        "schema": approval_policy.SCHEMA,
        "bases": {"develop": {"heads": "feature", "reviews": "a38", "merge": "agent", **base}},
    }
    with pytest.raises(approval_policy.PolicyInvalid, match=message):
        approval_policy.override(rule, data)


# the facts of the release: one reading on both sides


def test_the_hubs_copy_of_the_gate_record_reads_as_the_device_reads_the_record() -> None:
    source = golden.load_guest_source()
    record = json.loads((source.root / golden.ATK_GATE_FILE).read_text(encoding="utf-8"))
    for runtime in golden.RUNTIMES:
        mine = acceptance.GATE.get(runtime.name)
        if mine is None:
            continue
        assert dict(mine) == {key: record[runtime.attestation][key] for key in ("capability", "sha256", "passed")}, (
            "images/atk-gate.json changed: copy the entry into agent_hub.agents.acceptance.GATE"
        )
        assert acceptance.passed(runtime.name) == (golden.gate_passed(runtime, source) is not None)
    assert set(acceptance.GATE) == approval_policy.PREFERRED_PROGRAMS == hub.PREFERRED_PROGRAMS
    assert acceptance.passed("claude-code") is False


def test_the_review_programs_are_the_same_set_on_both_sides() -> None:
    assert combinations.REVIEW_CHILD_PROGRAMS == approval_policy.REVIEW_CHILD_PROGRAMS
    assert frozenset(combinations.PROGRAMS) - {combinations.CLAUDE_CODE} >= combinations.REVIEW_CHILD_PROGRAMS


def test_the_device_and_the_hub_judge_the_shipped_release_alike() -> None:
    assert approval_policy.program_pending(CODEX) == hub.program_pending(CODEX)
    mine, theirs = approval_policy.load().rule.base("develop"), hub.load().rule.base("develop")
    assert mine is not None
    assert theirs is not None
    assert (mine.review2_model, mine.review2_pending) == (theirs.review2_model, theirs.review2_pending)


def test_the_device_reads_the_gate_record_of_its_tree(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    source = golden.load_guest_source()
    passed = {
        "codex_app_server": {**dict(acceptance.GATE[CODEX]), "passed": True, "run": "r1"},
    }
    monkeypatch.setattr(golden, "load_guest_source", lambda *a, **k: _with_gate(source, passed))
    monkeypatch.setattr(approval_policy, "REVIEW_CHILD_PROGRAMS", frozenset())
    assert approval_policy.program_pending(CODEX) == approval_policy.REVIEW_SUBAGENT
    monkeypatch.setattr(approval_policy, "REVIEW_CHILD_PROGRAMS", frozenset({CODEX}))
    assert approval_policy.program_pending(CODEX) is None
    stale = {"codex_app_server": {**passed["codex_app_server"], "sha256": "0" * 64}}  # another binary passed
    monkeypatch.setattr(golden, "load_guest_source", lambda *a, **k: _with_gate(source, stale))
    assert approval_policy.program_pending(CODEX) == approval_policy.ACCEPTANCE
    monkeypatch.setattr(golden, "load_guest_source", lambda *a, **k: _with_gate(source, {}))
    assert approval_policy.program_pending(CODEX) == approval_policy.ACCEPTANCE

    def missing(*_a: Any, **_k: Any) -> Any:
        raise RunnerError("golden_source_missing")

    monkeypatch.setattr(golden, "load_guest_source", missing)  # a tree that does not read is no acceptance
    assert approval_policy.program_pending(CODEX) == approval_policy.ACCEPTANCE
    assert approval_policy.program_pending("antigravity-cli") == approval_policy.ACCEPTANCE


def _with_gate(source: golden.Source, gate: dict[str, Any]) -> golden.Source:
    return dataclasses.replace(source, atk_gate=gate)


def test_the_hub_reads_its_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(acceptance, "GATE", {CODEX: {**dict(acceptance.GATE[CODEX]), "passed": True}})
    monkeypatch.setattr(combinations, "REVIEW_CHILD_PROGRAMS", frozenset())
    assert hub.program_pending(CODEX) == hub.REVIEW_SUBAGENT
    monkeypatch.setattr(combinations, "REVIEW_CHILD_PROGRAMS", frozenset({CODEX}))
    assert hub.program_pending(CODEX) is None
    assert hub.load().review2_model(REPO, "develop") == ASTRA
    monkeypatch.setattr(acceptance, "GATE", {CODEX: {**dict(acceptance.GATE[CODEX]), "passed": False}})
    assert hub.program_pending(CODEX) == hub.ACCEPTANCE
    assert hub.load().review2_model(REPO, "develop") == FABLE


def test_every_preferred_model_is_listed_labelled_and_no_default() -> None:
    data = json.loads(approval_policy.PATH.read_text("utf-8"))
    preferred = [
        base["review2_model_preferred"] for base in data["bases"].values() if "review2_model_preferred" in base
    ]
    assert preferred, "the shipped policy names a preferred Review 2 model"
    family = {combinations.CODEX: combinations.OPENAI}
    for entry in preferred:
        assert programs.allows(family[entry["program"]], entry["model"])
        assert entry["model"] in a38_models.PROGRAM_LABELS
    for model in a38_models.PROGRAM_LABELS:
        assert programs.offered(model)
    assert programs.FAMILY_DEFAULTS["openai"] == "gpt-5.2-codex"  # listing changes no default
    [astra] = [item for item in programs.FAMILY_MODELS["openai"] if item.model_id == ASTRA]
    assert astra.context_window == 1_050_000


# dispatch: the coordinator's Review 2 job names the model


def _order(kind: str, run: int, base: str | None = "develop") -> Order:
    return Order(
        id=UUID(int=1), kind=kind, head=HEAD, at=datetime(2026, 12, 21, tzinfo=UTC), run=run, comments=(1,), base=base
    )


def test_the_review_2_job_names_the_effective_model_and_review_1_stays(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hub, "program_pending", pending)
    review2 = texts.text(_order("review_2", 2), REPO, 7)
    assert f'Request subagent.request with the model_id "{FABLE}"' in review2
    monkeypatch.setattr(hub, "program_pending", ready)
    review2 = texts.text(_order("review_2", 2), REPO, 7)
    assert f'Request subagent.request with the model_id "{ASTRA}"' in review2
    review1 = texts.text(_order("review_1", 1), REPO, 7)
    assert "Request subagent.request with an explicit model_id" in review1  # Review 1 is unchanged
    assert ASTRA not in review1
    assert FABLE not in review1
    other = texts.text(_order("review_2", 2), "Other/repo", 7)  # a repository the policy does not serve
    assert "Request subagent.request with an explicit model_id" in other
    unknown = texts.text(_order("review_2", 2, base=None), REPO, 7)
    assert "Request subagent.request with an explicit model_id" in unknown


# the record: truthful lanes of a session the hub recorded


def _lanes(model: str) -> list[dict[str, Any]]:
    found = a38_models.expected(model)
    assert found is not None
    return [
        {"id": lane, "result": "pass", "status": "complete", **found, "prompt": "Review this in full."}
        for lane in ("conformity-b", "logic-b")
    ]


def _record(lanes: list[dict[str, Any]]) -> str:
    payload = {
        "schema": "a38-review/v2",
        "head": HEAD,
        "passes": 1,
        "defects": 0,
        "blocks_merge": False,
        "lanes": lanes,
    }
    return f"<!-- A38-REVIEW:v1 -->\n```json\n{json.dumps(payload)}\n```\n<!-- /A38-REVIEW:v1 -->"


def test_an_astra_record_names_the_provider_and_label_of_the_family() -> None:
    assert a38_models.expected(ASTRA) == {"provider": "OpenAI", "model": "GPT-6.3 Astra", "model_number": ASTRA}
    assert a38_models.provider_of("gpt-5.2-codex") == "OpenAI"
    assert a38_models.expected("gpt-5.2-codex") is None  # no label: a review record may not name it


def test_both_lanes_of_a_first_program_main_task_pass_with_its_fable_review_subagent() -> None:
    """The usual non-OpenAI main session: its Review 2 subagent ran with Fable (pending), both lanes name it."""
    reasons, permitted = a38_models.verdict(_record(_lanes(FABLE)), ["claude-opus-5-5", FABLE])
    assert reasons == []
    assert permitted == sorted(["Anthropic", "Claude Fable 5.2", FABLE])


def test_an_astra_record_passes_only_with_an_astra_subagent_session_of_the_task() -> None:
    reasons, permitted = a38_models.verdict(_record(_lanes(ASTRA)), [ASTRA])
    assert reasons == []
    assert permitted == sorted(["OpenAI", "GPT-6.3 Astra", ASTRA])
    # no forged evidence: the task's subagents ran with Fable only (no Astra session could start)
    reasons, permitted = a38_models.verdict(_record(_lanes(ASTRA)), ["claude-opus-5-5", FABLE])
    assert len(reasons) == 2
    assert permitted == []
    assert "is no model a subagent session of this task ran with" in reasons[0]
    # mixed lanes: each lane is checked against what ran; the merge rule refuses the mix anyway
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
