"""Parity of the hub's A38 review rule of a merge (`agent_hub.automerge.rules.review`, ADR-1316 P5) with the device's
original (`agent_runner.github.review_rule`, with the reason tests of `agent_cli.a38_review` it calls), as ADR-1137
section 5 does for `pulls.a38_reviews`: the same choices of the guard, review blocks, facts and bases give the same
words, codes, texts and requirement."""

from __future__ import annotations

import asyncio
import itertools
import json
from types import SimpleNamespace
from typing import Any

import pytest

from agent_cli import a38_review as guard
from agent_hub.agents import acceptance
from agent_hub.automerge.rules import policy as hub_policy
from agent_hub.automerge.rules import review
from agent_runner.github import approval_gate, approval_policy, review2_decision
from agent_runner.github import review_rule as device

HEAD = "a" * 40
OTHER = "b" * 40
MODEL = "claude-opus-5-5"


def block(payload: Any, *, fences: int = 1) -> str:
    fence = "```json\n" + (payload if isinstance(payload, str) else json.dumps(payload)) + "\n```\n"
    return f"Review\n{guard.REVIEW_BEGIN}\n{fence * fences}{guard.REVIEW_END}\n"


def lanes(*models: str | None, result: str = "pass") -> list[dict[str, Any]]:
    return [{"id": f"l{i}", "result": result, "model_number": model} for i, model in enumerate(models)]


PAYLOADS: list[Any] = [
    {"schema": "a38-review/v2", "head": HEAD, "defects": 0, "lanes": lanes(MODEL, MODEL)},
    {"schema": "a38-review/v2", "head": HEAD.upper(), "defects": 0, "lanes": lanes(MODEL)},
    {"schema": "a38-review/v2", "head": OTHER, "defects": 0, "lanes": lanes(MODEL)},
    {"schema": "a38-review/v2", "head": HEAD, "defects": 2, "lanes": lanes(MODEL)},
    {"schema": "a38-review/v2", "head": HEAD, "defects": False, "lanes": lanes(MODEL)},
    {"schema": "a38-review/v2", "head": HEAD, "defects": 0.0, "lanes": lanes(MODEL)},
    {"schema": "a38-review/v2", "defects": 0, "lanes": lanes(MODEL)},
    {"schema": "a38-review/v2", "head": HEAD, "defects": 0, "lanes": lanes(MODEL, "other")},
    {"schema": "a38-review/v2", "head": HEAD, "defects": 0, "lanes": lanes(MODEL, result="n_a")},
    {"schema": "a38-review/v2", "head": HEAD, "defects": 0, "lanes": "x"},
    {"schema": "a38-review/v2", "head": HEAD, "defects": 0, "lanes": ["x", *lanes(MODEL)]},
    {"schema": "a38-review/v1", "head": HEAD, "defects": 0, "lanes": lanes(MODEL)},
    {"head": HEAD, "defects": 0},
    [],
]
BODIES: list[Any] = [block(payload) for payload in PAYLOADS] + [
    "",
    None,
    "no block",
    block({"head": HEAD}, fences=2),
    block("{not json"),
    block('{"head": 1, "head": 2}'),
    f"{guard.REVIEW_END}{guard.REVIEW_BEGIN}",
    block({"head": HEAD, "defects": float("nan")}),
]
STATUSES = ("clear", "absent", "blocking", "review ancestry unavailable", "review head 0123456789ab is not the current"
            " head 0123456789ac", "something else")  # fmt: skip
REASONS: tuple[list[str], ...] = (
    [],
    ["review ancestry unavailable"],
    ["review head 0123456789ab is not the current head 0123456789ac"],
    ["review head does not match the pull request"],
    ["review head does not match the pull request (review head 0123456789ab, current head 0123456789ac)"],
    ["review head does not match the pull request (review head 0123456789AB, current head 0123456789ac)"],
    ["review comment body missing"],
)
WORDS = ("ok", "missing", "stale", "unread", "clean", "defects", "model", "none", "other")


