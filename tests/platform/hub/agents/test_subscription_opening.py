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
from agent_hub.credentials import eligibility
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
    orgs: tuple[UUID, ...] = (ORG,),
    admin: dict[str, tuple[str, ...]] | None = None,
) -> None:
    """The own login of `OWNER` names the account of `RECORD` (`held`: its owner, that one's kind and its primary mark;
    None: no other record names it), which serves the sessions of `orgs`. `keys`: by device, the owners whose credential
    key it holds; `admin`: by device, the organizations the session's private one is served for there."""
    features = announced or {}
    machines = [Machine(name, features.get(name, EVERY), name == PLATFORM) for name in (A, B, PLATFORM) if name in keys]

    def owners(_connection: Any, devices: Any, asked: Any) -> dict[str, set[str]]:
        return {device: keys[device] & set(asked) for device in devices}

    def admin_orgs(_connection: Any, org: Any, owner: Any, devices: Any, *, on: bool) -> dict[str, tuple[str, ...]]:
        assert (org, owner, on) == (ORG, OWNER, True)
        return {device: found for device, found in (admin or {}).items() if device in devices}

    served = [str(org) for org in orgs]
    monkeypatch.setattr(shared, "admin_orgs_by_device", admin_orgs)
    judged = verdict.VERIFIED if verified else verdict.UNVERIFIABLE
    monkeypatch.setattr(kept, "rows", lambda *_: [] if held is None else [(RECORD, *held, served)])
    monkeypatch.setattr(verdict, "of_records", lambda *_args, **_kinds: {RECORD: judged})
    monkeypatch.setattr(opening, "owners_by_device", owners)
    monkeypatch.setattr(opening, "named", lambda _c, devices: [item for item in machines if item.id in set(devices)])
    monkeypatch.setattr(opening, "of_org", lambda *_: machines)


def _family(kind: str) -> str | None:
    return None if kind in shared.walk_kinds() else BY_KIND[kind].family


def _yields(kind: str, *, private: bool = False) -> tuple[frozenset[str], opening.Yields]:
    """Where the own login gives way: on the devices given, and in the organization."""
    on = opening.yields_on(NONE, OWNER, _family(kind), [A, B], lambda: None, org=ORG, private=private)
    return on, opening.yields_in(NONE, OWNER, _family(kind), ORG, lambda: None, private=private)


@each_kind()
def test_a_record_of_another_organization_takes_no_own_logins_place(
    monkeypatch: pytest.MonkeyPatch, subscription_kind: str
) -> None:
    """The border between organizations: every device opens the record of the same account, but it is released for
    another organization of the owner, so no session of this one runs on it - unless this one is an admin's private
    organization, and then only on a device that admits it (`model.admin_private`)."""
    other, both = UUID(int=8), {str(OWNER), str(MEMBER)}
    keys = {A: both, B: both}
    _scene(monkeypatch, keys, orgs=(other,))
    assert _yields(subscription_kind) == _yields(subscription_kind, private=True) == (frozenset(), opening.Yields())
    _scene(monkeypatch, keys, orgs=(other,), admin={B: (str(other),)})
    assert _yields(subscription_kind) == (frozenset(), opening.Yields())  # the switch is off
    assert _yields(subscription_kind, private=True) == (frozenset({B}), opening.Yields(frozenset({B})))
    _scene(monkeypatch, keys, orgs=(ORG, other))
    assert _yields(subscription_kind) == (frozenset({A, B}), opening.Yields(frozenset({A, B}), everywhere=True))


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
    assert found == (Opening(str(held[0]), needs, orgs=frozenset({str(ORG)})),)
    assert _yields(subscription_kind)[0] == ({A, B} if needs is None else {B})


def test_a_new_child_goes_to_a_device_that_opens_its_access(monkeypatch: pytest.MonkeyPatch) -> None:
    """`serving`: by the owner's key, the feature and, for the operator's pool, a platform device; while no device holds
    the key yet the runners alone decide, and with none of those either no device serves - never every one."""
    member = str(MEMBER)
    _scene(monkeypatch, {A: {member}, B: set(), PLATFORM: {member}}, announced={B: EVERY, PLATFORM: EVERY, A: EVERY})
    machines = opening.of_org(NONE, ORG, None)
    pooled = Opening(member, PROGRAM_PERSONAL, pooled=True)
    assert opening.serving(NONE, machines, {pooled}) == frozenset({PLATFORM})
    assert opening.serving(NONE, machines, {Opening(member)}) == frozenset({A, PLATFORM})
    assert opening.serving(NONE, machines, {pooled, Opening(member)}) == frozenset({A, PLATFORM})
    stranger = str(UUID(int=9))
    assert opening.serving(NONE, machines, {Opening(stranger, pooled=True)}) == frozenset({PLATFORM})
    assert opening.serving(NONE, machines[:2], {pooled}) == frozenset()
    assert opening.serving(NONE, [], {Opening(member)}) == frozenset()
    # a record judged per kind of device serves only where it verifies
    own, central = verdict.Where(there=False), verdict.Where(elsewhere=False)
    assert opening.serving(NONE, machines, {Opening(member, where=own)}) == frozenset({A})
    assert opening.serving(NONE, machines, {Opening(member, where=central)}) == frozenset({PLATFORM})
    assert opening.serving(NONE, machines, {Opening(member, where=own), pooled}) == frozenset({A, PLATFORM})


