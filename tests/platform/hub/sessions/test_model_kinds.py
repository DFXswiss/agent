"""U-HUB-sessions (ADR-079 section 4, ADR-1027): which stored credential gives a failed main session its access
(`agent_hub.sessions.model_kinds.serving`, `released`), the one rule of the resume, the recovery and the watch for both
agent programs."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from agent_hub.agents import combinations
from agent_hub.device.features import PROGRAM_PERSONAL
from agent_hub.features import ADMIN_PRIVATE_ACCESSES, MULTI_AGENT, OFF, Switches
from agent_hub.scheduler import settings
from agent_hub.sessions import model_kinds
from agent_hub.subscriptions import shared, verdict
from agent_hub.subscriptions.shared import FIRST_PROGRAM, Release
from tests.platform.kind_cases import KINDS, each_kind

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
    chosen_again: bool = False,
) -> set[str]:
    pinned = None if pin is None else [pin.program, pin.family, pin.kind]
    facts = {"reason": reason, "detail": detail, "pinned": pinned, "preference": preference, "open": chosen_again}
    return set(model_kinds.serving(facts))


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


@pytest.mark.parametrize("pin", [item for item in combinations.ALLOWED if (item.family, item.kind) in KIND_OF], ids=str)
@pytest.mark.parametrize(
    ("preference", "expected"),
    [
        (None, set().union(*KIND_OF.values())),
        ("auto", set().union(*KIND_OF.values())),
        ("subscription", {"claude_subscription", "openai_subscription"}),
        ("api_key", {"anthropic_api_key", "openai_api_key"}),
        ("platform", None),
    ],
)
def test_a_task_whose_program_the_hub_chooses_again_takes_the_kinds_of_both_programs(
    monkeypatch: pytest.MonkeyPatch, pin: combinations.Combination, preference: str | None, expected: set[str] | None
) -> None:
    """Whichever program it has: what its owner's preference walks, of either one. An owner who prefers DFX access is
    left with the pin (None). A failure for another reason is answered by no login all the same."""
    _bound(monkeypatch, on=True)
    alone = KIND_OF[pin.family, pin.kind]
    assert _serving(PINNED, pin, preference=preference, chosen_again=True) == (alone if expected is None else expected)
    assert _serving(PINNED, pin, preference=preference) == alone
    assert _serving(PINNED, pin, preference=preference, detail="device_runtime", chosen_again=True) == set()


@pytest.mark.parametrize("preference", [None, "auto", "subscription", "api_key"])
@pytest.mark.parametrize(
    "pin", [None, *(item for item in combinations.ALLOWED if (item.family, item.kind) in KIND_OF)], ids=str
)
def test_beside_a_logged_out_own_subscription_only_a_task_that_may_take_an_api_key_counts_one(
    monkeypatch: pytest.MonkeyPatch, pin: combinations.Combination | None, preference: str | None
) -> None:
    """A task pinned to a subscription of either program, or a hosted orchestrator without a pin, waits for a login; a
    pin to an API key and an owner who prefers those keep them."""
    _bound(monkeypatch, on=True)
    pinned = None if pin is None else [pin.program, pin.family, pin.kind]
    facts = {"reason": PINNED, "detail": "credential", "pinned": pinned, "preference": preference, "open": True}
    without = model_kinds.serving({**facts, "ended": None})
    takes = preference == "api_key" or (pin is not None and pin.kind == combinations.API_KEY)
    assert model_kinds.serving({**facts, "ended": True}) == (without if takes else set(KINDS))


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


@pytest.mark.parametrize("preference", ["auto", "api_key", "platform"])
@pytest.mark.parametrize("pin", [None, *combinations.ALLOWED[:5]], ids=str)
def test_a_hosted_orchestrator_accepts_the_subscription_of_its_program_whatever_its_owner_prefers(
    monkeypatch: pytest.MonkeyPatch, pin: combinations.Combination | None, preference: str
) -> None:
    _bound(monkeypatch, on=True)
    pinned = None if pin is None else [pin.program, pin.family, pin.kind]
    facts = {"reason": PINNED, "detail": "credential", "pinned": pinned, "preference": preference}
    further = pin is not None and pin.further
    assert model_kinds.accepted(facts) == model_kinds.serving(facts)
    assert model_kinds.accepted({**facts, "hosted": True}) == model_kinds.serving(facts) | {
        "openai_subscription" if further else "claude_subscription"
    }
    assert model_kinds.accepted({**facts, "hosted": True, "detail": "device_runtime"}) == set()


@pytest.mark.parametrize("preference", ["auto", "api_key", "platform"])
@pytest.mark.parametrize("pin", [None, combinations.ALLOWED[0]], ids=["unpinned", "pinned"])
def test_a_hosted_orchestrator_whose_program_the_hub_chooses_again_accepts_the_subscriptions_of_both(
    monkeypatch: pytest.MonkeyPatch, pin: combinations.Combination | None, preference: str
) -> None:
    """Also without a combination, as the hub leaves one with the first program. While the switch is off only the first
    program runs, so only its subscription counts."""
    pinned = None if pin is None else [pin.program, pin.family, pin.kind]
    facts = {"reason": PINNED, "detail": "credential", "pinned": pinned, "preference": preference, "hosted": True}
    _bound(monkeypatch, on=True)
    assert model_kinds.accepted({**facts, "open": True}).intersection(KINDS) == set(KINDS)
    assert model_kinds.accepted({**facts, "open": False}).intersection(KINDS) == {FIRST_PROGRAM[0]}
    assert model_kinds.accepted({**facts, "open": True, "detail": "device_runtime"}) == set()
    _bound(monkeypatch, on=False)
    assert model_kinds.accepted({**facts, "open": True}).intersection(KINDS) == {FIRST_PROGRAM[0]}


ORG, ADMINED, POOLED, ELSEWHERE = (str(uuid4()) for _ in range(4))
OWNER = uuid4()
FIRST_ONLY = frozenset(FIRST_PROGRAM)


class _Records:
    """A connection whose owners hold `held`: each session with a record of its task's owner, of the kind `kind`."""

    def __init__(self, *held: tuple[UUID, UUID], kind: str = FIRST_PROGRAM[0]) -> None:
        self.held = [(session, record, kind) for session, record in held]
        self.asked: list[tuple[Any, ...]] = []

    def execute(self, statement: str, params: tuple[Any, ...]) -> Any:
        assert statement == model_kinds.FURTHER
        self.asked.append(params)
        return SimpleNamespace(fetchall=lambda: self.held)


