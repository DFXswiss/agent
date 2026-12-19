"""The volume seed stores its events against the log it knows (`scripts/hub_test_volume.py`, `Seeder.known_log`;
KOR-35): while it seeds, `Seeder.store` gives `append_events` the verified log of the seed's own last batch as
`logs`, the way the orgs area gives the log after its batch. That skips loading the org row and its log in each
transaction and nothing else: every call with `logs` is run first without them in a savepoint, and both runs leave
every table of the hub schema the same and return the same events (or the same refusal). After the seed no store
gets `logs`, and live load never does."""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from datetime import UTC, datetime
from types import ModuleType
from typing import Any

import psycopg
import pytest
from psycopg import sql

from agent_core.signing import b64url_encode
from agent_hub.config import HubConfig, load_config
from agent_hub.errors import HubError
from agent_hub.features import Switches
from agent_hub.orgs import logs
from agent_hub.stream.publish import MemoryPublisher, set_publisher
from tests.platform.hub.conftest import TEST_PUBLIC_URL, FixedClock, HubDatabase, HubHarness, hub_environ
from tests.platform.hub.test_volume_cache import script

SMALL = {
    "chat_per_kind": 3,
    "small_per_kind": 2,
    "tasks": 112,
    "notifications": 3,
    "members": 4,
    "org_devices": 3,
    "org_invites": 3,
    "platform_invites": 2,
    "whiteboard_entries": 3,
    "whiteboard_versions": 2,
    "subagent_depth": 2,
    "subagent_siblings": 2,
    "live_sessions": 2,
    "community_messages": 2,
    "pr_links": 3,
    "task_links": 3,
    "log_queries": 2,
    "shared_subscriptions": 3,
    "subscriptions": 2,
    "subscription_sessions": 2,
    "subscription_people": 2,
    "founder_subscriptions": 2,
    "subscription_limits": 2,
    "monitors": 2,
    "value_tasks": 3,
    "value_hours": 1,
    "value_people": 2,
    "value_subscriptions": 2,
    "value_served": 1,
    "value_usage_days": 1,
    "value_usage_sessions": 1,
    "value_usage_foreign": 1,
    "core_pulls": 2,
    "pull_overview": 2,
    "children": 3,
}
"""A shrunk data set that still runs every step of the seed (`tasks` covers the children taken from position 100)."""


@pytest.fixture(scope="module")
def director_module() -> ModuleType:
    return script("hub_test_director")


@pytest.fixture(scope="module")
def volume() -> ModuleType:
    return script("hub_test_volume")


@pytest.fixture
def clock() -> FixedClock:
    """The hub's clock at the real time: the double signs its requests with it (`agent-time`, 120 s window)."""
    return FixedClock(datetime.now(UTC))


@pytest.fixture
def hub_config(migrated_db: HubDatabase, switches: Switches | None, director_module: ModuleType) -> HubConfig:
    """The test hub with the double's platform root key (`ROOT_SEED`), as in `test_director_runner.py`."""
    root = director_module.ed25519_private(director_module.ROOT_SEED).public_key().public_bytes_raw()
    config = load_config(hub_environ(migrated_db, AGENT_HUB_PLATFORM_ROOT_KEY=b64url_encode(root)))
    return config if switches is None else dataclasses.replace(config, features=switches)


def digests(connection: Any) -> dict[str, tuple[int, str]]:
    """Every table of the schema `hub`: its row count and a digest of its rows (independent of their order)."""
    tables = [
        str(row[0])
        for row in connection.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'hub' ORDER BY tablename"
        ).fetchall()
    ]
    found: dict[str, tuple[int, str]] = {}
    for table in tables:
        query = sql.SQL(
            "SELECT count(*), coalesce(md5(string_agg(md5(t::text), '' ORDER BY md5(t::text))), '') FROM hub.{} t"
        ).format(sql.Identifier(table))
        row = connection.execute(query).fetchone()
        found[table] = (int(row[0]), str(row[1]))
    return found


