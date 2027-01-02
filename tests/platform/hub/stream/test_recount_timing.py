"""U-HUB-stream (timing, ADR-1191 section 6): notices of one transaction to `PEOPLE` connected people reach the streams
within one second of its commit, on a real PostgreSQL. The listener counts the unread notifications of each of them anew
(`agent_hub.stream.service`), and every later message waits for it."""

from __future__ import annotations

import time
import uuid

import pytest

from agent_hub.notifications.rules import direct_message_rule, tell_rows
from agent_hub.stream.publish import Published
from tests.platform.hub.conftest import HubDatabase, HubHarness, uuid7
from tests.platform.hub.events.support import Scene
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.quiet import quiet
from tests.platform.hub.stream.support import LiveHub, wait_for

PEOPLE = 1000
UNREAD = 50
"""How many unread notifications each of them has before."""
WHOLE_SECONDS = 1.0
"""A change is shown within one second (CONTRIBUTING.md, hard rule)."""


@pytest.mark.timing
def test_every_connected_person_hears_a_notice_within_a_second(
    scene: Scene, hub: HubHarness, live: LiveHub, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    org, sender = uuid.UUID(scene.org), uuid.UUID(scene.writer.id)
    people = [uuid7(hub.clock()) for _ in range(PEOPLE)]
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.notification (id, recipient_id, kind, org_id, ref, created_at)"
            " SELECT gen_random_uuid(), p.id, 'message.direct', %s, 'seeded', %s"
            " FROM unnest(%s::uuid[]) AS p(id), generate_series(1, %s)",
            (org, hub.clock(), people, UNREAD),
        )
    quiet(migrated_db, "hub.notification")
    heard: list[Published] = []
    monkeypatch.setattr(live.service, "by_user", {person: [] for person in people})
    monkeypatch.setattr(live.service, "_deliver", heard.append)
    with hub.pool.connection() as connection:
        with connection.transaction():
            rows = [
                row
                for person in people
                for row in direct_message_rule(
                    connection, person, org, sender=sender, message_id=uuid.UUID(new_id()), at=hub.clock()
                )
            ]
            tell_rows(connection, rows)
            started = time.perf_counter()
        wait_for(lambda: len(heard) >= PEOPLE, timeout=30)
    whole = time.perf_counter() - started
    print(f"\nE-87 {PEOPLE} connected people heard their notice in {whole * 1000:.1f} ms")
    assert {(item.audience.id, item.data["unread"]) for item in heard} == {(person, UNREAD + 1) for person in people}
    assert all("counted_at" in item.data for item in heard)
    assert whole < WHOLE_SECONDS