def _rule(
    monkeypatch: pytest.MonkeyPatch,
    *releases: Release,
    admin_on: bool | None = False,
    opening: frozenset[str] = frozenset({ORG, POOLED}),
    others: frozenset[str] = frozenset({ORG, POOLED}),
    platforms: frozenset[str] = frozenset({POOLED}),
    only: dict[UUID, bool] | None = None,
    refused: tuple[UUID, ...] = (),
    judged: list[Any] | None = None,
) -> list[Any]:
    """The release rule answers `releases`, the private organization `ORG` is served for `ADMINED` while the switch is
    on; None: before the first binding. The organizations `platforms` have a platform device, those of `others` another
    one; the devices of the organizations `opening` open a person's released record of the second program. `only`: the
    sessions whose task is restricted to one device, each with whether that is a platform device; the hub verifies every
    record but `refused`, and `judged` gets each read of the verdicts: the records and the platform's state. Every read
    of the rule: its organizations, the platform's state and the kinds."""
    asked: list[Any] = []

    def taking_further(
        _connection: Any, orgs: set[str], feature: str | None, *, platform: bool, elsewhere: bool
    ) -> set[str]:
        assert feature in (PROGRAM_PERSONAL, None)
        assert elsewhere is not platform  # each verdict asks for a device of its own kind
        there = platforms if platform else others
        return set(orgs) & (there if feature is None else there & opening)

    def released_in(_connection: Any, orgs: list[str], platform: Any, *, kinds: list[str]) -> list[Release]:
        asked.append((orgs, platform, kinds))
        return list(releases)

    def admin_orgs_by(_connection: Any, orgs: list[str], *, on: bool) -> dict[str, list[str]]:
        return {ORG: [ADMINED]} if on and ORG in orgs else {}

    def of_records(_connection: Any, records: Any, platform: Any, *, kinds: Any) -> dict[UUID, str]:
        assert set(kinds) <= set(KINDS)
        assert {owner for _record, owner in records} == {OWNER}
        if judged is not None:
            judged.append(({record for record, _owner in records}, platform))
        return {record: verdict.UNVERIFIABLE if record in refused else verdict.VERIFIED for record, _owner in records}

    monkeypatch.setattr(verdict, "of_records", of_records)
    monkeypatch.setattr(model_kinds, "_restricted", lambda _connection, _sessions: only or {})
    features = Switches("local", frozenset({ADMIN_PRIVATE_ACCESSES})) if admin_on else OFF
    known = None if admin_on is None else SimpleNamespace(features=features, root_key=b"root")
    monkeypatch.setattr(settings, "access", lambda: known)
    monkeypatch.setattr(model_kinds, "platform_state", lambda _connection, _key: "verified")
    monkeypatch.setattr(shared, "admin_orgs_by", admin_orgs_by)
    monkeypatch.setattr(shared, "released_in", released_in)
    monkeypatch.setattr(shared, "taking_further", taking_further)
    return asked


