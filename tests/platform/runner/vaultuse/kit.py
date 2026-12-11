"""Test kit of the ADR-904 S1b runner suites (`web.request`): the hub's end of `POST /v1/device/vault/items/{id}/use`
on the credential rig's hub (every request checked against its contract and recorded, the answers queued by the test,
each `200` checked against the response contract), vault item records sealed with the crypto copy's reference
functions and the vector identities, the scope keys of the device and an address double for the request itself."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterable
from typing import Any, cast
from urllib.parse import urlsplit

import httpx

from agent_runner.crypto import vault as vault_format
from agent_runner.crypto.encoding import body_json
from agent_runner.crypto.log import vectors as v
from agent_runner.orgs.db import session as store_session
from agent_runner.orgs.keys import store_scope_key
from agent_runner.vaultuse import web
from tests.platform.runner.credentials.kit import ALICE, Env, ms, pid, world_with_users
from tests.platform.runner.reconcile.rig import PlatformHub, World

Json = dict[str, Any]
ORG = pid("a/org")
WG = pid("a/wg/default")
ITEM = pid("vault/item/one")
KEY = "sk-live-0123456789abcdef"
PASSWORD = "pass-word-of-the-login-9"
ORIGIN = "https://api.example.com"
PUBLIC = "1.1.1.1"
"""A public address the specification names as a test target (07-testing.md section 2.3)."""
TARGET = "/v1/device/vault/items/{id}/use"


def world_with_agent() -> World:
    """The credential rig's world with an agent `bot` of alice next to her (ADR-432)."""
    world = world_with_users()
    world.orgs[ORG].log.agent_add("alice", "bot", "alice", 1, alongside=True)
    return world


def api_key_body(fields: Json | None = None) -> Json:
    return {"name": "Example API", "fields": fields or {"key": KEY, "url": ORIGIN}}


def login_body(fields: Json | None = None) -> Json:
    return {"name": "Example login", "fields": fields or {"username": "agent", "password": PASSWORD, "url": ORIGIN}}


def scope_id_of(scope: str) -> str:
    return {"cred": ALICE, "wg": WG, "org": ORG}[scope]


def record(
    body: Json,
    *,
    scope: str = "wg",
    kind: str = "api_key",
    epoch: int = 1,
    author: str = "alice",
    item_id: str = ITEM,
    key: bytes | None = None,
) -> Json:
    """A vault item record sealed under the collection's vector key of `epoch` and signed by `author`."""
    scope_id = scope_id_of(scope)
    header = vault_format.new_header(
        id=item_id,
        scope=scope,
        scope_id=scope_id,
        kind=kind,
        version=1,
        epoch=epoch,
        author=pid(author),
        ts=ms(1_795_000_000.0),
    )
    sealed = key or v.scope_key(scope, scope_id, epoch)
    return vault_format.seal_item(sealed, header, body_json(body), v.identity(author).sig)


def use_answer(found: Json, **override: Any) -> Json:
    """The hub's answer of the use: the item's metadata and its record."""
    header = found["header"]
    answer = {
        "id": header["id"],
        "scope": header["scope"],
        "scope_id": header["scope_id"],
        "kind": header["kind"],
        "version": header["version"],
        "record": found,
    }
    answer.update(override)
    return answer


def serve_use(hub: PlatformHub, answers: list[tuple[int, Json]]) -> list[tuple[str, Json]]:
    """Let the hub answer `POST /v1/device/vault/items/{id}/use` with `answers` in order; `(item, body)` of each
    request it received."""
    seen: list[tuple[str, Json]] = []
    original = hub.route

    def route(method: str, target: str, body: Any) -> tuple[int, dict[str, Any]]:
        parts = urlsplit(target).path.strip("/").split("/")
        if method == "POST" and parts[:4] == ["v1", "device", "vault", "items"] and parts[5:] == ["use"]:
            hub.check("api/device-vault-item-use.request.json", body)
            seen.append((parts[4], body))
            status, answer = answers.pop(0)
            if status == 200:
                hub.check("api/device-vault-item-use.response.json", answer)
            return status, answer
        return original(method, target, body)

    hub.route = route  # type: ignore[method-assign]
    return seen


async def store_key(env: Env, scope: str, epoch: int = 1, key: bytes | None = None) -> None:
    """The collection's key of `epoch` on the device (as a wrap would have brought it)."""
    scope_id = scope_id_of(scope)
    async with store_session(env.pool) as conn:
        await store_scope_key(
            conn,
            env.sync.storage_key,
            (scope, scope_id, epoch),
            key or v.scope_key(scope, scope_id, epoch),
            source="wrap",
        )


Handler = Callable[[httpx.Request], httpx.Response]
CHUNK = 64 * 1024


class Chunks(httpx.AsyncByteStream):
    """A body that arrives in chunks, as it is (no decoding)."""

    def __init__(self, data: bytes) -> None:
        self.data = data

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for start in range(0, len(self.data), CHUNK):
            yield self.data[start : start + CHUNK]


def address(monkeypatch: Any, handler: Handler, addresses: tuple[str, ...] = (PUBLIC,)) -> list[httpx.Request]:
    """The address double: the host resolves to `addresses`, and `handler` answers the request; the requests sent."""
    sent: list[httpx.Request] = []

    async def resolve(_host: str, _port: int) -> list[str]:
        return list(addresses)

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        found = handler(request)
        # as from a network: the body arrives as a stream the client reads (a body given whole is read by the mock)
        raw = b"".join(cast(Iterable[bytes], found.stream))  # the bytes as given, never decoded
        return httpx.Response(found.status_code, headers=found.headers, stream=Chunks(raw))

    monkeypatch.setattr(web, "resolve", resolve)
    monkeypatch.setattr(web, "TRANSPORT", httpx.MockTransport(answer))
    return sent
