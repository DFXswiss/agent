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
from agent_hub.agents.combinations import Combination
from agent_hub.crypto.ids import uuid7
from agent_hub.model_credentials.store import KINDS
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
    found = [relay.credential_kind(item) for item in (OPENAI_KEY, OPENAI_LOGIN, GOOGLE_KEY, GOOGLE_LOGIN)]
    assert found == ["openai_api_key", "openai_subscription", "google_api_key", "google_subscription"]
    assert set(found) == set(KINDS)  # exactly the kinds of the central executor's records
    with pytest.raises(AssertionError):
        relay.credential_kind(combinations.ALLOWED[0])  # the first program's families have no relayed record


def test_no_relay_serves_a_session_yet_and_never_a_subscription_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    """Until #1030 is in the base branch no combination is served; a subscription kind is not served even then (the
    credential store's `relay_serves`, ADR-1027 section 12 points b and c)."""
    rows = (OPENAI_KEY, OPENAI_LOGIN, GOOGLE_KEY, GOOGLE_LOGIN)
    assert [relay.deployed(item) for item in rows] == [False] * 4
    monkeypatch.setattr(relay, "RELAY_IN_BASE", True)
    assert [relay.deployed(item) for item in rows] == [True, False, True, False]
    assert (relay.CENTRAL_FEATURE, relay.RUNNER_FEATURE) == ("central.relay", "model.relay")  # the names of #1030


def test_only_a_usable_record_of_exactly_the_pinned_kind_counts(desk: Desk) -> None:
    owner, other = desk.scene.writer, desk.scene.reader
    assert not _has(desk, owner.id, OPENAI_KEY)
    central = executor(desk)
    assert put(owner, record(desk, owner, [central], kind="openai_api_key"), 0).json() == {"version": 1}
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
