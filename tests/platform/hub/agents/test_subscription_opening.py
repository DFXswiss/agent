"""Which devices open an access, and where an own login gives way to another record of its account
(`agent_hub.subscriptions.opening`), for both kinds of subscriptions, without a database.

The reads are the stand-ins of `_scene`; their statements run against PostgreSQL in the suites of the access decision,
the choice, the placement and the reviewer's request."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.agents import choice, combinations, programs
from agent_hub.db import kept
from agent_hub.device.features import PROGRAM_PERSONAL, PROGRAM_RECORDS
from agent_hub.handling import settings as handling_settings
from agent_hub.scheduler import reach, settings
from agent_hub.subscription_kinds import BY_KIND
from agent_hub.subscriptions import opening, shared, verdict
from agent_hub.subscriptions.opening import Machine, Opening
from tests.platform.kind_cases import each_kind

OWNER, MEMBER, ORG = UUID(int=1), UUID(int=2), UUID(int=3)
RECORD = UUID(int=4)
A, B, PLATFORM = "device-a", "device-b", "device-platform"
NONE: Any = None  # every reader of the database is replaced
EVERY = frozenset({PROGRAM_PERSONAL, PROGRAM_RECORDS})


def _scene(
    monkeypatch: pytest.MonkeyPatch,
    keys: dict[str, set[str]],
    *,
    held: tuple[UUID, str, bool] | None = (MEMBER, "user", False),
    announced: dict[str, frozenset[str]] | None = None,
    verified: bool = True,
) -> None:
    """The own login of `OWNER` names the account of `RECORD` (`held`: its owner, that one's kind and its primary mark;
    None: no other record names it). `keys`: by device, the owners whose credential key it holds."""
    features = announced or {}
    machines = [Machine(name, features.get(name, EVERY), name == PLATFORM) for name in (A, B, PLATFORM) if name in keys]

    def owners(_connection: Any, devices: Any, asked: Any) -> dict[str, set[str]]:
        return {device: keys[device] & set(asked) for device in devices}

    judged = verdict.VERIFIED if verified else verdict.UNVERIFIABLE
    monkeypatch.setattr(kept, "rows", lambda *_: [] if held is None else [(RECORD, *held)])
    monkeypatch.setattr(verdict, "of_records", lambda *_args, **_kinds: {RECORD: judged})
    monkeypatch.setattr(opening, "owners_by_device", owners)
    monkeypatch.setattr(opening, "named", lambda _c, devices: [item for item in machines if item.id in set(devices)])
    monkeypatch.setattr(opening, "of_org", lambda *_: machines)


def _family(kind: str) -> str | None:
    return None if kind in shared.walk_kinds() else BY_KIND[kind].family


def _yields(kind: str) -> tuple[frozenset[str], opening.Yields]:
    """Where the own login gives way: on the devices given, and in the organization."""
    on = opening.yields_on(NONE, OWNER, _family(kind), [A, B], lambda: None)
    return on, opening.yields_in(NONE, OWNER, _family(kind), ORG, lambda: None)


@each_kind()
def test_an_own_login_gives_way_only_on_a_device_that_holds_the_key_of_the_other_records_owner(
    monkeypatch: pytest.MonkeyPatch, subscription_kind: str
) -> None:
    """Review 2 of #3707: every device announced the feature, but the key of the member who released the record decides
    where it serves in the own login's place."""
    own, other = str(OWNER), str(MEMBER)
    _scene(monkeypatch, {A: {own}, B: {own}})
    assert _yields(subscription_kind) == (frozenset(), opening.Yields())
    _scene(monkeypatch, {A: {own}, B: {own, other}})
    assert _yields(subscription_kind) == (frozenset({B}), opening.Yields(frozenset({B})))
    _scene(monkeypatch, {A: {own, other}, B: {own, other}})
    both = frozenset({A, B})
    assert _yields(subscription_kind) == (both, opening.Yields(both, everywhere=True))
    # a device that opens neither keeps nobody's login
    _scene(monkeypatch, {A: set(), B: {own, other}})
    assert _yields(subscription_kind)[1].everywhere


@each_kind()
@pytest.mark.parametrize("why", ["no other record", "not verified"])
def test_an_own_login_without_a_verified_record_of_its_account_never_gives_way(
    monkeypatch: pytest.MonkeyPatch, subscription_kind: str, why: str
) -> None:
    keys = {A: {str(OWNER), str(MEMBER)}, B: {str(OWNER), str(MEMBER)}}
    _scene(monkeypatch, keys, held=None if why == "no other record" else (MEMBER, "user", False), verified=False)
    assert _yields(subscription_kind) == (frozenset(), opening.Yields())


@each_kind()
@pytest.mark.parametrize(
    ("held", "feature"),
    [((ORG, "org", True), None), ((ORG, "org", False), PROGRAM_RECORDS), ((MEMBER, "user", False), PROGRAM_PERSONAL)],
    ids=["primary", "further", "released"],
)
def test_the_feature_of_the_other_record_decides_as_well(
    monkeypatch: pytest.MonkeyPatch, subscription_kind: str, held: tuple[UUID, str, bool], feature: str | None
) -> None:
    """Every runner opens a record of the first program; one of the second needs the feature of its holder."""
    needs = None if _family(subscription_kind) is None else feature
    keys = {A: {str(OWNER), str(held[0])}, B: {str(OWNER), str(held[0])}}
    announced = {A: frozenset[str](), B: frozenset({feature} if feature else ())}
    _scene(monkeypatch, keys, held=held, announced=announced)
    found = opening.substitutes(NONE, OWNER, _family(subscription_kind), lambda: None)
    assert found == (Opening(str(held[0]), needs),)
    assert _yields(subscription_kind)[0] == ({A, B} if needs is None else {B})