def test_review1_agrees() -> None:
    for first, reasons in itertools.product((None, {"body": "x"}), REASONS):
        assert review.review1_of(first, list(reasons)) == device.review1_of(first, list(reasons))
    for reason in (*(r for rs in REASONS for r in rs), None, 5):
        assert review.is_stale_review_reason(reason) == guard.is_stale_review_reason(reason)
        assert review.is_wrong_head_reason(reason) == guard.is_wrong_head_reason(reason)


@pytest.mark.parametrize("body", BODIES)
def test_review2_agrees(body: Any) -> None:
    second = {"body": body}
    for status, model, head in itertools.product(STATUSES, (None, MODEL), (HEAD, OTHER)):
        for chosen in (second, None):
            assert review.review2_of(status, chosen, model, head=head) == device.review2_of(
                status, chosen, model, head=head
            ), (status, model, head)


def test_model_named_agrees() -> None:
    for payload in PAYLOADS:
        if isinstance(payload, dict):
            assert review.model_named(payload, MODEL) == device.model_named(payload, MODEL)


def test_codes_texts_and_reports_agree() -> None:
    for first, second in itertools.product(WORDS, repeat=2):
        facts, expected = review.Reviews(first, second), device.Reviews(first, second)
        assert review.code(facts) == device.code(expected)
        assert review.report(facts) == device.report(expected)
    for found, model in itertools.product(review.CODES, (None, MODEL)):
        assert review.refusal_text(found, model) == device.refusal_text(found, model)
    assert review.CODES == device.CODES
    assert (review.UNREAD_FACTS.review1, review.UNREAD_FACTS.review2) == (
        device.UNREAD_FACTS.review1,
        device.UNREAD_FACTS.review2,
    )


PREFERRED, PROGRAM = "gpt-6.3-astra", "codex-app-server"


def base(reviews: str, model: str | None, preferred: str | None = None) -> SimpleNamespace:
    """A base as both copies read it; `preferred` names a preferred Review 2 model of the second program (ADR-1882)."""
    return SimpleNamespace(reviews=reviews, review2_model=model, review2_preferred=preferred,
                           review2_program=None if preferred is None else PROGRAM)  # fmt: skip


BASES = (None, base("a38", MODEL), base("a38", None), base("none", None), base("a38", MODEL, PREFERRED),
         base("none", MODEL, PREFERRED))  # fmt: skip


@pytest.mark.parametrize("accepted", [True, False])
@pytest.mark.parametrize(("serves", "override", "central"), list(itertools.product((True, False), BASES, BASES)))
def test_the_requirement_of_a_base_agrees(
    serves: bool, override: Any, central: Any, accepted: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also for a base naming a preferred model, its program accepted and pending: the hub's copy takes its own decision
    (`policy.decide`), the device the one the hub named in its device state (`review2_decision`) - the same model."""
    policy = SimpleNamespace(serves=lambda _repo: serves, rule=SimpleNamespace(base=lambda _ref: central))

    async def rule_of(_client: Any, _policy: Any, _repo: str) -> Any:
        return SimpleNamespace(base=lambda _ref: override)

    monkeypatch.setattr(approval_policy, "load", lambda: policy)
    monkeypatch.setattr(approval_gate, "rule_of", rule_of)
    monkeypatch.setattr(acceptance, "accepted", lambda program: accepted and program == PROGRAM)
    monkeypatch.setattr(hub_policy, "gates_take_decision", lambda: True)  # every gate-work device takes it (ADR-1932)
    # the device state as the hub builds it (`Policy.decisions`) for the base in force
    in_force = override if override is not None else central
    hub_rule: Any = SimpleNamespace(rule=SimpleNamespace(bases={} if in_force is None else {"develop": in_force}))
    review2_decision.take({"review2_models": hub_policy.Policy.decisions(hub_rule)})
    try:
        expected = asyncio.run(device.requirement(None, "o/r", "develop"))  # type: ignore[arg-type]
    finally:
        review2_decision.forget()
    found = review.requirement_of(serves, override, central)
    assert (None if found is None else found.model) == (None if expected is None else expected.model)
    assert (found is None) == (expected is None)
    if found is not None and in_force is not None and in_force.review2_preferred is not None:
        assert found.model == (PREFERRED if accepted else MODEL)