def _release(record: UUID, *named: str, pooled: tuple[str, ...] = (), kind: str = FIRST_PROGRAM[0]) -> Release:
    return Release(record, OWNER, kind, named, pooled)


def _waiting(org: str = ORG, kinds: frozenset[str] = FIRST_ONLY) -> model_kinds.Waiting:
    return model_kinds.Waiting(UUID(org), OWNER, kinds)


@each_kind()
@pytest.mark.parametrize("since_start", [False, True])
def test_a_further_subscription_counts_only_where_the_release_rule_gives_it(
    monkeypatch: pytest.MonkeyPatch, since_start: bool, subscription_kind: str
) -> None:
    """Named, through the operator's pool, only to another organization, to nobody: the rule is read once for all."""
    named, pooled, elsewhere, nobody = (uuid4() for _ in range(4))
    rule = _rule(
        monkeypatch,
        _release(named, ORG, kind=subscription_kind),
        _release(pooled, pooled=(POOLED,), kind=subscription_kind),
        _release(elsewhere, ELSEWHERE, kind=subscription_kind),
    )
    held = [(session, session) for session in (named, pooled, elsewhere, nobody)]
    connection: Any = _Records((named, nobody), *held, kind=subscription_kind)
    kinds = frozenset({subscription_kind})
    waiting = {session: _waiting(POOLED if session == pooled else ORG, kinds) for session, _record in held}
    assert model_kinds.released(connection, waiting, since_start=since_start) == {named, pooled}
    assert rule == [(sorted([ORG, POOLED]), "verified", [subscription_kind])]
    assert connection.asked == [(list(waiting), [OWNER] * 4, [subscription_kind], since_start)]


@each_kind()
def test_the_operators_pool_counts_only_where_the_task_may_run_on_a_platform_device(
    monkeypatch: pytest.MonkeyPatch, subscription_kind: str
) -> None:
    """One record released by name, one through the pool alone; a task restricted to a platform device, one to another
    device and one to none. A platform device judges with the verified platform state, every other one without."""
    named, pooled = uuid4(), uuid4()
    held = {(place, record): uuid4() for place in ("platform", "other", "any") for record in (named, pooled)}
    only = {session: place == "platform" for (place, _record), session in held.items() if place != "any"}
    judged: list[Any] = []
    given = [
        _release(named, ORG, kind=subscription_kind),
        _release(pooled, pooled=(ORG,), kind=subscription_kind),
    ]
    _rule(monkeypatch, *given, only=only, judged=judged, platforms=frozenset({ORG}))
    connection: Any = _Records(*((session, key[1]) for key, session in held.items()), kind=subscription_kind)
    waiting = {session: _waiting(kinds=frozenset({subscription_kind})) for session in held.values()}
    found = model_kinds.released(connection, waiting)
    assert {key for key, session in held.items() if session in found} == held.keys() - {("other", pooled)}
    assert judged == [({named}, None), ({named, pooled}, "verified")]


@each_kind()
@pytest.mark.parametrize("on_platform", [None, True, False])
def test_a_released_subscription_the_hub_cannot_verify_does_not_count(
    monkeypatch: pytest.MonkeyPatch, subscription_kind: str, on_platform: bool | None
) -> None:
    session, forged, good = (uuid4() for _ in range(3))
    only = {} if on_platform is None else {session: on_platform}
    given = [_release(record, ORG, kind=subscription_kind) for record in (forged, good)]
    _rule(monkeypatch, *given, only=only, refused=(forged,), platforms=frozenset({ORG}))
    waiting = {session: _waiting(kinds=frozenset({subscription_kind}))}
    alone: Any = _Records((session, forged), kind=subscription_kind)
    assert model_kinds.released(alone, waiting) == set()
    beside: Any = _Records((session, forged), (session, good), kind=subscription_kind)
    assert model_kinds.released(beside, waiting) == {session}


@each_kind()
def test_a_released_subscription_counts_only_while_a_device_of_the_organization_opens_it(
    monkeypatch: pytest.MonkeyPatch, subscription_kind: str
) -> None:
    """Every device opens a released one of the first program, one of the second only a device that announced it."""
    record = uuid4()
    waiting = {record: _waiting(kinds=frozenset({subscription_kind}))}
    connection: Any = _Records((record, record), kind=subscription_kind)
    release = _release(record, ORG, kind=subscription_kind)
    for opening in (frozenset({ORG}), frozenset({ELSEWHERE})):
        _rule(monkeypatch, release, opening=opening)
        opened = release.needs() is None or ORG in opening
        assert model_kinds.released(connection, waiting) == ({record} if opened else set())


