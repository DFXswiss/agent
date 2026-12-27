"""U-HUB-sessions (ADR-079 section 4, ADR-1027): which stored credential gives a failed main session its access
(`agent_hub.sessions.model_kinds.serving`), the one rule of the resume, the recovery and the watch for both agent
programs."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent_hub.agents import combinations
from agent_hub.features import MULTI_AGENT, OFF, Switches
from agent_hub.scheduler import settings
from agent_hub.sessions import model_kinds

UNPINNED, PINNED = model_kinds.REASONS
FIRST = set(model_kinds.FIRST_KINDS)
KIND_OF = {
    ("claude", "subscription"): {"claude_subscription"},
    ("claude", "api_key"): {"anthropic_api_key"},
    ("openai", "subscription"): {"openai_subscription"},
    ("openai", "api_key"): {"openai_api_key"},
}


def _bound(monkeypatch: pytest.MonkeyPatch, *, on: bool) -> None:
    features = Switches("local", frozenset({MULTI_AGENT})) if on else OFF
    monkeypatch.setattr(settings, "access", lambda: SimpleNamespace(features=features))


def _serving(
    reason: str | None,
    pin: combinations.Combination | None = None,
    *,
    detail: str | None = "credential",
    preference: str | None = None,
) -> set[str]:
    pinned = None if pin is None else [pin.program, pin.family, pin.kind]
    return set(
        model_kinds.serving({"reason": reason, "detail": detail, "pinned": pinned, "preference": preference})
    )


def test_the_kinds_of_both_programs_are_named() -> None:
    assert set(model_kinds.MODEL_KINDS) == set().union(*KIND_OF.values())


@pytest.mark.parametrize("reason", model_kinds.REASONS)
@pytest.mark.parametrize("pin", combinations.ALLOWED, ids=str)
def test_a_pinned_task_takes_exactly_its_kind(
    monkeypatch: pytest.MonkeyPatch, pin: combinations.Combination, reason: str
) -> None:
    """Whatever the owner prefers; DFX access and the relayed family have no record a runner opens."""
    _bound(monkeypatch, on=True)
    expected = KIND_OF.get((pin.family, pin.kind), set())
    assert _serving(reason, pin, preference="api_key") == _serving(reason, pin) == expected


@pytest.mark.parametrize("pin", combinations.ALLOWED, ids=str)
def test_while_the_switch_is_off_the_first_program_runs_unpinned_and_no_other_runs(
    monkeypatch: pytest.MonkeyPatch, pin: combinations.Combination
) -> None:
    expected = FIRST if pin.program == combinations.CLAUDE_CODE else set()
    _bound(monkeypatch, on=False)
    assert _serving(UNPINNED, pin) == expected
    monkeypatch.setattr(settings, "access", lambda: None)  # before the first binding
    assert _serving(UNPINNED, pin) == expected


@pytest.mark.parametrize(
    ("preference", "expected"),
    [
        (None, FIRST),
        ("auto", FIRST),
        ("subscription", {"claude_subscription"}),
        ("api_key", {"anthropic_api_key"}),
        ("platform", set()),
    ],
)
def test_a_task_without_a_pin_follows_the_preference(
    monkeypatch: pytest.MonkeyPatch, preference: str | None, expected: set[str]
) -> None:
    _bound(monkeypatch, on=True)
    assert _serving(UNPINNED, preference=preference) == expected


def test_no_credential_answers_another_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    _bound(monkeypatch, on=True)
    pin = combinations.ALLOWED[3]
    others = [detail for detail in combinations.DETAILS if detail != combinations.CREDENTIAL]
    assert [_serving(PINNED, pin, detail=detail) for detail in (None, *others)] == [set()] * (len(others) + 1)
    assert _serving("agent_exited", pin) == _serving(None) == set()
