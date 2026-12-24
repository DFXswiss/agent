"""U-HUB-gate (rule E-66, migration 20261210092541_removed_archives): every request nonce stores the owner of its key,
so the export carries a nonce only to the org of its device or of its user (`agent_hub.backup.tables.NONCE_ROWS`)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest

from agent_hub.auth.keys import DEVICE_PREFIX
from agent_hub.http.nonces import insert_nonce, purge_nonces
from tests.platform.hub import statement_budget
from tests.platform.hub.agents import support as agents
from tests.platform.hub.agents.support import stored_agent
from tests.platform.hub.budget_classes import Seen, check, classify
from tests.platform.hub.conftest import HubHarness, uuid7
from tests.platform.hub.kept import archived


def owners(hub: HubHarness) -> dict[str, tuple[Any, Any]]:
    with hub.pool.connection() as connection:
        rows = connection.execute("SELECT key_id, owner_kind, owner_id::text FROM hub.request_nonce").fetchall()
    return {str(key): (kind, owner) for key, kind, owner in rows}


@dataclass(frozen=True)
class Keys:
    """The owners of the test's keys (`keys`): a user with a session key and an agent, a device, an orchestrator
    pairing on a session, an anonymous pairing, and an agent and a session key of the user that are gone."""

    user: uuid.UUID
    session: str
    device: uuid.UUID | None
    agent: agents.TestAgent
    session_id: uuid.UUID
    orchestrator: agents.TestAgent
    anonymous: agents.TestAgent
    gone_agent: agents.TestAgent
    gone_session: str


@pytest.fixture
def owners_of_keys(hub: HubHarness) -> Keys:
    """The rows of the keys' owners, written as the fixture's setup (`statement_budget.fixture_setup`): they are the
    test's own SQL, reported with the test; every nonce the hub stores for them stays counted."""
    with statement_budget.fixture_setup("owners_of_keys"):
        user = uuid7()
        session = hub.keys.session(user).key_id
        device = hub.keys.device().principal.principal_id
        agent = stored_agent(hub, user)
        session_id = uuid7()
        orchestrator, anonymous = stored_agent(hub, state="open"), stored_agent(hub, state="open")
        with hub.pool.connection() as connection:
            connection.execute(
                "UPDATE hub.agent SET session_id = %s, device_id = %s, device_sig = %s WHERE id = %s",
                (session_id, uuid7(), bytes(64), orchestrator.agent_id),
            )
        gone_agent, gone_session = stored_agent(hub, user), hub.keys.session(user).key_id
        with hub.pool.connection() as connection:
            connection.execute("DELETE FROM hub.agent WHERE id = %s", (gone_agent.agent_id,))
            connection.execute("DELETE FROM hub.browser_session WHERE key_id = %s", (gone_session,))
    return Keys(user, session, device, agent, session_id, orchestrator, anonymous, gone_agent, gone_session)


@pytest.fixture
def classified() -> Iterator[list[Seen]]:
    with classify() as seen:
        yield seen


def test_the_owners_are_fixture_setup_and_the_hub_stays_counted(
    classified: list[Seen], owners_of_keys: Keys, hub: HubHarness
) -> None:
    """The statement budget reports the rows of `owners_of_keys` as the fixture's setup, and counts the hub's store of a
    nonce in the call (`budget_classes`)."""
    assert insert_nonce(hub.pool, owners_of_keys.agent.key_id, "n1", hub.clock())
    seeds = ("INSERT INTO hub.agent", "INSERT INTO hub.browser_session", "UPDATE hub.agent", "DELETE FROM hub.agent")
    check(classified, "owners_of_keys", (*seeds, "DELETE FROM hub.browser_session"))


def test_every_nonce_names_the_owner_of_its_key(hub: HubHarness, owners_of_keys: Keys) -> None:
    now = hub.clock()
    user, session, device, agent = (
        owners_of_keys.user,
        owners_of_keys.session,
        owners_of_keys.device,
        owners_of_keys.agent,
    )
    keys = {
        "session": session,
        "device": DEVICE_PREFIX + device.hex if device else "",
        "agent": agent.key_id,
        "root": "platform-root",
        "unknown_agent": "agent." + uuid7().hex,
        "unknown_session": "session.unknown",
        # keys of no known form: only the platform root is the hub's
        "short_device": "device.abc",
        "other": "other-key",
    }
    for key in keys.values():
        assert insert_nonce(hub.pool, key, "n1", now)
    found = owners(hub)
    assert found[keys["session"]] == ("user", str(user))
    assert found[keys["agent"]] == ("user", str(user))
    assert found[keys["device"]] == ("device", str(device))
    assert found[keys["root"]] == ("hub", None)
    # M2: a key whose owner is unknown goes into no export
    for unknown in ("unknown_agent", "unknown_session", "short_device", "other"):
        assert found[keys[unknown]] == ("none", None), unknown
    # an orchestrator pairing (no user) belongs to its session; an anonymous pairing to no export
    session_id, orchestrator, anonymous = (
        owners_of_keys.session_id,
        owners_of_keys.orchestrator,
        owners_of_keys.anonymous,
    )
    for pairing in (orchestrator, anonymous):
        assert insert_nonce(hub.pool, pairing.key_id, "n1", now)
    found = owners(hub)
    assert found[orchestrator.key_id] == ("session", str(session_id))
    assert found[anonymous.key_id] == ("none", None)
    # key IDs are compared in lower case (the gate refuses any other anyway)
    with hub.pool.connection() as connection:
        upper = connection.execute("SELECT kind, owner::text FROM hub.nonce_owner(%s)", (agent.key_id.upper(),))
        assert upper.fetchone() == ("user", str(user))
    # a key whose agent or session is gone is still its user's: the kept delete row of row_history names the user
    for key in (owners_of_keys.gone_agent.key_id, owners_of_keys.gone_session):
        assert insert_nonce(hub.pool, key, "n2", now)
    with hub.pool.connection() as connection:
        later = connection.execute(
            "SELECT DISTINCT owner_kind, owner_id::text FROM hub.request_nonce WHERE nonce = 'n2'"
        ).fetchall()
    assert later == [("user", str(user))]
    # a purged nonce leaves no copy since decision B (migration 20261214164822_narrow_archives); the export of the live
    # nonces selects by the owner columns above
    hub.clock.advance(601)
    assert purge_nonces(hub.pool, hub.clock()) == 12
    assert archived(hub.pool, "request_nonce") == []


def test_a_stored_owner_is_kept(hub: HubHarness) -> None:
    """A restore inserts the exported owner; the trigger leaves it as it is."""
    with hub.pool.connection() as connection:
        connection.execute(
            "INSERT INTO hub.request_nonce (key_id, nonce, seen_at, owner_kind, owner_id) VALUES"
            " ('platform-root', 'n', %s, 'device', %s)",
            (hub.clock(), uuid7()),
        )
    assert owners(hub)["platform-root"][0] == "device"
