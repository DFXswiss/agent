"""Renewal of the owner's subscription login of the second agent program (`openai_subscription`; owner decision of
2026-12-14: renewed exactly like the first program's logins, ADR-092 section 2 and `quota.renewal`, item MQ-51). An
owner is a user or an organization that holds the record (ADR-1882 as amended on 2026-12-21, ADR-1892 section 6 as
amended): the hub names an organization in `quota_poll_owners` to the device it elects (only central executors once
one holds the organization's credential key, `agent_hub.usage.polling`) and takes the renewal write of its record from
that elected device, which holds the organization's key - the rule of its first-program subscriptions (ADR-1882
amendment of 2026-12-23, `agent_hub.credentials.routes`) -, and `cache` keys the record and its `cred` scope by the
owner's ID, so the record is opened and sealed under the organization's key.

**One renewing party.** The provider rotates the refresh token with every renewal, so two devices that renew the same
login would revoke each other's tokens. As for the first program's further subscriptions, only the device the hub
names for the owner in `quota_poll_owners` renews (`further.owners`; task `quota`, `ProgramRenewer.tick`), and only
towards a hub that accepts the renewal write (`subscriptions.api >= RENEWAL_API`): **the provider is never asked to
rotate a token while the write path does not exist.**

For each such owner, the steps of `quota.renewal`, applied to the owner record `PUT /v1/device/credentials/{owner}/
openai_subscription`:

1. **Pending first.** A renewal this device stored but the hub has not confirmed (`runner.credential_renewal`) is
   written (step 4) before anything else; the token endpoint is not called for the owner meanwhile.
2. **Fresh record.** The record is fetched anew (`cache.fetch`). A record that is no renewable login
   (`renewal.renewable`: `kind: "oauth_login"`, `token`, `refresh_token`, `expires_at`; `login.program_login`) or
   whose access token is not due (`renewal.RENEW_BEFORE_S` before `expires_at`, at once with `force`) is left alone.
3. **Token endpoint, store first.** `POST https://auth.openai.com/oauth/token` (`config.PROGRAM_TOKEN_URL`, fixed in
   the code, no device setting) with JSON
   `{grant_type: "refresh_token", client_id, refresh_token}` - the request the pinned program renews with
   (openai/codex tag `rust-v0.166.0`, `codex-rs/login/src/oauth/client.rs` lines 97-112, client ID
   `codex-rs/login/src/auth/manager.rs` line 1794), `renewal.TIMEOUT_S`. Neither request nor answer is logged. A `200`
   with an access token gives the next body (new `token`, the new `refresh_token` or the old one, `expires_at` from the
   token's `exp`, else the program's own renewal age, `program_login.PROGRAM_REFRESH_AGE`; every other field stays).
   It is sealed as the next record version and kept in `runner.credential_renewal` together with the sealed record it
   replaces - before anything else happens: the provider has rotated the refresh token, and the row is its only copy.
4. **Write.** `cache.put_renewal` (`{record, expected_version, renewal: true}` without a request, the first program's
   renewal write). As in `quota.renewal.flush`, every attempt opens the row's record and seals it again under the
   newest `CK` epoch this device holds (`_resealed`), so a key rotation since the renewal does not strand it; an
   `epoch_stale` refusal is tried again with the next seal. Written -> the row goes. `version_conflict` -> the
   current record decides, as in `quota.renewal`: does it still hold the refresh token the renewal replaced (the
   owner or a renewal changed another field), the new tokens are merged into it (its other fields win), sealed for
   its version and kept for the next try; otherwise a newer login won and the row goes. A gone record drops the row;
   a transport error, a refusal or a missing key keep it for the next tick.
5. **`invalid_grant`.** A `400`/`401` whose JSON names `error: "invalid_grant"`: the login is dead. The record is
   written as its next version without `token` and `refresh_token`, with `relogin: "renewal_refused"`, but only while
   the current record still holds the refused refresh token. Any other answer is tried again after `renewal.RETRY_S`.

Unlike the first program's further subscriptions (`central.renewals`, ADR-538 step P2) a pending row is not handed to
the central executor yet: this login's record is an owner record of the device's cache, whose central measurement the
hub has not announced (an open point of PR-A/B).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx
from psycopg.types.json import Jsonb

from agent_runner.config import PROGRAM_OAUTH_CLIENT_ID, PROGRAM_TOKEN_URL
from agent_runner.credentials import cache
from agent_runner.login.program_login import KIND, PROGRAM_REFRESH_AGE, TOKEN_RE, claims
from agent_runner.orgs.db import session as store_session
from agent_runner.quota import renewal
from agent_runner.quota.further import owners
from agent_runner.quota.reader import ClientFactory, default_client
from agent_runner.sessions.records import time_text
from agent_runner.sync.http import HubRefusal, HubTransportError

ATTRIBUTE = "quota_program_renewer"
RENEWAL_API = 7
"""`subscriptions.api` from which the hub accepts the renewal write of an owner's subscription login without a request
(`contracts/api/device-state.response.json`, `contracts/changes/second-program-direct-access.md`)."""
TOKEN_FIELDS = ("token", "refresh_token", "expires_at")


@dataclass(frozen=True)
class Pending:
    """A renewal not yet confirmed by the hub (a row of `runner.credential_renewal`): the sealed record it replaces
    (version `base_version`) and the sealed next version."""

    owner: str
    base_version: int
    base_record: Mapping[str, Any]
    record: Mapping[str, Any]


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.renewal {text}\n")
    context.log.flush()


def accepted(desired: Mapping[str, Any] | None) -> bool:
    """The hub accepts the renewal write (`subscriptions.api >= RENEWAL_API`, module docstring)."""
    found = None if desired is None else desired.get("subscriptions")
    version = found.get("api") if isinstance(found, Mapping) else None
    return isinstance(version, int) and not isinstance(version, bool) and version >= RENEWAL_API


async def pending(context: Any, owner: str) -> Pending | None:
    async with store_session(context.pool) as conn:
        row = await (
            await conn.execute(
                "SELECT base_version, base_record, record FROM runner.credential_renewal"
                " WHERE owner_id = %s AND kind = %s",
                (owner, KIND),
            )
        ).fetchone()
    return None if row is None else Pending(owner, int(row[0]), row[1], row[2])


async def _keep(context: Any, item: Pending) -> None:
    async with store_session(context.pool) as conn:
        await conn.execute(
            "INSERT INTO runner.credential_renewal (owner_id, kind, base_version, base_record, record)"
            " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (owner_id, kind) DO UPDATE SET base_version ="
            " EXCLUDED.base_version, base_record = EXCLUDED.base_record, record = EXCLUDED.record",
            (item.owner, KIND, item.base_version, Jsonb(dict(item.base_record)), Jsonb(dict(item.record))),
        )


async def _drop(context: Any, owner: str, reason: str) -> None:
    async with store_session(context.pool) as conn:
        await conn.execute("DELETE FROM runner.credential_renewal WHERE owner_id = %s AND kind = %s", (owner, KIND))
    _line(context, f"program_pending_dropped owner={owner} reason={reason}")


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


def _record_id(record: Mapping[str, Any]) -> str:
    header = record.get("header")
    assert isinstance(header, Mapping)  # a record the cache verified
    return str(header["id"])


@dataclass
class ProgramRenewer:
    """The renewals of the second program's subscription logins on this device (module docstring)."""

    context: Any
    client: ClientFactory = default_client
    retry_at: dict[str, float] = field(default_factory=dict)
    """Owner -> when a failed renewal may be tried again."""

    async def tick(self, desired: Mapping[str, Any] | None, now: float) -> None:
        if not accepted(desired):
            return  # no write path: never rotate at the provider (module docstring)
        for owner in owners(desired):
            try:
                await self.renew(owner, now)
            except Exception as exc:  # one owner never stops the others
                _line(self.context, f"program_renew_failed owner={owner} error={type(exc).__name__}")
                self.retry_at[owner] = now + renewal.RETRY_S

    async def renew(self, owner: str, now: float, *, force: bool = False) -> bool:
        """Renew the owner's login when it is due (module docstring); True when a new version was written."""
        if now < self.retry_at.get(owner, float("-inf")):
            return False
        waiting = await pending(self.context, owner)
        if waiting is not None:
            return await self._flush(waiting, now)
        try:
            record = await cache.fetch(self.context, owner, KIND)
            if record is None:
                return False
            body = await cache.open_record(self.context, owner, KIND, record)
        except (cache.CredentialUnavailable, cache.RecordRefused, HubRefusal, HubTransportError) as exc:
            _line(self.context, f"program_renew_failed owner={owner} stage=record error={type(exc).__name__}")
            self.retry_at[owner] = now + renewal.RETRY_S
            return False
        try:
            expiry = renewal.expires(body)
            if expiry is None or not (force or now >= expiry - renewal.RENEW_BEFORE_S):
                return False
            version = int(record["header"]["version"])
            return await self._exchange(owner, version, record, body, now)
        finally:
            body.clear()

    async def _exchange(
        self, owner: str, version: int, record: Mapping[str, Any], body: dict[str, Any], now: float
    ) -> bool:
        url = PROGRAM_TOKEN_URL
        request = {
            "grant_type": "refresh_token",
            "client_id": PROGRAM_OAUTH_CLIENT_ID,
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
                return await self._refused(owner, body["refresh_token"], now)
            found = renewed(body, answer, now) if response.status_code == 200 else None
            if found is None:
                _line(self.context, f"program_renew_failed owner={owner} status={response.status_code}")
                self.retry_at[owner] = now + renewal.RETRY_S
                return False
            try:  # the epoch the body was just opened with exists: sealing cannot miss a key
                sealed = await cache.seal(self.context, owner, KIND, _record_id(record), version=version, body=found)
            finally:
                found.clear()
            item = Pending(owner, version, record, sealed)
            await _keep(self.context, item)  # store first: the row is the rotated token's only copy
            _line(self.context, f"program_renewal_stored owner={owner} base={version}")
            return await self._flush(item, now)
        finally:
            answer.clear()

    async def _resealed(self, item: Pending) -> dict[str, Any]:
        """The pending record sealed again under the newest `CK` epoch this device holds, as `quota.renewal.flush`
        does on every attempt: a key rotation since the renewal (the hub refuses an older epoch with `epoch_stale`,
        before it compares the version) never strands the rotated refresh token in the row."""
        body = await cache.open_record(self.context, item.owner, KIND, item.record)
        try:
            return await cache.seal(
                self.context, item.owner, KIND, _record_id(item.record), version=item.base_version, body=body
            )
        finally:
            body.clear()

    async def _flush(self, item: Pending, now: float) -> bool:
        """Write the pending renewal (module docstring, step 4), sealed anew under the newest epoch on every attempt
        (`_resealed`; an `epoch_stale` refusal is tried again at once with the next seal); True when it was written."""
        for _attempt in range(cache.PUT_ATTEMPTS):
            try:
                sealed = await self._resealed(item)
                try:
                    stored = await cache.put_renewal(self.context, item.owner, KIND, sealed, item.base_version)
                except cache.CredentialUnavailable as refused:
                    if refused.code != "epoch_stale":
                        raise
                    _line(self.context, f"program_pending_resealed owner={item.owner} reason=epoch_stale")
                    continue
                if stored is not None:
                    await _drop(self.context, item.owner, "written")
                    self.retry_at.pop(item.owner, None)
                    _line(self.context, f"program_renewed owner={item.owner} version={stored}")
                    return True
                rebased = await self._rebase(item)
            except (cache.CredentialUnavailable, cache.RecordRefused, HubRefusal, HubTransportError) as exc:
                _line(self.context, f"program_pending_kept owner={item.owner} error={type(exc).__name__}")
                self.retry_at[item.owner] = now + renewal.RETRY_S
                return False
            if rebased is None:
                return False
            item = rebased
        self.retry_at[item.owner] = now + renewal.RETRY_S
        _line(self.context, f"program_pending_kept owner={item.owner} error=attempts")
        return False

    async def _rebase(self, item: Pending) -> Pending | None:
        """After a `version_conflict`: the row merged into the current record (kept), or None (dropped) when the
        current record no longer holds the refresh token the renewal replaced - a newer login won - or is gone."""
        current = await cache.fetch(self.context, item.owner, KIND)
        if current is None:
            await _drop(self.context, item.owner, "gone")
            return None
        base = await cache.open_record(self.context, item.owner, KIND, item.base_record)
        now_body = await cache.open_record(self.context, item.owner, KIND, current)
        new = await cache.open_record(self.context, item.owner, KIND, item.record)
        try:
            if now_body.get("refresh_token") != base.get("refresh_token"):
                await _drop(self.context, item.owner, "newer_login")
                return None
            merged = {name: value for name, value in now_body.items() if name != "relogin"}
            merged.update({name: new[name] for name in TOKEN_FIELDS if name in new})
            version = int(current["header"]["version"])
            sealed = await cache.seal(self.context, item.owner, KIND, _record_id(current), version=version, body=merged)
            merged.clear()
            rebased = Pending(item.owner, version, current, sealed)
            await _keep(self.context, rebased)
            return rebased
        finally:
            base.clear()
            now_body.clear()
            new.clear()

    async def _refused(self, owner: str, refused: str, now: float) -> bool:
        """Mark the record "log in again" while it still holds the refused refresh token (module docstring, step 5)."""
        _line(self.context, f"program_renew_refused owner={owner}")
        for _attempt in range(cache.PUT_ATTEMPTS):
            try:
                current = await cache.fetch(self.context, owner, KIND)
                if current is None:
                    return False
                body = await cache.open_record(self.context, owner, KIND, current)
                try:
                    if body.get("refresh_token") != refused:
                        return False  # a newer login or renewal won
                    marked = {name: value for name, value in body.items() if name not in ("token", "refresh_token")}
                finally:
                    body.clear()
                marked["relogin"] = renewal.RELOGIN
                version = int(current["header"]["version"])
                sealed = await cache.seal(self.context, owner, KIND, _record_id(current), version=version, body=marked)
                marked.clear()
                stored = await cache.put_renewal(self.context, owner, KIND, sealed, version)
            except (cache.CredentialUnavailable, cache.RecordRefused, HubRefusal, HubTransportError) as exc:
                _line(self.context, f"program_relogin_failed owner={owner} error={type(exc).__name__}")
                self.retry_at[owner] = now + renewal.RETRY_S
                return False
            if stored is not None:
                _line(self.context, f"program_relogin owner={owner} version={stored}")
                return True
        return False


def renewer(context: Any) -> ProgramRenewer:
    """The renewer of this daemon (one per context)."""
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, ProgramRenewer):
        return found
    created = ProgramRenewer(context=context)
    setattr(context, ATTRIBUTE, created)
    return created
