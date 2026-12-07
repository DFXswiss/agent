"""The Telegram routes of the hub fake as the hub runs them (ADR-706; `agent_hub.credentials.routes`,
`agent_hub.telegram`):

- `PUT /v1/me/credentials/telegram_bot` needs the plaintext `bot_id` (`400 request_invalid`, pointer `/bot_id`,
  without it; and for every other kind with it); the bot of another user is `409 id_conflict` with reason
  `bot_in_use` and nothing is stored; the mirror `use` keeps one user per bot, a write with another bot starts its
  state again (`unchecked`, zero counters: `agent_hub.telegram.store.mirror`), and a deleted record frees it;
- `GET /v1/me/telegram`: `{"telegram": null}` without a record, else the state the device reported (`reports`, by
  default `unchecked` with zero counters);
- `GET /v1/me/orchestrator`: `orchestrator` of the user (`hosted`, by default none).

The request body of the write and every answer the fake derives are checked against their contracts
(`contracts/api/me-credential-put.request.json`, `me-telegram-get.response.json`, `me-orchestrator-get.response.json`),
so the double cannot drift from the hub's shapes; only `raw` and `raw_hosted` (a hub of another shape, on purpose)
are left unchecked.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cache
from typing import Any, cast

from tests.platform.contracts.harness import Contracts

from ..hubfake import HubFake, Json, Request

KIND = "telegram_bot"
PUT_REQUEST = "api/me-credential-put.request.json"
TELEGRAM_RESPONSE = "api/me-telegram-get.response.json"
ORCHESTRATOR_RESPONSE = "api/me-orchestrator-get.response.json"


@cache
def contracts() -> Contracts:
    return Contracts.load()


@dataclass
class Telegram:
    use: dict[int, str] = field(default_factory=dict)
    """`bot_id` → the user whose record names it (`hub.telegram_bot_use`)."""
    reports: dict[str, Json] = field(default_factory=dict)
    hosted: dict[str, Json] = field(default_factory=dict)
    """The answer `orchestrator` of `GET /v1/me/orchestrator` per user."""
    raw: dict[str, object] = field(default_factory=dict)
    """A whole answer of `GET /v1/me/telegram` per user instead of the derived one (a hub of another shape)."""
    raw_hosted: dict[str, object] = field(default_factory=dict)
    """A whole answer of `GET /v1/me/orchestrator` per user instead of `hosted` (a hub of another shape)."""


def state(hub: HubFake) -> Telegram:
    found = getattr(hub, "telegram_fake", None)
    if found is None:
        found = Telegram()
        setattr(hub, "telegram_fake", found)  # noqa: B010
    return cast(Telegram, found)


def install(hub: HubFake) -> None:
    found = state(hub)
    original_put = hub.r_credential_put

    def put(request: Request, body: Json, kind: str) -> tuple[int, Any]:
        bot_id = body.get("bot_id")
        plain = {name: value for name, value in body.items() if name != "bot_id"}
        if (kind == KIND) != (bot_id is not None):
            return 400, {"error": "request_invalid", "detail": {"pointers": ["/bot_id"]}}
        contracts().validate(PUT_REQUEST, body)
        user = cast(str, request.user)
        if bot_id is None:
            return original_put(request, plain, kind)
        if found.use.get(bot_id, user) != user:
            return 409, {"error": "id_conflict", "detail": {"reason": "bot_in_use"}}
        status, answer = original_put(request, plain, kind)
        if status == 200:
            for other, owner in list(found.use.items()):
                if owner == user and other != bot_id:
                    # another bot: the mirror's row starts again (`agent_hub.telegram.store.mirror`)
                    del found.use[other]
                    found.reports.pop(user, None)
            found.use[bot_id] = user
        return status, answer

    def delete(request: Request, body: Any, kind: str) -> tuple[int, Any]:
        user = cast(str, request.user)
        if hub.credentials.pop((user, kind), None) is None:
            return 404, {"error": "not_found"}
        if kind == KIND:
            for bot, owner in list(found.use.items()):
                if owner == user:
                    del found.use[bot]
        return 200, {}

    def telegram(request: Request, body: Any) -> tuple[int, Any]:
        user = cast(str, request.user)
        if user in found.raw:
            return 200, found.raw[user]
        bot = next((bot for bot, owner in found.use.items() if owner == user), None)
        report = found.reports.get(user, {"state": "unchecked", "state_at": None, "refused": 0, "blocked": 0})
        answer = {"telegram": None if bot is None else {"bot_id": bot, **report}}
        contracts().validate(TELEGRAM_RESPONSE, answer)
        return 200, answer

    def orchestrator(request: Request, body: Any) -> tuple[int, Any]:
        user = cast(str, request.user)
        if user in found.raw_hosted:
            return 200, found.raw_hosted[user]
        # the newest hosted orchestrator and the list of them, newest first (`agent_hub.agents.hosted.view`)
        newest = found.hosted.get(user)
        answer = {"orchestrator": newest, "orchestrators": [] if newest is None else [newest]}
        contracts().validate(ORCHESTRATOR_RESPONSE, answer)
        return 200, answer

    hub.override("r_credential_put", put)
    deleting = r"/v1/me/credentials/(?P<kind>[a-z_]+)"
    # the delete of `fakes.credkey` with the bot's mirror freed, as the hub deletes the row with the record
    hub.routes[:] = [route for route in hub.routes if route[:2] != ("DELETE", deleting)]
    hub.add_route("DELETE", deleting, delete)
    hub.add_route("GET", r"/v1/me/telegram", telegram)
    hub.add_route("GET", r"/v1/me/orchestrator", orchestrator)