def _reviewer(
    monkeypatch: pytest.MonkeyPatch,
    keys: dict[str, set[str]],
    holders: list[Any],
    *,
    own: bool = False,
    admin: dict[str, tuple[str, ...]] | None = None,
) -> Any:
    """`review_child._access` of the second program, the only one with a reviewer of its own, where every record is
    free: `keys` and `admin` as in `_scene`, `holders` what `_holders` reads, `own`: the task's owner holds a login."""
    from agent_hub.agents import review_child  # noqa: PLC0415
    from agent_hub.models import access  # noqa: PLC0415

    _scene(monkeypatch, keys, held=None, admin=admin)
    asked: list[UUID] = []

    def read(*_args: Any, **_named: Any) -> Any:
        for item in holders:
            asked.append(item[0])
            yield item

    monkeypatch.setattr(review_child, "_holders", read)
    monkeypatch.setattr(access, "has_record", lambda _connection, _owner, kind: own and kind == "openai_subscription")
    monkeypatch.setattr(access, "crosses", lambda *_: False)
    found, reason = review_child._access(
        NONE,
        combinations.CODEX,
        task=UUID(int=9),
        owner=OWNER,
        org=ORG,
        model=None,
        now=None,
        admin_on=admin is not None,
    )
    return (None if found is None else (found.devices, found.needs)), reason, asked


