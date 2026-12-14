"""Renewal of the owner's subscription login of the second agent program (`openai_subscription`; owner decision of
2026-12-14: renewed like the first program's logins, ADR-092 section 2 and `quota.renewal`).

**One renewing party.** The provider rotates the refresh token with every renewal, so two devices that renew the same
login would revoke each other's tokens. Exactly as for the first program's further subscriptions, only the device the
hub names for the owner in `quota_poll_owners` renews (`further.owners`; task `quota`, `ProgramRenewer.tick`).

For each such owner whose record opens here (`credentials.cache.opened`, fetched on demand) and holds a renewable login
(`renewal.renewable`: `kind: "oauth_login"`, `token`, `refresh_token`, `expires_at`; `login.program_login`):

1. **Due.** `renewal.RENEW_BEFORE_S` before `expires_at`, or at once with `force` (the provider refused the token).
2. **Token endpoint.** `POST OPENAI_TOKEN_URL` (default `https://auth.openai.com/oauth/token`) with JSON
   `{grant_type: "refresh_token", client_id, refresh_token}` - the request the pinned program renews with (openai/codex
   tag `rust-v0.166.0`, `codex-rs/login/src/oauth/client.rs` lines 97-112, client ID `codex-rs/login/src/auth/
   manager.rs` line 1794), `renewal.TIMEOUT_S`, no redirects. Neither the request nor the answer is logged.
3. **Write.** A `200` with an access token gives the next body: the new `token`, the new `refresh_token` (or the old
   one when the answer names none), `expires_at` from the new token's `exp` (else the program's own renewal age,
   `program_login.PROGRAM_REFRESH_AGE`); the account and every other field stay. It is written as the owner's next
   record version under `CK` (`cache.put` with `renewal: true`, no request). The running sessions on the login are
   provisioned with the new version by the renewal of their gateways (`model.gateways.owner_target`). A write that
   fails keeps the body in this process's memory (`unwritten`) and is tried again at the next tick before the token
   endpoint is called again - the rotated refresh token exists nowhere else.
4. **`invalid_grant`.** A `400`/`401` whose JSON names `error: "invalid_grant"`: the login is dead. The record is
   written without `token` and `refresh_token`, with `relogin: "renewal_refused"`, while it still holds the refused
   refresh token; its sessions then lose the access (`model.gateways`), and the owner logs in again.
5. Any other answer, a malformed one or a network error is tried again after `renewal.RETRY_S`.

The write without a request needs the hub's acceptance of a renewal by the measuring device (the hub's side of the
owner decision); a refused write is logged (`write_failed`) and kept for the next tick.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx

from agent_runner.config import DEFAULT_OPENAI_OAUTH_CLIENT_ID, DEFAULT_OPENAI_TOKEN_URL
from agent_runner.credentials import cache
from agent_runner.login.program_login import KIND, PROGRAM_REFRESH_AGE, TOKEN_RE, claims
from agent_runner.quota import renewal
from agent_runner.quota.further import owners
from agent_runner.quota.reader import ClientFactory, default_client
from agent_runner.sessions.records import time_text
from agent_runner.sync.http import HubRefusal, HubTransportError

ATTRIBUTE = "quota_program_renewer"


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.renewal {text}\n")
    context.log.flush()


def _answer(response: httpx.Response) -> dict[str, Any]:
    try:
        found = response.json()
    except ValueError:
        return {}
    return dict(found) if isinstance(found, dict) else {}


def renewed(body: Mapping[str, Any], answer: Mapping[str, Any], now: float) -> dict[str, Any] | None:
    """The next body from a `200` of the token endpoint (module docstring, step 3); None without a usable access
    token or with a malformed refresh token."""
    token, refresh = answer.get("access_token"), answer.get("refresh_token")
    if not isinstance(token, str) or not TOKEN_RE.fullmatch(token):
        return None
    if refresh is not None and not (isinstance(refresh, str) and TOKEN_RE.fullmatch(refresh)):
        return None
    expiry = claims(token).get("exp")
    if isinstance(expiry, bool) or not isinstance(expiry, (int, float)) or expiry <= now:
        expiry = now + PROGRAM_REFRESH_AGE
    found = {name: value for name, value in body.items() if name != "relogin"}
    found.update({"token": token, "expires_at": time_text(float(expiry))})
    if refresh is not None:
        found["refresh_token"] = refresh
    return found


@dataclass
class ProgramRenewer:
    """The renewals of the second program's subscription logins on this device (module docstring)."""

    context: Any
    client: ClientFactory = default_client
    retry_at: dict[str, float] = field(default_factory=dict)
    """Owner -> when a failed renewal may be tried again."""
    unwritten: dict[str, dict[str, Any]] = field(default_factory=dict)
    """Owner -> a renewed body whose write failed (module docstring, step 3)."""

    async def tick(self, desired: Mapping[str, Any] | None, now: float) -> None:
        named = owners(desired)
        for owner in [name for name in self.unwritten if name not in named]:
            self.unwritten.pop(owner).clear()  # no longer this device's: the next renewing device logs in again
        for owner in named:
            try:
                await self.renew(owner, now)
            except Exception as exc:  # one owner never stops the others
                _line(self.context, f"program_renew_failed owner={owner} error={type(exc).__name__}")
                self.retry_at[owner] = now + renewal.RETRY_S

    async def renew(self, owner: str, now: float, *, force: bool = False) -> bool:
        """Renew the owner's login when it is due (module docstring); True when a new version was written."""
        if now < self.retry_at.get(owner, float("-inf")):
            return False
        if owner in self.unwritten:
            return await self._write(owner, self.unwritten[owner], now)
        try:
            async with cache.opened(self.context, owner, KIND) as opened:
                body = dict(opened)
        except cache.CredentialUnavailable as exc:
            if exc.reason != "missing":
                _line(self.context, f"program_renew_failed owner={owner} stage=record reason={exc.reason}")
                self.retry_at[owner] = now + renewal.RETRY_S
            return False
        try:
            expiry = renewal.expires(body)
            if expiry is None or not (force or now >= expiry - renewal.RENEW_BEFORE_S):
                return False
            return await self._exchange(owner, body, now)
        finally:
            body.clear()

    async def _exchange(self, owner: str, body: dict[str, Any], now: float) -> bool:
        config = getattr(self.context, "config", None)
        url = getattr(config, "openai_token_url", DEFAULT_OPENAI_TOKEN_URL)
        request = {
            "grant_type": "refresh_token",
            "client_id": DEFAULT_OPENAI_OAUTH_CLIENT_ID,
            "refresh_token": body["refresh_token"],
        }
        try:
            async with self.client() as client:
                response = await client.post(url, json=request, timeout=renewal.TIMEOUT_S)
        except httpx.HTTPError as exc:
            _line(self.context, f"program_renew_failed owner={owner} error={type(exc).__name__}")
            self.retry_at[owner] = now + renewal.RETRY_S
            return False
        finally:
            request.clear()
        answer = _answer(response)
        try:
            if response.status_code in (400, 401) and answer.get("error") == "invalid_grant":
                return await self._refused(owner, body, now)
            found = renewed(body, answer, now) if response.status_code == 200 else None
            if found is None:
                _line(self.context, f"program_renew_failed owner={owner} status={response.status_code}")
                self.retry_at[owner] = now + renewal.RETRY_S
                return False
            self.unwritten[owner] = found
            return await self._write(owner, found, now)
        finally:
            answer.clear()

    async def _write(self, owner: str, body: dict[str, Any], now: float) -> bool:
        try:
            version = await cache.put(self.context, owner, KIND, body, None)
        except (cache.CredentialUnavailable, HubRefusal, HubTransportError) as exc:
            _line(self.context, f"program_write_failed owner={owner} error={type(exc).__name__}")
            self.retry_at[owner] = now + renewal.RETRY_S
            return False
        self.unwritten.pop(owner, None)
        body.clear()
        self.retry_at.pop(owner, None)
        _line(self.context, f"program_renewed owner={owner} version={version}")
        return True

    async def _refused(self, owner: str, body: Mapping[str, Any], now: float) -> bool:
        """Mark the record "log in again" while it still holds the refused refresh token (module docstring, step 4)."""
        _line(self.context, f"program_renew_refused owner={owner}")
        refused = body["refresh_token"]

        async def slot() -> tuple[int, str, dict[str, Any]]:
            version, record_id = await cache.current_slot(self.context, owner, KIND)
            async with cache.opened(self.context, owner, KIND) as current:
                if current.get("refresh_token") != refused:
                    raise _Moved
                marked = {name: value for name, value in current.items() if name not in ("token", "refresh_token")}
            marked["relogin"] = renewal.RELOGIN
            return version, record_id, marked

        try:
            version = await cache.put(self.context, owner, KIND, {}, None, slot=slot)
        except _Moved:
            return False
        except (cache.CredentialUnavailable, HubRefusal, HubTransportError) as exc:
            _line(self.context, f"program_relogin_failed owner={owner} error={type(exc).__name__}")
            self.retry_at[owner] = now + renewal.RETRY_S
            return False
        _line(self.context, f"program_relogin owner={owner} version={version}")
        return True


class _Moved(Exception):
    """The record no longer holds the refused refresh token: a newer login or renewal won."""


def renewer(context: Any) -> ProgramRenewer:
    """The renewer of this daemon (one per context)."""
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, ProgramRenewer):
        return found
    created = ProgramRenewer(context=context)
    setattr(context, ATTRIBUTE, created)
    return created
