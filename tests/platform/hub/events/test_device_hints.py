"""ADR-1191: the receivers of the device hint `events` through the real event store and PostgreSQL.

`agent_hub.events.store.hint_devices` names the devices that read the scope, without the author, only for a kind the
device's pull returns of that scope (`agent_hub.events.device_kinds`); checked here for every kind of the kind matrix
in both scope kinds against the verified log of a real org, and end to end through `append_events` and
`agent_hub.events.notify.announce` for kinds the pull never returns and kinds it returns."""

from __future__ import annotations

import uuid
from uuid import UUID

from agent_hub.device import pull
from agent_hub.events import notify
from agent_hub.events.store import StoredEvent, hint_devices
from agent_hub.log.events import KIND_RULES
from agent_hub.log.verify import VerifiedLog
from agent_hub.orgs import logs
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.events.support import Scene


def _log(scene: Scene) -> VerifiedLog:
    hub = scene.world.hub
    with hub.pool.connection() as connection:
        row = logs.org_row(connection, UUID(scene.org))
        assert row is not None
        return logs.verified_log(connection, row, logs.platform_state(connection, hub.config.platform_root_key))


def _hinted(published: MemoryPublisher, stored: StoredEvent) -> set[uuid.UUID]:
    notify.announce([stored])
    position = (stored.scope_id, stored.scope_seq)
    return {
        item.audience.id
        for item in published.items()
        if item.frame == "events" and (item.data["scope_id"], item.data["scope_seq"]) == position
    }


def test_every_kind_of_the_matrix_is_hinted_exactly_when_the_pull_returns_it(scene: Scene) -> None:
    state = _log(scene).state
    others = frozenset({scene.other_device.id})
    for rule in KIND_RULES:
        scope_id = scene.org if rule.scope == "org" else scene.wg
        found = hint_devices(state, rule.scope, scope_id, rule.kind, author=scene.device.id, excluded=frozenset())
        expected = others if rule.kind in pull.allowed_kinds(rule.scope, None) else frozenset()
        assert found == expected, (rule.scope, rule.kind)
    # the author and an excluded device get none; a person reading the scope is no receiver
    both = hint_devices(state, "wg", scene.wg, "prompt", author=scene.writer.id, excluded=frozenset())
    assert both == frozenset({scene.device.id, scene.other_device.id})
    one = hint_devices(state, "wg", scene.wg, "prompt", author=scene.writer.id, excluded=frozenset({scene.device.id}))
    assert one == others


def test_an_event_the_pull_never_returns_reaches_no_device(scene: Scene, published: MemoryPublisher) -> None:
    devices = {uuid.UUID(scene.device.id), uuid.UUID(scene.other_device.id)}
    task = scene.new_task()
    (fields,) = scene.append(scene.writer, scene.wg_event(scene.writer, "task.fields", task=task))
    assert "task.fields" not in pull.allowed_kinds("wg", None)
    assert fields.devices == frozenset()
    assert _hinted(published, fields) == set()
    (named,) = scene.append(scene.admin, scene.org_event(scene.admin, "member.name", ref=scene.writer.id))
    assert "member.name" not in pull.allowed_kinds("org", None)
    assert _hinted(published, named) == set()
    # what the pull returns keeps its hint, in both scopes
    (settings,) = scene.append(scene.writer, scene.wg_event(scene.writer))
    assert _hinted(published, settings) == devices
    (profile,) = scene.append(scene.admin, scene.org_event(scene.admin))
    assert _hinted(published, profile) == devices
    # the browser frame and the signal of the hint-less event stay
    frames = [(item.frame, item.data["scope_seq"]) for item in published.items() if item.audience.kind == "org"]
    assert ("event", fields.scope_seq) in frames
