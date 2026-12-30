"""U-HUB-scheduler (reach): the subscriptions the operator's pool releases (ADR-788, ADR-079) in the placement. They are
an access of either agent program on a platform device alone, as the access decision reads them
(`agent_hub.models.access.Facts.platform`), and only while the verified platform log grants the organization the pool
and their owner holds the platform role `operator`. One of the second program needs besides a runner that opens a
person's record of it (`model.program_personal`, ADR-1882).

Red before the follow-up of #3401: the placement read the one rule without the platform state, so a platform device
whose only access was the pool counted as one that opens no subscription. Red before the follow-up of #3378 for the
second program, whose pooled records neither the placement nor the decision read."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_hub.device.features import OWN_RECORDS, PROGRAM_PERSONAL, PROGRAM_RECORDS
from agent_hub.scheduler import load, reach, settings
from agent_hub.scheduler.core import Placement
from agent_hub.subscriptions import verdict
from tests.platform.hub.device.support import org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.scheduler.test_core import NOW
from tests.platform.hub.scheduler.test_reach import (
    FIRST,
    SECOND,
    WALKS,
    both_devices,
    crossing,
    features,
    holds_key,
    lacking,
    own_key,
    own_record,
    program_record,
    refuse,
    released,
    stored,
)
from tests.platform.hub.tasks.support import Desk

pytestmark = pytest.mark.usefixtures("unsigned_records")
"""The records of these tests are inserted by SQL, without a signature."""


@pytest.fixture
def desk(world: World) -> Iterator[Desk]:
    """Two online devices, the first one a platform device, with the hub's configuration bound; both open a person's
    record of the second program."""
    found = Desk(org_device_scene(world))
    found.online(found.scene.device)
    found.online(found.scene.other_device)
    found.execute("UPDATE hub.device SET kind = 'platform', owner_org = NULL WHERE id = %s", found.scene.device.id)
    features(found, PROGRAM_PERSONAL, found.scene.device.id, found.scene.other_device.id)
    settings.bind(found.hub.config)
    yield found
    settings.unbind()


def pooled(desk: Desk, owner: str, walk: reach.Walk) -> str:
    """A further subscription of the walk's program that `owner` puts into the operator's pool, released for no
    organization by name; its record ID."""
    record = stored(desk, owner, walk.own_kind)
    desk.execute(
        "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)"
        " VALUES (%s, %s, true, '[]'::jsonb, %s)",
        record,
        owner,
        desk.hub.clock(),
    )
    return record


def granting(org: str, *operators: str) -> Any:
    """The verified platform state that grants `org` the pool of the owners `operators`."""
    return SimpleNamespace(
        operator_subscribed=lambda asked: str(asked) == str(org),
        has_role=lambda user, role: role == "operator" and user in operators,
        excluded=lambda _state: frozenset(),
    )


def _found(desk: Desk, walk: reach.Walk, platform: Any) -> reach.Subscriptions:
    devices, now = [desk.scene.device.id, desk.scene.other_device.id], desk.hub.clock()
    with desk.hub.pool.connection() as connection:
        return reach.subscriptions(
            connection, desk.org, desk.scene.writer.id, walk, devices, now=now, platform=platform
        )


@WALKS
def test_the_pool_counts_on_a_platform_device_alone(desk: Desk, walk: reach.Walk) -> None:
    writer, platform, other = desk.scene.writer.id, desk.scene.device.id, desk.scene.other_device.id
    record = pooled(desk, writer, walk)
    found = _found(desk, walk, granting(desk.org, writer))
    assert found.released == ((record, writer),)
    assert found.served == {platform: frozenset({record}), other: frozenset()}
    assert lacking(desk, found) == {other}


@WALKS
@pytest.mark.parametrize("there", [True, False], ids=["with-the-platform-state", "without-it"])
def test_a_record_counts_on_the_devices_whose_verdict_verifies_it(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, walk: reach.Walk, there: bool
) -> None:
    """The decision judges a record with the verified platform state on a platform device and without it on every other
    one (`agent_hub.models.access.Facts.platform`), so the two may differ: the record counts only where it verifies."""
    platform, other = desk.scene.device.id, desk.scene.other_device.id
    if walk.program is None:
        record = released(desk, desk.org)
    else:
        holds_key(desk, desk.org, platform, other)
        features(desk, PROGRAM_RECORDS, platform, other)
        record = program_record(desk, desk.org, "org", primary=False)

    def verified(_connection: Any, records: Any, _walk: Any, state: Any) -> list[Any]:
        return list(records) if (state is not None) is there else []

    monkeypatch.setattr(reach, "_verified", verified)
    found = _found(desk, walk, granting(desk.org))
    assert [item for item, _owner in found.released] == [record]
    assert found.served == {
        platform: frozenset({record} if there else ()),
        other: frozenset(() if there else {record}),
    }
    assert lacking(desk, found) == {other if there else platform}
    # without the platform state every device is judged without it
    assert [item for item, _owner in _found(desk, walk, None).released] == ([] if there else [record])


@WALKS
@pytest.mark.parametrize("there", [True, False], ids=["with-the-platform-state", "without-it"])
def test_a_further_own_record_counts_on_the_devices_whose_verdict_verifies_it(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, walk: reach.Walk, there: bool
) -> None:
    """Review 1 of #4450: both devices take the records of the own sessions, and the record verifies on one kind of
    device. Red before: the platform state alone judged it for both, so the session could go to the device where it
    gets no access, or the record counted nowhere."""
    writer, platform, other = desk.scene.writer.id, desk.scene.device.id, desk.scene.other_device.id
    own = released(desk, writer, walk.own_kind)
    features(desk, OWN_RECORDS, platform, other)

    def judged(_connection: Any, records: Any, state: Any, **_kinds: Any) -> dict[Any, str]:
        found = verdict.VERIFIED if (state is not None) is there else verdict.UNVERIFIABLE
        return {record: found for record, _owner in records}

    monkeypatch.setattr(verdict, "of_records", judged)
    state = granting(desk.org)
    found = _found(desk, walk, state)
    assert found.released == ((own, writer),)
    assert found.served == {
        platform: frozenset({own} if there else ()),
        other: frozenset(() if there else {own}),
    }
    assert lacking(desk, found) == {other if there else platform}
    # without the platform state every device is judged without it
    assert [item for item, _owner in _found(desk, walk, None).released] == ([] if there else [own])

    def seen() -> list[str]:
        with desk.hub.pool.connection() as connection:
            view = reach.subscriptions(connection, desk.org, writer, walk, now=desk.hub.clock(), platform=state)
        return [item for item, _owner in view.released]

    assert seen() == [own]  # one device of each kind
    desk.execute(
        "UPDATE hub.device SET features = array_remove(features, %s) WHERE id = %s",
        OWN_RECORDS,
        platform if there else other,
    )
    assert seen() == []


@WALKS
@pytest.mark.parametrize("there", [True, False], ids=["with-the-platform-state", "without-it"])
def test_a_view_counts_a_record_only_where_a_device_of_its_kind_opens_it(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, walk: reach.Walk, there: bool
) -> None:
    """Without a device (`reach.subscriptions`, the check before a canary) a record the organization offers and that
    needs no feature counts as well only where a session could run on it: on a device of the kind it verifies for that
    opens the credentials of its owner. Red before: it counted for an organization whose devices are all of the other
    kind, for example one a platform device wrote that the platform log excludes since, with platform devices alone."""
    writer, devices = desk.scene.writer.id, [desk.scene.device.id, desk.scene.other_device.id]
    if walk.program is None:
        record = released(desk, desk.org)
    else:
        holds_key(desk, desk.org, *devices)
        record = program_record(desk, desk.org, "org")
    both = [False]

    def verified(_connection: Any, records: Any, _walk: Any, state: Any) -> list[Any]:
        return list(records) if both[0] or (state is not None) is there else []

    monkeypatch.setattr(reach, "_verified", verified)

    def seen(platform: Any) -> list[str]:
        with desk.hub.pool.connection() as connection:
            found = reach.subscriptions(connection, desk.org, writer, walk, now=desk.hub.clock(), platform=platform)
        return [item for item, _owner in found.released]

    def of_kind(platform: bool) -> None:
        desk.execute(
            "UPDATE hub.device SET kind = %s, owner_org = %s WHERE id = ANY(%s::uuid[])",
            "platform" if platform else "org",
            None if platform else desk.org,
            devices,
        )

    state = granting(desk.org)
    assert seen(state) == [record]  # one device of each kind
    of_kind(not there)
    assert seen(state) == []
    both[0] = True
    assert seen(state) == [record]
    both[0] = False
    of_kind(there)
    assert seen(state) == [record]
    assert seen(None) == ([] if there else [record])  # without the platform state every device is judged without it
    if walk.program is None:
        # an inherited access is one to read (`wg_access_inherited_read`)
        desk.execute("UPDATE hub.wg_access SET inherited = true, access = 'read' WHERE user_id = %s", writer)
    else:
        desk.execute("DELETE FROM hub.key_wrap WHERE scope = 'cred' AND scope_id = %s", desk.org)
    assert seen(state) == []  # no device opens the owner's credentials


@WALKS
def test_the_pool_counts_only_on_a_device_whose_runner_opens_its_records(desk: Desk, walk: reach.Walk) -> None:
    """Every runner opens the first program's; one of the second program is an order an older runner would refuse."""
    writer, platform = desk.scene.writer.id, desk.scene.device.id
    record = pooled(desk, writer, walk)
    desk.execute("UPDATE hub.device SET features = array_remove(features, %s)", PROGRAM_PERSONAL)
    found = _found(desk, walk, granting(desk.org, writer))
    assert found.served is not None
    assert found.served[platform] == (frozenset({record}) if walk is FIRST else frozenset())


