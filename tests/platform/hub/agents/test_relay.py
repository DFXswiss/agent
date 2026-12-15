"""U-HUB-agents (ADR-1027 section 7): the owner's record the access order of the relayed family asks for.

The hub names the relay for a session of the family `google` only when the owner holds a usable record of exactly the
pinned kind (`agent_hub.agents.relay.has_record`, through the credential store's `has_usable`): live and sealed to a
valid central executor. A record of the family's other kind, a record of the second program's family or a Claude record
never counts. The family `openai` is no relayed family since the owner decision of 2026-12-14: nothing here decides its
access (`tests/platform/hub/models/test_pinned.py` walks its own record under `CK`).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest

from agent_hub.agents import combinations, relay
from agent_hub.agents.combinations import Combination
from agent_hub.central import relay as central_relay
from agent_hub.central import store as central_store
from agent_hub.crypto.ids import uuid7
from agent_hub.model_credentials.store import WRITE_KINDS
from tests.platform.hub.central.test_central import root_public
from tests.platform.hub.credentials.conftest import desk
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.model_credentials.test_store import executor, put, record

__all__ = ["desk"]


def _row(program: str, family: str, kind: str) -> Combination:
    found = combinations.find(program, family, kind)
    assert found is not None
    return found


OPENAI_KEY = _row("codex-app-server", "openai", "api_key")
OPENAI_LOGIN = _row("codex-app-server", "openai", "subscription")
GOOGLE_KEY = _row("antigravity-cli", "google", "api_key")
GOOGLE_LOGIN = _row("antigravity-cli", "google", "subscription")


def _has(desk: Desk, owner: str, combination: Any) -> bool:
    with desk.hub.pool.connection() as connection:
        return relay.has_record(connection, UUID(owner), combination, root_public())


def test_the_credential_kind_of_each_relayed_combination() -> None:
    found = [relay.credential_kind(item) for item in (GOOGLE_KEY, GOOGLE_LOGIN)]
    assert found == ["google_api_key", "google_subscription"]
    assert set(found) == set(WRITE_KINDS)  # exactly the kinds the central executor's store still takes
    for item in (combinations.ALLOWED[0], OPENAI_KEY, OPENAI_LOGIN):
        # the first program's families and the second program's family have no relayed record
        with pytest.raises(AssertionError):
            relay.credential_kind(item)


ONLINE = central_relay.Online(datetime(2026, 12, 12, 12, 0, tzinfo=UTC), 60)
DEVICE = UUID(int=7)


@pytest.mark.parametrize(("serving", "runs"), [(True, True), (False, True), (True, False), (False, False)])
def test_the_relay_serves_an_api_key_only_with_a_serving_executor_and_a_device_that_reaches_it(
    monkeypatch: pytest.MonkeyPatch, serving: bool, runs: bool
) -> None:
    """`deployed`: a valid central executor serves the relay (#1030's `serves`) and the session's device announced
    `model.relay`; a subscription kind is never served (the credential store's `relay_serves`, ADR-1027 section 12
    points b and c). The second program's family is never "deployed" here: its access is its own record."""
    monkeypatch.setattr(relay, "serving", lambda _connection, _root, _online: serving)
    monkeypatch.setattr(relay, "runs_relay", lambda _connection, _device: runs)
    rows = (OPENAI_KEY, OPENAI_LOGIN, GOOGLE_KEY, GOOGLE_LOGIN)
    found = [relay.deployed(None, item, DEVICE, b"root", ONLINE) for item in rows]  # type: ignore[arg-type]
    both = serving and runs
    assert found == [False, False, both, False]
    assert (relay.CENTRAL_FEATURE, relay.RUNNER_FEATURE) == (central_relay.FEATURE, central_relay.RUNNER_FEATURE)
    names = (relay.CENTRAL_FEATURE, relay.RUNNER_FEATURE, relay.RELAY_FUNCTION)
    assert names == ("central.relay", "model.relay", "relay")


def test_any_serving_executor_serves(monkeypatch: pytest.MonkeyPatch) -> None:
    """`serving` asks #1030's `serves` for each valid central executor: one that serves is enough (ADR-538
    section 1)."""
    first, second = UUID(int=1), UUID(int=2)
    asked: list[UUID] = []
    monkeypatch.setattr(central_store, "executors", lambda _connection, _root: [first, second])

    def serves(_connection: Any, executor: UUID, _root: bytes, online: central_relay.Online) -> bool:
        assert online is ONLINE
        asked.append(executor)
        return executor == second

    monkeypatch.setattr(central_relay, "serves", serves)
    assert relay.serving(None, b"root", ONLINE)  # type: ignore[arg-type]
    assert asked == [first, second]
    monkeypatch.setattr(central_store, "executors", lambda _connection, _root: [first])
    assert not relay.serving(None, b"root", ONLINE)  # type: ignore[arg-type]
    monkeypatch.setattr(central_store, "executors", lambda _connection, _root: [])
    assert not relay.serving(None, b"root", ONLINE)  # type: ignore[arg-type]


def test_only_a_platform_device_that_announced_model_relay_reaches_the_relay(desk: Desk) -> None:
    """A platform device reaches the relay once its runner announced `model.relay`; a device of an organization never
    does (D-538-1: its sessions are never listed): tests/platform/hub/models/test_pinned.py."""
    device = UUID(executor(desk).id)  # a platform device
    with desk.hub.pool.connection() as connection:
        connection.execute("UPDATE hub.device SET features = '{}' WHERE id = %s", (device,))
        assert not relay.runs_relay(connection, device)
        connection.execute("UPDATE hub.device SET features = ARRAY['model.relay'] WHERE id = %s", (device,))
        assert relay.runs_relay(connection, device)
        assert not relay.runs_relay(connection, UUID(int=9))


def test_only_a_usable_record_of_exactly_the_pinned_kind_counts(desk: Desk) -> None:
    owner, other = desk.scene.writer, desk.scene.reader
    assert not _has(desk, owner.id, GOOGLE_KEY)
    central = executor(desk)
    assert put(owner, record(desk, owner, [central], kind="google_api_key"), 0, "google_api_key").json() == {
        "version": 1
    }
    assert _has(desk, owner.id, GOOGLE_KEY)
    # the family's other kind and another owner: no record
    assert not _has(desk, owner.id, GOOGLE_LOGIN)
    assert not _has(desk, other.id, GOOGLE_KEY)
    # a Claude record or a second-program record of the owner under `CK` never stands in for a relayed kind
    with desk.hub.pool.connection() as connection:
        for kind in ("anthropic_api_key", "openai_api_key"):
            connection.execute(
                "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
                " created_at, is_primary) VALUES (%s, %s, %s, 1, 1, 'h', %s, %s, now(), now(), true)",
                (uuid7(), owner.id, kind, b"ct", bytes(64)),
            )
    assert not _has(desk, owner.id, GOOGLE_LOGIN)
    assert _has(desk, owner.id, GOOGLE_KEY)
