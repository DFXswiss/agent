"""U-HUB-agents (ADR-1027 section 7): the owner's record the access order of a relayed family asks for.

The hub names the relay for a session of the families `openai` and `google` only when the owner holds a usable record
of exactly the pinned kind (`agent_hub.agents.relay.has_record`, through the credential store's `has_usable`): live and
sealed to a valid central executor. A record of the family's other kind, of the other relayed family or a Claude record
never counts.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.agents import combinations, relay
from agent_hub.crypto.ids import uuid7
from agent_hub.model_credentials import sealed
from tests.platform.hub.credentials.conftest import desk
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.model_credentials.test_store import executor, put, record, root_public

__all__ = ["desk"]

OPENAI_KEY = combinations.find("codex-app-server", "openai", "api_key")
OPENAI_LOGIN = combinations.find("codex-app-server", "openai", "subscription")
GOOGLE_KEY = combinations.find("antigravity-cli", "google", "api_key")
GOOGLE_LOGIN = combinations.find("antigravity-cli", "google", "subscription")


def _has(desk: Desk, owner: str, combination: Any) -> bool:
    with desk.hub.pool.connection() as connection:
        return relay.has_record(connection, UUID(owner), combination, root_public())


def test_the_credential_kind_of_each_relayed_combination() -> None:
    assert [relay.credential_kind(item) for item in (OPENAI_KEY, OPENAI_LOGIN, GOOGLE_KEY, GOOGLE_LOGIN)] == [
        sealed.OPENAI_API_KEY,
        sealed.OPENAI_SUBSCRIPTION,
        sealed.GOOGLE_API_KEY,
        sealed.GOOGLE_SUBSCRIPTION,
    ]
    with pytest.raises(AssertionError):
        relay.credential_kind(combinations.ALLOWED[0])  # the first program's families have no relayed record


def test_only_a_usable_record_of_exactly_the_pinned_kind_counts(desk: Desk) -> None:
    owner, other = desk.scene.writer, desk.scene.reader
    assert not _has(desk, owner.id, OPENAI_KEY)
    central = executor(desk)
    assert put(owner, record(desk, owner, [central], kind=sealed.OPENAI_API_KEY), 0).json() == {"version": 1}
    assert _has(desk, owner.id, OPENAI_KEY)
    # the family's other kind, the other relayed family and another owner: no record
    assert not _has(desk, owner.id, OPENAI_LOGIN)
    assert not _has(desk, owner.id, GOOGLE_KEY)
    assert not _has(desk, other.id, OPENAI_KEY)
    # a Claude record of the owner never stands in for a relayed kind
    with desk.hub.pool.connection() as connection:
        connection.execute(
            "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
            " created_at, is_primary) VALUES (%s, %s, 'anthropic_api_key', 1, 1, 'h', %s, %s, now(), now(), true)",
            (uuid7(), owner.id, b"ct", bytes(64)),
        )
    assert not _has(desk, owner.id, OPENAI_LOGIN)
    assert _has(desk, owner.id, OPENAI_KEY)