def test_a_reviewer_goes_to_the_devices_of_every_usable_holder(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #3711: the first holder's record opens on one device and the next one's on another. Both take the
    reviewer, since the placement leaves the parent's out; a holder is read only while a device opens nothing yet."""
    org, member = str(ORG), str(MEMBER)
    primary = (ORG, RECORD, {RECORD: {Opening(org)}}, PROGRAM_RECORDS)
    lent = (MEMBER, None, {UUID(int=6): {Opening(member, PROGRAM_PERSONAL)}}, PROGRAM_PERSONAL)
    pooled = (MEMBER, None, {UUID(int=7): {Opening(member, PROGRAM_PERSONAL, pooled=True)}}, PROGRAM_PERSONAL)
    found = _reviewer(monkeypatch, {A: {org}, B: {member}}, [primary, lent], own=False)
    assert found == ((frozenset({A, B}), None), None, [ORG, MEMBER])
    found = _reviewer(monkeypatch, {A: {org}, B: {org, member}}, [primary, lent], own=False)
    assert found == ((frozenset({A, B}), None), None, [ORG])
    # the pool alone reaches no device here, so it serves nobody and hides neither the next holder nor the fallback
    found = _reviewer(monkeypatch, {A: {member}, B: {member}}, [pooled], own=False)
    assert found == (None, "no_device", [MEMBER])
    found = _reviewer(monkeypatch, {A: {member}, B: {member}}, [pooled, lent], own=False)
    assert found == ((frozenset({A, B}), PROGRAM_PERSONAL), None, [MEMBER, MEMBER])


def test_a_reviewer_goes_only_to_a_device_that_admits_the_organization_whose_record_serves_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An admin's private organization (`ORG`) is served for `other` on the devices whose runner admits it: every device
    holds the key and runs the program, but the access decision refuses the record on the others. The same holds for a
    record a person released for `other`; what the operator's pool gives `ORG` itself serves a platform device."""
    other, member = str(UUID(int=8)), str(MEMBER)
    keys = {A: {other, member}, B: {other, member}, PLATFORM: {other, member}}
    admitted: dict[str, tuple[str, ...]] = {A: (other,)}
    held = {RECORD: {Opening(other, orgs=frozenset({other}))}}
    primary = (UUID(other), RECORD, held, PROGRAM_RECORDS)
    assert _reviewer(monkeypatch, keys, [primary], admin=admitted)[0] == (frozenset({A}), None)
    assert _reviewer(monkeypatch, keys, [primary], admin={})[:2] == (None, "no_device")
    assert _reviewer(monkeypatch, keys, [primary])[:2] == (None, "no_device")  # the switch is off
    for pooled, devices in (((), {A}), ((str(ORG),), {A, PLATFORM})):
        release = shared.Release(RECORD, MEMBER, "openai_subscription", (other,), pooled)
        lent = (ORG, None, {RECORD: Opening.of(release)}, PROGRAM_PERSONAL)
        assert _reviewer(monkeypatch, keys, [lent], admin=admitted)[0] == (frozenset(devices), PROGRAM_PERSONAL)


def test_a_reviewer_on_an_own_login_goes_to_the_devices_that_open_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """The own login is free and bars the others, so a device without its owner's key gets no reviewer."""
    lent = (MEMBER, None, {UUID(int=6): {Opening(str(MEMBER), PROGRAM_PERSONAL)}}, PROGRAM_PERSONAL)
    found = _reviewer(monkeypatch, {A: {str(OWNER)}, B: {str(MEMBER)}}, [lent], own=True)
    assert found == ((frozenset({A}), None), None, [])


def test_the_opening_of_a_release_is_the_one_of_its_rule() -> None:
    kind, orgs, other = "openai_subscription", frozenset({str(ORG)}), str(UUID(int=8))
    through_the_pool = Opening(str(MEMBER), PROGRAM_PERSONAL, pooled=True, orgs=orgs)
    pooled = shared.Release(RECORD, MEMBER, kind, (), (str(ORG),))
    assert Opening.of(pooled) == {through_the_pool}
    named = shared.Release(RECORD, MEMBER, kind, (str(ORG),), ())
    assert Opening.of(named) == {Opening(str(MEMBER), PROGRAM_PERSONAL, orgs=orgs)}
    both = shared.Release(RECORD, MEMBER, kind, (other,), (str(ORG),))
    assert Opening.of(both) == {Opening(str(MEMBER), PROGRAM_PERSONAL, orgs=frozenset({other})), through_the_pool}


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
    """`reach._opened`: a record counts while one device of the session's organization meets every condition of it, the
    key of its owner included. The organization's own one that needs no feature and verifies on both kinds of devices
    needs none."""
    here, there = str(ORG), str(UUID(int=8))
    announced: dict[str, frozenset[str]] = {}  # by device of the session's organization
    admitted: dict[str, tuple[str, ...]] = {}
    platforms: set[str] = set()
    keyless: set[str] = set()

    def owners(_connection: Any, asked: Any, users: Any) -> dict[str, set[str]]:
        assert set(users) == {"m"}
        return {device: {"m"} for device in asked if device not in keyless}

    monkeypatch.setattr(eligibility, "owners_by_device", owners)

    def devices(_connection: Any, org: str) -> list[str]:
        assert org == here
        return sorted(announced)

    monkeypatch.setattr(shared, "session_devices", devices)
    monkeypatch.setattr(shared, "admin_orgs_by_device", lambda *_args, **_switch: admitted)
    monkeypatch.setattr(reach, "_taking", lambda *_: announced)
    monkeypatch.setattr(reach, "_on_platform", lambda *_: platforms)
    own = reach._Record("own", "m", frozenset({here}))
    named = reach._Record("named", "m", frozenset({here, there}), needs=PROGRAM_PERSONAL)
    pooled = reach._Record("pooled", "m", frozenset(), pooled=frozenset({here}), needs=PROGRAM_PERSONAL)
    plain = reach._Record("plain", "m", frozenset({there}))
    further = reach._Record("further", "m", frozenset({there}), needs=PROGRAM_RECORDS)
    records = [own, named, pooled, plain, further]
    ids = frozenset(record.id for record in records)
    state: Any = SimpleNamespace()
    asked = reach._Session(here, OWNER, private=True, task=None, session=None, platform=state)

    def opened(on_platform: frozenset[str] = ids) -> list[str]:
        judged = reach._Judged(records, there=on_platform, elsewhere=ids)
        return [record.id for record in reach._opened(NONE, asked, judged, [there])]

    assert opened() == ["own"]
    announced[A] = frozenset({PROGRAM_PERSONAL, PROGRAM_RECORDS})
    assert opened() == ["own", "named"]
    announced[B], admitted[B] = frozenset(), (there,)  # B serves the other organization, A announced the feature
    assert opened() == ["own", "named", "plain"]
    admitted[A] = (there,)
    assert opened() == ["own", "named", "plain", "further"]
    platforms.add(B)  # a platform device whose runner opens no such record
    assert opened() == ["own", "named", "plain", "further"]
    platforms.add(A)
    assert opened() == ["own", "named", "pooled", "plain", "further"]
    # a record that verifies on the other kind of device alone counts on none of these
    assert opened(ids - {"further"}) == ["own", "named", "pooled", "plain"]
    assert opened(ids - {"own"}) == ["named", "pooled", "plain", "further"]
    platforms.discard(B)  # one device of the other kind is enough for the organization's own one
    assert opened(ids - {"own"}) == ["own", "named", "pooled", "plain", "further"]
    keyless.add(B)  # unless it does not open the credentials of the record's owner
    assert opened(ids - {"own"}) == ["named", "pooled", "plain", "further"]
    keyless.add(A)
    assert opened() == ["own"]
