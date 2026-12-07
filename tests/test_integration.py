from __future__ import annotations

import uuid
from pathlib import Path

import httpx

from fastapi.testclient import TestClient

from agent_core.app import create_app
from agent_core.config import Config
from agent_core.db import Store as HubStore
from agent_core.github import FakeGitHub
from agent_cli.hub import Hub
from agent_cli.pg import create_database, drop_database
from agent_cli.store import Store
from tests.conftest import idle_record, sign_in


class _Client:
    """Starlette TestClient dressed as the httpx client Hub expects."""

    def __init__(self, inner: TestClient) -> None:
        self.inner = inner

    def request(self, method: str, url: str, **kwargs):
        parsed = httpx.URL(url)
        path = parsed.path
        if parsed.query:
            path = f"{path}?{parsed.query}"
        return self.inner.request(method, path, **kwargs)

    def close(self) -> None:
        self.inner.close()


def _pair(client: TestClient, store: Store, code: str, name: str) -> None:
    challenge = "c" + store.device_id().replace("-", "")[:20]
    hub = Hub("http://hub", client=_Client(client))
    prepared = hub.prepare(store.device_id(), challenge, name)
    sign_in(client, code)
    confirm = client.post("/pair/confirm", json={"challenge": challenge, "pair_code": prepared["pair_code"]})
    assert confirm.status_code == 200, confirm.text
    wait = hub.wait(store.device_id(), challenge)
    store.set_meta("device_token", wait["token"])
    store.set_meta("github_login", wait["login"])
    store.set_meta("hub_url", "http://hub")


def test_two_devices_team_sync_and_restore(tmp_path: Path, pg_admin_dsn: str, cfg: Config) -> None:
    # The hub of the hub tests (`cfg` of tests/conftest.py: alice and bob in the team dfx), without the record.
    hub_store = HubStore(cfg.database)
    app = create_app(
        cfg, github=FakeGitHub({"code-alice": "alice", "code-bob": "bob"}), store=hub_store, record=idle_record
    )
    alice_http = TestClient(app)
    bob_http = TestClient(app)
    names: list[str] = []
    stores: list[Store] = []

    def device_store(directory: str, prefix: str) -> Store:
        name = prefix + uuid.uuid4().hex[:14]
        names.append(name)
        stores.append(Store(tmp_path / directory, dsn=create_database(pg_admin_dsn, name)))
        return stores[-1]

    try:
        alice = device_store("alice", "ta")
        bob = device_store("bob", "tb")
        _pair(alice_http, alice, "code-alice", "alice-box")
        _pair(bob_http, bob, "code-bob", "bob-box")

        alice.write("session", "insert", "sess-a", {"id": "sess-a", "kind": "human", "status": "active", "title": "A"})
        alice.write(
            "task",
            "insert",
            "task-a",
            {"id": "task-a", "session_id": "sess-a", "title": "Alice work", "state": "open", "workflow": "implement"},
        )

        alice_hub = Hub("http://hub", token=alice.meta("device_token"), client=_Client(alice_http))
        bob_hub = Hub("http://hub", token=bob.meta("device_token"), client=_Client(bob_http))
        alice_hub.push(alice.pending_events())
        pulled = bob_hub.pull({})
        titles = [e["payload"].get("title") for e in pulled["events"]]
        assert "Alice work" not in titles
        assert pulled.get("inbox") == []

        wiped = device_store("alice-wiped", "tw")
        wiped.set_meta("device_id", alice.device_id())
        wiped.set_meta("device_token", alice.meta("device_token"))
        wiped.set_meta("github_login", "alice")
        restore = alice_hub.restore()
        assert restore["device_id"] == alice.device_id()
        own = restore["own_events"] if "own_events" in restore else restore.get("events") or []
        for event in own:
            wiped.apply_remote(event)
        for row in list(restore.get("inbox") or []) + list(restore.get("pings") or []):
            wiped.apply_replica_row(row)
        assert wiped.row("task", "task-a")["title"] == "Alice work"
    finally:
        alice_http.close()
        bob_http.close()
        hub_store.close()
        # The device databases are dropped, as `pg_dsn` drops its own: none outlives the test on the shared server.
        for store in stores:
            store.close()
        for name in names:
            drop_database(pg_admin_dsn, name)