@each_kind()
@pytest.mark.parametrize("on_platform", [True, False])
def test_the_operators_pool_counts_only_while_the_organization_has_a_platform_device(
    monkeypatch: pytest.MonkeyPatch, on_platform: bool, subscription_kind: str
) -> None:
    """The decision reads the pool for no other device, of either program; one the use names as well needs none."""
    pooled, both = uuid4(), uuid4()
    _rule(
        monkeypatch,
        _release(pooled, pooled=(POOLED,), kind=subscription_kind),
        _release(both, POOLED, pooled=(POOLED,), kind=subscription_kind),
        platforms=frozenset({POOLED}) if on_platform else frozenset(),
    )
    connection: Any = _Records((pooled, pooled), (both, both), kind=subscription_kind)
    waiting = {session: _waiting(POOLED, frozenset({subscription_kind})) for session in (pooled, both)}
    assert model_kinds.released(connection, waiting) == ({pooled, both} if on_platform else {both})


@each_kind()
@pytest.mark.parametrize("there", [True, False], ids=["with-the-platform-state", "without-it"])
@pytest.mark.parametrize("devices", ["platform", "other", "both"])
def test_a_verdict_counts_only_while_the_organization_has_a_device_it_is_for(
    monkeypatch: pytest.MonkeyPatch, subscription_kind: str, devices: str, there: bool
) -> None:
    """A record that verifies only with the platform state counts for a platform device alone, one that verifies only
    without it for every other device alone: without such a device no attempt could open it."""
    record, has = uuid4(), frozenset({ORG})
    _rule(
        monkeypatch,
        _release(record, ORG, kind=subscription_kind),
        platforms=has if devices != "other" else frozenset(),
        others=has if devices != "platform" else frozenset(),
    )

    def of_records(_connection: Any, records: Any, platform: Any, *, kinds: Any) -> dict[UUID, str]:
        state = verdict.VERIFIED if (platform is not None) is there else verdict.UNVERIFIABLE
        return {record: state for record, _owner in records}

    monkeypatch.setattr(verdict, "of_records", of_records)
    connection: Any = _Records((record, record), kind=subscription_kind)
    waiting = {record: _waiting(kinds=frozenset({subscription_kind}))}
    matched = devices == "both" or (devices == "platform") is there
    assert model_kinds.released(connection, waiting) == ({record} if matched else set())


@each_kind()
def test_a_released_subscription_of_another_kind_does_not_serve_the_session(
    monkeypatch: pytest.MonkeyPatch, subscription_kind: str
) -> None:
    """Two sessions of one owner, each pinned to another kind: a record serves only the session of its kind."""
    session, other, record = (uuid4() for _ in range(3))
    _rule(monkeypatch, _release(record, ORG, kind=subscription_kind))
    connection: Any = _Records((session, record), (other, record), kind=subscription_kind)
    rest = frozenset(KINDS) - {subscription_kind}
    waiting = {session: _waiting(kinds=frozenset({subscription_kind})), other: _waiting(kinds=rest)}
    assert model_kinds.released(connection, waiting) == {session}
    assert connection.asked == [([session, other], [OWNER] * 2, sorted(KINDS), False)]


@pytest.mark.parametrize("admin_on", [True, False])
def test_an_admins_private_organization_counts_the_releases_it_is_served_for(
    monkeypatch: pytest.MonkeyPatch, admin_on: bool
) -> None:
    record = uuid4()
    rule = _rule(monkeypatch, _release(record, ADMINED), admin_on=admin_on)
    connection: Any = _Records((record, record))
    assert model_kinds.released(connection, {record: _waiting()}) == ({record} if admin_on else set())
    assert rule == [(sorted([ORG, ADMINED]) if admin_on else [ORG], "verified", list(FIRST_PROGRAM))]


def test_before_the_first_binding_no_pool_and_no_admin_organization_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    record = uuid4()
    rule = _rule(monkeypatch, admin_on=None)
    connection: Any = _Records((record, record))
    assert model_kinds.released(connection, {record: _waiting()}) == set()
    assert rule == [([ORG], None, list(FIRST_PROGRAM))]


@each_kind()
def test_the_rule_is_read_only_for_a_record_it_may_release(
    monkeypatch: pytest.MonkeyPatch, subscription_kind: str
) -> None:
    """A session no subscription serves reads nothing, an owner without one only that."""
    rule = _rule(monkeypatch)
    connection: Any = _Records()
    others = [frozenset({kind}) for kind in model_kinds.MODEL_KINDS if kind not in KINDS]
    assert model_kinds.released(connection, {uuid4(): _waiting(kinds=kinds) for kinds in others}) == set()
    assert connection.asked == []
    assert model_kinds.released(connection, {uuid4(): _waiting(kinds=frozenset({subscription_kind}))}) == set()
    assert (len(connection.asked), rule) == (1, [])
