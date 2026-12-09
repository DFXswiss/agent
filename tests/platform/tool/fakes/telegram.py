"""The Telegram routes of the hub fake as the hub runs them (ADR-706; `agent_hub.credentials.routes`,
`agent_hub.telegram`):

- `PUT /v1/me/credentials/telegram_bot` needs the plaintext `bot_id` (`400 request_invalid`, pointer `/bot_id`,
  without it; and for every other kind with it); the version is checked first (`409 version_conflict`, as the hub's
  `put_record`); a bot another user's row claims (`claimed`: that user's serving
  device reported `ok`) is `409 id_conflict` with reason `bot_in_use` and nothing is stored, a bot another user only
  names is not; a write with another bot starts its state again (`unchecked`, zero counters, unclaimed:
  `agent_hub.telegram.store.mirror`), a new version of the same bot sets a reported state back to `unchecked` at the
  time of the write and keeps the counters and the claim (the same function), and a deleted record frees it (its row
  is marked removed, E-66);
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

from ..hubfake import HubFake, Json, Request, now_ms_text

KIND = "telegram_bot"
PUT_REQUEST = "api/me-credential-put.request.json"
TELEGRAM_RESPONSE = "api/me-telegram-get.response.json"
ORCHESTRATOR_RESPONSE = "api/me-orchestrator-get.response.json"


@cache
def contracts() -> Contracts:
    return Contracts.load()


@dataclass
class Telegram:
    use: dict[str, int] = field(default_factory=dict)
    """User → the `bot_id` their record names (`hub.telegram_bot_use`, the rows without `removed_at`); two users may
    name one bot while neither holds the claim."""
    claimed: set[str] = field(default_factory=set)
    """The users whose row claims its bot (the serving device reported `ok`, `agent_hub.telegram.store.report`)."""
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
        stored = hub.credentials.get((user, kind))
        # another kind; or a version that is not the stored one: the hub checks the version before the bot
        # (`agent_hub.credentials.records.put_record`), `409 version_conflict` also for a bot another user claims
        if bot_id is None or body.get("expected_version") != (0 if stored is None else stored["version"]):
            return original_put(request, plain, kind)
        # only another user's CLAIMED row holds the bot (`agent_hub.telegram.store.mirror`)
        if any(found.use[other] == bot_id for other in found.claimed if other != user):
            return 409, {"error": "id_conflict", "detail": {"reason": "bot_in_use"}}
        status, answer = original_put(request, plain, kind)
        if status != 200:
            return status, answer
        if found.use.get(user) == bot_id:
            report = found.reports.get(user)
            if report is not None and report["state"] != "unchecked":
                # a new version of the same bot (a new token, a link): `unchecked` from now on, the counters and the
                # claim kept, until the device checks it again (`agent_hub.telegram.store.mirror`)
                found.reports[user] = {**report, "state": "unchecked", "state_at": now_ms_text()}
            return status, answer
        if user in found.use:
            # another bot: the mirror's row starts again, unclaimed (`agent_hub.telegram.store.mirror`)
            found.reports.pop(user, None)
            found.claimed.discard(user)
        found.use[user] = bot_id
        return status, answer

    def delete(request: Request, body: Any, kind: str) -> tuple[int, Any]:
        user = cast(str, request.user)
        if hub.credentials.pop((user, kind), None) is None:
            return 404, {"error": "not_found"}
        if kind == KIND:
            # the row is marked removed and loses its claim (E-66): it names no bot of the user any more
            found.use.pop(user, None)
            found.claimed.discard(user)
            found.reports.pop(user, None)
        return 200, {}

    def telegram(request: Request, body: Any) -> tuple[int, Any]:
        user = cast(str, request.user)
        if user in found.raw:
            return 200, found.raw[user]
        bot = found.use.get(user)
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
    # the delete of `fakes.credkey` with the bot's mirror freed, as the hub marks the row removed with the record
    hub.routes[:] = [route for route in hub.routes if route[:2] != ("DELETE", deleting)]
    hub.add_route("DELETE", deleting, delete)
    hub.add_route("GET", r"/v1/me/telegram", telegram)
    hub.add_route("GET", r"/v1/me/orchestrator", orchestrator)
