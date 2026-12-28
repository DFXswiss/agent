"""U-HUB-sessions (ADR-079 section 4, ADR-1027): which stored credential gives a failed main session its access
(`agent_hub.sessions.model_kinds.serving`, `usable`), the one rule of the resume, the recovery and the watch for both
agent programs."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from agent_hub.agents import combinations
from agent_hub.features import ADMIN_PRIVATE_ACCESSES, MULTI_AGENT, OFF, Switches
from agent_hub.scheduler import settings
from agent_hub.sessions import model_kinds
from agent_hub.subscriptions import shared
from agent_hub.subscriptions.shared import FIRST_PROGRAM, Release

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
    return set(model_kinds.serving({"reason": reason, "detail": detail, "pinned": pinned, "preference": preference}))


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


ORG, ADMINED, POOLED, ELSEWHERE = (str(uuid4()) for _ in range(4))
OWNER = uuid4()
NOBODY: Any = None
"""No connection: the reads of the release rule are the test's (`_released`)."""


def _released(monkeypatch: pytest.MonkeyPatch, *releases: Release, admin_on: bool = False) -> list[list[str]]:
    """The release rule answers `releases`, the private organization `ORG` is served for `ADMINED` while the switch is
    on; the organizations of every read of the rule."""
    asked: list[list[str]] = []
    features = Switches("local", frozenset({ADMIN_PRIVATE_ACCESSES})) if admin_on else OFF

    def released_in(_connection: Any, orgs: list[str], platform: Any) -> list[Release]:
        assert platform == "verified"
        asked.append(orgs)
        return list(releases)

    def admin_orgs_by(_connection: Any, orgs: list[str], *, on: bool) -> dict[str, list[str]]:
        return {ORG: [ADMINED]} if on and ORG in orgs else {}

    monkeypatch.setattr(settings, "access", lambda: SimpleNamespace(features=features, root_key=b"root"))
    monkeypatch.setattr(model_kinds, "platform_state", lambda _connection, _key: "verified")
    monkeypatch.setattr(shared, "admin_orgs_by", admin_orgs_by)
    monkeypatch.setattr(shared, "released_in", released_in)
    return asked


def _holding(kinds: set[str], *held: tuple[str, UUID | None], org: str = ORG) -> model_kinds.Holding:
    records = [[kind, None if record is None else str(record)] for kind, record in held]
    return model_kinds.Holding(UUID(org), OWNER, frozenset(kinds), records)


def _release(record: UUID, *named: str, pooled: tuple[str, ...] = ()) -> Release:
    return Release(record, OWNER, FIRST_PROGRAM, named, pooled)


@pytest.mark.parametrize("kind", model_kinds.MODEL_KINDS)
def test_an_own_access_of_a_serving_kind_counts_without_a_read_of_the_releases(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    asked = _released(monkeypatch)
    key, other, nothing = uuid4(), uuid4(), uuid4()
    [another] = {FIRST_PROGRAM, "openai_subscription"} - {kind} if "subscription" in kind else {FIRST_PROGRAM}
    holdings = {key: _holding({kind}, (kind, None)), other: _holding({kind}, (another, None)), nothing: _holding(set())}
    assert model_kinds.usable(NOBODY, holdings) == {key}
    assert asked == []


@pytest.mark.parametrize("kind", [FIRST_PROGRAM, "openai_subscription"])
def test_a_further_subscription_counts_only_where_the_release_rule_gives_it(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The releases are read once for every task: named, through the operator's pool, to another organization, not at
    all, and of a kind that does not serve the session."""
    named, pooled, elsewhere, unreleased = (uuid4() for _ in range(4))
    asked = _released(
        monkeypatch, _release(named, ORG), _release(pooled, pooled=(POOLED,)), _release(elsewhere, ELSEWHERE)
    )
    holdings = {
        named: _holding({kind}, (kind, unreleased), (kind, named)),
        pooled: _holding({kind}, (kind, pooled), org=POOLED),
        elsewhere: _holding({kind}, (kind, elsewhere)),
        unreleased: _holding({kind}, (kind, unreleased)),
        OWNER: _holding({"anthropic_api_key"}, (kind, named)),
    }
    assert model_kinds.usable(NOBODY, holdings) == {named, pooled}
    assert asked == [sorted([ORG, POOLED])]


@pytest.mark.parametrize("admin_on", [True, False])
def test_an_admins_private_organization_counts_the_releases_it_is_served_for(
    monkeypatch: pytest.MonkeyPatch, admin_on: bool
) -> None:
    record = uuid4()
    asked = _released(monkeypatch, _release(record, ADMINED), admin_on=admin_on)
    holdings = {record: _holding({FIRST_PROGRAM}, (FIRST_PROGRAM, record))}
    assert model_kinds.usable(NOBODY, holdings) == ({record} if admin_on else set())
    assert asked == [sorted([ORG, ADMINED]) if admin_on else [ORG]]


def test_before_the_first_binding_no_pool_and_no_admin_organization_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Any] = []
    record = uuid4()

    def released_in(_connection: Any, orgs: list[str], platform: Any) -> list[Release]:
        seen.append((orgs, platform))
        return []

    monkeypatch.setattr(settings, "access", lambda: None)
    monkeypatch.setattr(shared, "released_in", released_in)
    assert model_kinds.usable(NOBODY, {record: _holding({FIRST_PROGRAM}, (FIRST_PROGRAM, record))}) == set()
    assert seen == [([ORG], None)]