@WALKS
@pytest.mark.parametrize("missing", ["platform-log", "grant", "role", "program"])
def test_the_pool_releases_nothing_without_its_grant_and_its_operator(
    desk: Desk, missing: str, walk: reach.Walk
) -> None:
    writer = desk.scene.writer.id
    other = SECOND if walk is FIRST else FIRST
    pooled(desk, writer, other if missing == "program" else walk)
    state = {
        "platform-log": None,
        "grant": granting("another", writer),
        "role": granting(desk.org),
        "program": granting(desk.org, writer),
    }[missing]
    found = _found(desk, walk, state)
    assert found.released == ()
    assert lacking(desk, found) == set()  # there is nothing to open


@WALKS
def test_a_platform_device_that_opens_only_the_pool_is_a_candidate(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, walk: reach.Walk
) -> None:
    """The owner's own subscription is refused on the platform device, which opens the pool's; the other device opens
    the own one: both reach a subscription, so the lower score decides, while the owner's setting lets a session cross.
    Before that setting, and without the grant, the platform device is left out. Red before: it was left out with the
    setting and the grant as well."""
    writer, platform, other = desk.scene.writer.id, desk.scene.device.id, desk.scene.other_device.id
    pooled(desk, writer, walk)
    own_record(desk, writer, walk.own_kind)
    refuse(desk, own_key(walk, writer), platform)
    state: list[Any] = [granting(desk.org, writer)]
    monkeypatch.setattr(load, "platform_state", lambda *_arguments: state[0])
    monkeypatch.setattr(reach, "walked", lambda *_arguments, **_options: walk)

    def judged() -> tuple[list[bool], str]:
        now = desk.hub.clock()
        with desk.hub.pool.connection() as connection:
            found = load.with_reach(connection, both_devices(desk), desk.wg, writer, task=None, now=now)
            decision = load.choose_reaching(connection, both_devices(desk), desk.wg, writer, task=None, now=NOW)
        return [item.reaches for item in found], cast(Placement, decision).device_id

    assert judged() == ([False, True], other)  # the own subscription bars the pool's without the owner's setting
    crossing(desk)
    assert judged() == ([True, True], platform)
    state[0] = None
    assert judged() == ([False, True], other)