def test_a_new_child_goes_to_a_device_that_opens_its_access(monkeypatch: pytest.MonkeyPatch) -> None:
    """`serving`: by the owner's key, the feature and, for the operator's pool, a platform device; while no device holds
    the key yet the runners alone decide, and with none of those either there is no condition."""
    member = str(MEMBER)
    _scene(monkeypatch, {A: {member}, B: set(), PLATFORM: {member}}, announced={B: EVERY, PLATFORM: EVERY, A: EVERY})
    machines = opening.of_org(NONE, ORG, None)
    pooled = Opening(member, PROGRAM_PERSONAL, pooled=True)
    assert opening.serving(NONE, machines, {pooled}) == frozenset({PLATFORM})
    assert opening.serving(NONE, machines, {Opening(member)}) == frozenset({A, PLATFORM})
    assert opening.serving(NONE, machines, {pooled, Opening(member)}) == frozenset({A, PLATFORM})
    stranger = str(UUID(int=9))
    assert opening.serving(NONE, machines, {Opening(stranger, pooled=True)}) == frozenset({PLATFORM})
    assert opening.serving(NONE, machines[:2], {pooled}) is None
    # a record judged per kind of device serves only where it verifies
    own, central = verdict.Where(there=False), verdict.Where(elsewhere=False)
    assert opening.serving(NONE, machines, {Opening(member, where=own)}) == frozenset({A})
    assert opening.serving(NONE, machines, {Opening(member, where=central)}) == frozenset({PLATFORM})
    assert opening.serving(NONE, machines, {Opening(member, where=own), pooled}) == frozenset({A, PLATFORM})


def test_the_opening_of_a_release_is_the_one_of_its_rule() -> None:
    kind = "openai_subscription"
    pooled = shared.Release(RECORD, MEMBER, kind, (), (str(ORG),))
    assert Opening.of(pooled) == Opening(str(MEMBER), PROGRAM_PERSONAL, pooled=True)
    named = shared.Release(RECORD, MEMBER, kind, (str(ORG),), ())
    assert Opening.of(named) == Opening(str(MEMBER), PROGRAM_PERSONAL)


@pytest.mark.parametrize("devices", [None, frozenset({A})])
def test_the_devices_are_no_part_of_a_combination(devices: frozenset[str] | None) -> None:
    """Two combinations are equal whatever opens them: the pin of a task and the row of a child name none."""
    [first, *_others] = combinations.ALLOWED
    named = replace(first, devices=devices)
    assert named == first
    assert hash(named) == hash(first)


def test_the_choice_judges_a_model_for_a_subscription(monkeypatch: pytest.MonkeyPatch) -> None:
    """`choice._models` compares subscriptions, so a model of the family that only its API key runs is none of them."""
    asked = choice.Asked(OWNER, ORG, UUID(int=5), b"", datetime(2026, 12, 28, tzinfo=UTC))
    kinds: list[str | None] = []

    def session_model(_family: str, *_models: str | None, kind: str | None = None) -> str | None:
        kinds.append(kind)
        return None

    monkeypatch.setattr(settings, "access", lambda: None)
    monkeypatch.setattr(programs, "session_model", session_model)
    monkeypatch.setattr(handling_settings, "fits", lambda *_: None)
    facts: Any = SimpleNamespace(model=None)
    choice._models(NONE, asked, facts)
    assert kinds == [combinations.SUBSCRIPTION]


def test_a_view_without_a_device_judges_by_the_devices_of_the_sessions_organization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`reach._opened`: a record another organization releases as well counts only while a device of the session's own
    one opens it, as `shared.startable` judges."""
    here, there = str(ORG), str(UUID(int=8))
    opens: set[tuple[str, str | None, bool]] = {(there, PROGRAM_PERSONAL, False), (there, PROGRAM_PERSONAL, True)}

    def taking(_connection: Any, orgs: Any, feature: str | None, *, platform: bool = False) -> set[str]:
        assert set(orgs) == {here}
        return {org for org in orgs if (org, feature, platform) in opens}

    monkeypatch.setattr(shared, "taking_further", taking)
    named = reach._Record("named", "m", frozenset({here, there}), needs=PROGRAM_PERSONAL)
    pooled = reach._Record("pooled", "m", frozenset(), pooled=frozenset({here}), needs=PROGRAM_PERSONAL)
    plain = reach._Record("plain", "m", frozenset({there}))
    assert reach._opened(NONE, here, [named, pooled, plain]) == [plain]
    opens.add((here, PROGRAM_PERSONAL, False))
    assert reach._opened(NONE, here, [named, pooled, plain]) == [named, plain]
    opens.add((here, PROGRAM_PERSONAL, True))
    assert reach._opened(NONE, here, [named, pooled, plain]) == [named, pooled, plain]