@dataclasses.dataclass
class Shadow:
    """`append_events` of the seed module, each call with `logs` compared with the same call without them."""

    real: Any
    with_logs: int = 0
    without_logs: int = 0
    events: int = 0

    def __call__(self, connection: Any, events: Sequence[object], author: str, **options: Any) -> Any:
        if options.get("logs") is None:
            self.without_logs += 1
            return self.real(connection, events, author, **options)
        self.with_logs += 1
        self.events += len(events)
        plain = {key: value for key, value in options.items() if key != "logs"}
        expected, refused = self.run(connection, events, author, plain)
        found, found_refused = self.run(connection, events, author, options, keep=True)
        assert found_refused == refused
        if refused is not None:
            raise HubError(refused)
        assert found == expected
        return found

    def run(
        self, connection: Any, events: Sequence[object], author: str, options: dict[str, Any], *, keep: bool = False
    ) -> tuple[Any, str | None]:
        """One call in a savepoint: the stored events and the table digests after it (or the refusal's code); rolled
        back unless `keep`."""
        result: Any = None
        try:
            with connection.transaction():
                stored = self.real(connection, events, author, **options)
                result = ([dataclasses.asdict(item) for item in stored], digests(connection))
                if not keep:
                    raise psycopg.Rollback()
        except HubError as error:
            return None, error.code
        return result, None


@pytest.fixture
def shadow(volume: ModuleType, monkeypatch: pytest.MonkeyPatch) -> Shadow:
    found = Shadow(volume.append_events)
    monkeypatch.setattr(volume, "append_events", found)
    return found


def test_the_seed_stores_with_the_known_log_exactly_what_it_stores_without(
    director_module: ModuleType, volume: ModuleType, hub: HubHarness, shadow: Shadow
) -> None:
    director = director_module.Director(TEST_PUBLIC_URL, hub.pool)
    director.http = hub.base  # the requests go to the test hub app
    seeder = volume.Seeder(director)
    seeder.root_key = director.root.public_key().public_bytes_raw()
    seeder.seed({**volume.COUNTS, **SMALL})
    # every `append_events` of the seed went with the known log, each call compared with the plain one
    assert shadow.with_logs > 0
    assert shadow.events >= SMALL["tasks"] + 2 * (SMALL["chat_per_kind"] + SMALL["small_per_kind"])
    assert shadow.without_logs == 0
    assert (seeder.seeding, seeder.known_log) == (False, None)
    # after the seed: no log is given (a joined browser user appends its own `accept`)
    assert seeder.org is not None
    task, session = seeder.live[0]
    body = {"message_id": "after", "role": "assistant", "turn": 1, "text": "After the seed"}
    seeder.store(seeder.device, [seeder.org.seal(seeder.device, "session.output", body, task=task, session=session)])
    assert shadow.without_logs == 1
    assert "code" in seeder.admin_invite()  # a batch after the seed keeps no log
    assert seeder.known_log is None


def test_the_known_log_still_refuses_an_event_the_hub_refuses_and_live_load_never_takes_it(
    director_module: ModuleType, volume: ModuleType, hub: HubHarness, shadow: Shadow
) -> None:
    director = director_module.Director(TEST_PUBLIC_URL, hub.pool)
    director.http = hub.base
    seeder = volume.Seeder(director)
    seeder.root_key = director.root.public_key().public_bytes_raw()
    seeder.seed({**volume.COUNTS, **SMALL})
    org = seeder.org
    assert org is not None
    stranger = volume.Actor(str(volume.uuid7()), "user", volume.Identity.generate())
    seeder.seeding = True  # as during the seed, with the log of the org's newest head
    with hub.pool.connection() as connection:
        row = logs.org_row(connection, volume.UUID(org.id))
        assert row is not None
        seeder.known_log = logs.verified_log(connection, row, logs.platform_state(connection, seeder.root_key))
    calls = shadow.with_logs
    task, _session = seeder.live[0]
    sealed = org.seal(stranger, "prompt", {"text": "not a member", "attachments": []}, task=task)
    with pytest.raises(HubError):  # the same refusal as without the log (`Shadow`)
        seeder.store(stranger, [sealed])
    assert shadow.with_logs == calls + 1
    # live load never takes the known log, even while it is set: stored without it and announced
    assert seeder.device is not None
    task, session = seeder.live[0]
    body = {"message_id": "live", "role": "assistant", "turn": 1, "text": "Live output"}
    frames = MemoryPublisher()
    previous = set_publisher(frames)
    try:
        stored = seeder.store(
            seeder.device, [org.seal(seeder.device, "session.output", body, task=task, session=session)], live=True
        )
    finally:
        set_publisher(previous)
    assert (shadow.with_logs, shadow.without_logs) == (calls + 1, 1)
    assert [item.replayed for item in stored] == [False]
    with hub.pool.connection() as connection:
        found = connection.execute("SELECT scope_seq FROM hub.event WHERE id = %s", (stored[0].id,)).fetchone()
    assert found == (stored[0].scope_seq,)
    announced = [item for item in frames.items() if item.audience.kind == "org"]
    assert [(item.data["scope_id"], item.data["scope_seq"]) for item in announced] == [
        (stored[0].scope_id, stored[0].scope_seq)
    ]
