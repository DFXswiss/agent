"""U-HUB-gate (rule E-66, migration 20261210092541_removed_archives): every request nonce stores the owner of its key,
so the export carries a nonce only to the org of its device or of its user (`agent_hub.backup.tables.NONCE_ROWS`)."""

from __future__ import annotations

from typing import Any

from agent_hub.auth.keys import DEVICE_PREFIX
from agent_hub.http.nonces import insert_nonce, purge_nonces
from tests.platform.hub.agents.support import stored_agent
from tests.platform.hub.conftest import HubHarness, uuid7
from tests.platform.hub.kept import archived


def owners(hub: HubHarness) -> dict[str, tuple[Any, Any]]:
    with hub.pool.connection() as connection:
        rows = connection.execute("SELECT key_id, owner_kind, owner_id::text FROM hub.request_nonce").fetchall()
    return {str(key): (kind, owner) for key, kind, owner in rows}


def test_every_nonce_names_the_owner_of_its_key(hub: HubHarness) -> None:
    now = hub.clock()
    user = uuid7()
    session = hub.keys.session(user).key_id
    device = hub.keys.device().principal.principal_id
    agent = stored_agent(hub, user)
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
    session_id = uuid7()
    orchestrator, anonymous = stored_agent(hub, state="open"), stored_agent(hub, state="open")
    with hub.pool.connection() as connection:
        connection.execute(
            "UPDATE hub.agent SET session_id = %s, device_id = %s, device_sig = %s WHERE id = %s",
            (session_id, uuid7(), bytes(64), orchestrator.agent_id),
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
    with hub.pool.connection() as connection:
        connection.execute("DELETE FROM hub.agent WHERE id = %s", (agent.agent_id,))
        connection.execute("DELETE FROM hub.browser_session WHERE key_id = %s", (session,))
    for key in (keys["agent"], keys["session"]):
        assert insert_nonce(hub.pool, key, "n2", now)
    with hub.pool.connection() as connection:
        later = connection.execute(
            "SELECT DISTINCT owner_kind, owner_id::text FROM hub.request_nonce WHERE nonce = 'n2'"
        ).fetchall()
    assert later == [("user", str(user))]
    # the archive keeps the owner with the nonce
    hub.clock.advance(601)
    assert purge_nonces(hub.pool, hub.clock()) == 12
    moved = {
        (row["key_id"], row["nonce"]): (row["owner_kind"], row["owner_id"])
        for row in archived(hub.pool, "request_nonce")
    }
    assert moved[(keys["agent"], "n2")] == ("user", user)
    assert moved[(keys["root"], "n1")] == ("hub", None)


def test_a_stored_owner_is_kept(hub: HubHarness) -> None:
    """A restore inserts the exported owner; the trigger leaves it as it is."""
    with hub.pool.connection() as connection:
        connection.execute(
            "INSERT INTO hub.request_nonce (key_id, nonce, seen_at, owner_kind, owner_id) VALUES"
            " ('platform-root', 'n', %s, 'device', %s)",
            (hub.clock(), uuid7()),
        )
    assert owners(hub)["platform-root"][0] == "device"
