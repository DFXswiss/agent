"""U-HUB-scheduler (reach): the subscriptions the operator's pool releases (ADR-788, ADR-079) in the placement. They are
an access of the first agent program on a platform device alone, as the access decision reads them
(`agent_hub.models.access.Facts.platform`), and only while the verified platform log grants the organization the pool
and their owner holds the platform role `operator`.

Red before the follow-up of #3401: the placement read the one rule without the platform state, so a platform device
whose only access was the pool counted as one that opens no subscription."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_hub.device.features import PROGRAM_PERSONAL, PROGRAM_RECORDS
from agent_hub.scheduler import load, reach, settings
from agent_hub.scheduler.core import Placement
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
    """Two online devices, the first one a platform device, with the hub's configuration bound."""
    found = Desk(org_device_scene(world))
    found.online(found.scene.device)
    found.online(found.scene.other_device)
    found.execute("UPDATE hub.device SET kind = 'platform', owner_org = NULL WHERE id = %s", found.scene.device.id)
    settings.bind(found.hub.config)
    yield found
    settings.unbind()


def pooled(desk: Desk, owner: str, walk: reach.Walk = FIRST) -> str:
    """A further subscription of the program of `walk` that `owner` puts into the operator's pool, released for no
    organization by name; its record ID."""
    record = stored(desk, owner)
    desk.execute("UPDATE hub.credential SET kind = %s WHERE id = %s", walk.own_kind, record)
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
    features(desk, PROGRAM_PERSONAL, platform, other)  # what a person's of the second program needs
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


@pytest.mark.parametrize("missing", ["platform-log", "grant", "role", "program"])
def test_the_pool_releases_nothing_without_its_grant_and_its_operator(desk: Desk, missing: str) -> None:
    writer = desk.scene.writer.id
    pooled(desk, writer)
    state = {
        "platform-log": None,
        "grant": granting("another", writer),
        "role": granting(desk.org),
        "program": granting(desk.org, writer),
    }[missing]
    found = _found(desk, SECOND if missing == "program" else FIRST, state)
    assert found.released == ()
    assert lacking(desk, found) == set()  # there is nothing to open


def test_a_platform_device_that_opens_only_the_pool_is_a_candidate(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The owner's own subscription is refused on the platform device, which opens the pool's; the other device opens
    the own one: both reach a subscription, so the lower score decides, while the owner's setting lets a session cross.
    Before that setting, and without the grant, the platform device is left out. Red before: it was left out with the
    setting and the grant as well."""
    writer, platform, other = desk.scene.writer.id, desk.scene.device.id, desk.scene.other_device.id
    pooled(desk, writer)
    own_record(desk, writer, reach.OWN_SUBSCRIPTION)
    refuse(desk, own_key(FIRST, writer), platform)
    state: list[Any] = [granting(desk.org, writer)]
    monkeypatch.setattr(load, "platform_state", lambda *_arguments: state[0])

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
