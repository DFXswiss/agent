"""Renewal of further Claude subscriptions by the device that measures their owner (KOR-71, ADR-092 section 2;
05-runner.md section 10.6).

A further subscription logged in with the full login (`kind: "oauth_login"`, `login/full_login.py`) holds a
short-lived access token (`token`, `expires_at`) and a refresh token. The `quota` task of the device that measures
the owner (`further.FurtherPoller`, owners of `quota_poll_owners` - never two devices at once) calls `Renewer.renew`
for such a record `RENEW_BEFORE_S` before `expires_at` and at once after the usage endpoint answered `401` (step 5a):

1. **Fresh record.** The record is fetched anew (`subscriptions.fetch`); a record without both tokens (not logged
   in, logged out by its owner, refused before) or whose fresh version is not due (a newer login) is not renewed.
2. **Token endpoint.** `POST CLAUDE_TOKEN_URL` with JSON `{grant_type: "refresh_token", refresh_token, client_id:
   CLAUDE_OAUTH_CLIENT_ID, scope}` (the record's scopes), `TIMEOUT`, no redirects - the request the pinned Claude
   Code renews with. Neither the request nor the answer is logged; a failure logs its status or error type only, and
   one of `REFUSALS` the words of `refusal_words` with it.
   The answer may take longer than the connection (`TIMEOUT`): the provider may have replaced the refresh token by
   then, and an answer that comes too late loses the only copy of the new one.
   What the sealing needs - the key, the device's identity - is read before it (`cache.sealer`).
3. **Store first.** A `200` with an access token and `expires_in` gives the next body (new `token`, the new
   `refresh_token` or the old one when the answer has none, `expires_at`, `scopes` when the answer names them,
   `login_ends_at` when it tells the end of the login, `refresh_token_expires_in` in seconds; `relogin` dropped).
   The name of that last field is taken from public descriptions and was not verified against a live answer: an answer
   without it, or with a value out of form, changes nothing, and the end the record holds stays
   (`login.full_login.login_end`).
   It is sealed as the next record version (`subscriptions.seal`) and kept in
   `runner.subscription_renewal` together with the sealed record it replaces - before anything else happens, also the
   end of the connection: from the answer to the row nothing runs that may fail but the storing itself. A stop of the
   daemon cancels the task, but neither the request nor the storing of its answer (`to_end`), and no request begins
   while the daemon stops (`claims.allowed`). The mark of a renewal after a `401` (`refusals`) follows in a
   transaction of its own (`noted`). Only then is it written (`flush`).
3a. **Hand-over** (HOT-26, ADR-092 section 5): the provider revoked the former access token with this answer. Before
   the write the new token goes to the sessions of this device on the record (`model.gateways.hand_over`: the pool's
   entry `sub-<id>` and the gateways of the sessions bound to it), so they lose as little as possible; sessions on
   other devices get it with the record (hint, next refresh of the pool) and a request refused meanwhile is carried
   on by `model.revocation`. It is bound to the login it was made of, by its time and signature: once another login took
   its place on this device, nothing is handed over. A failure of the hand-over is logged and changes nothing else.
4. **Write** (`flush`, also on every tick while a row exists - the token endpoint is not called again for the record
   meanwhile): the opened row is sealed anew under the newest epoch and written with `PUT
   /v1/device/subscriptions/{id}` without a request (`subscriptions.put_sealed`). Written → the row goes.
   `version_conflict` → the current record decides: does it hold the new access and the new refresh token, an
   earlier write arrived and the row goes; is it the login the renewal was made of (`follows`: it still holds the
   refresh token the renewal replaced, an owner changed its name, note or use; or its version is the mark `relogin` that
   took the place of exactly the renewed one, by a device that lost the race - no proof once the record was stored again
   after the renewed login, `cache.generation_ended`), the new tokens are merged into it (its other fields win)
   and the row is kept for the next try; otherwise a newer login or a logout won and the row goes. It goes as well when
   the provider kept the refresh token and the record was renewed again since (`outdated`). The mark alone
   proves nothing: a login stored in between may be the one that was refused, and its mark is no word about this
   renewal. A gone record drops the row, but only on proof (`_failed`): the row is the only copy of the
   rotated refresh token, and the hub answers a write `forbidden` and a read by ID `404` both for a record it does not
   hold and to a device that lost the owner's key. So after `forbidden` or `not_found` the owner's list decides
   (`subscriptions.held_at_hub`): a list without the record drops the row; a record it names (the device no longer
   measures the owner and did not write the stored version), a list that was not read, a transport error or a missing
   key keep it for the next tick, logged with the reason.
5. **`invalid_grant`.** A `400`/`401` whose JSON names `error: "invalid_grant"` means the login is dead: the record is
   written as its next version without `token` and `refresh_token`, with `relogin: "renewal_refused"` ("log in
   again"), but only while the current record still holds the refused refresh token and still is the same record. One
   that took its place is left as it is, also with the same refresh token: it keeps an access token that may still
   work, is read at the next tick and marked only for an answer of its own, which costs one more request at most. Any
   other answer, a malformed one or a network error is tried again after `RETRY_S`.
   The log line names the status, why the provider refused as one word of a closed set (`refusal_cause`, never the
   text of the answer) and whether an earlier request for the same login got no answer (`Renewer.unanswered`): `yes`
   means that the refused token may have been replaced by an answer that was lost. `no` proves nothing: the note is kept
   in memory, so a restart, another device or a new version of the record forgets it.
5a. **Refused or waiting** (`Renewer.waits`, `Outcome`), for both programs: after a `401` of the usage endpoint the
   login is renewed once. Only the provider's own refusal of that renewal (`REFUSALS`: `400`, `401`) or a `401` for the
   renewed login settles that the login is refused. It is read on in every round, and the next refusal renews it again
   only once the endpoint took a token of it, or `REFUSED_AGAIN_S` later: repeated refusals never use up one refresh
   token after the other. One whose access token ends before that is still renewed `RENEW_BEFORE_S` before its end. All
   of this belongs to one version of the record (`refusals`; `tried` and `denied` below): another login that takes its
   place gets its own renewal, and only after a `401` of its own: the record fetched for the renewal is renewed before
   its time only when it still is the refused version. When another login stands in its place by the end of the
   renewal, also one without a refresh token of its own, nothing is recorded of either and the new one is read next
   (`Outcome.REPLACED`). A renewal that failed for any other reason (a network error, a timeout, `429`, `5xx`, any
   other answer, a hub that is not reached) says nothing about the login: no need is reported, what was reported stays,
   only the monitoring counts the time (`need.Watch.waits`), and the reading is tried again soon (`EARLY_RETRY_S`),
   once per outage, then with every round; that the reading failed is told as after any other failure (`outcome`).

6. **Central measurement** (ADR-538 section 6, step P2; `central.renewals`): once the hub says the measurement runs
   centrally, a runner device no longer writes a pending row itself but hands it sealed to the central executor,
   which keeps it as its own pending row, writes it by step 4 and confirms it; the runner device deletes its row
   then.
7. **The primary record** (`Subscription.primary`; `subscription.SubscriptionPoller`, only towards a hub that takes
   the write, `subscriptions.primary_renewal`): the same steps on the owner record
   `/v1/device/credentials/{owner}/claude_subscription`, written with `renewal: true` (`cache.put_renewal`). Its
   pending row stands in `runner.credential_renewal` (one per owner and kind) and is not handed over, as the second
   program's primary one; the sessions of this device take the new version from the cache, so step 3a does not concern
   it. As its write names no ID, another record in its place shows in two ways: the hub refuses the write
   (`REPLACED`), or the record read after a `version_conflict` has another ID. Each asks the owner's list as in step 4;
   only when it no longer names the old record its row goes (one it names without the mark is step 8). The new record
   takes the place of the old one in the cache with its first read, whatever its version (`cache.fetch`), so it is
   measured and renewed; without a row that is the read of step 1, and for a login this device does not renew the next
   change notice or list of its owner (`subscriptions.sync_owner`). A row whose owner the hub no longer names this
   device for is written as well (`pending_primaries`), as the second program's.
8. **The primary record becomes a further one** when its owner chooses its use (ADR-1882), also while a renewal of it
   waits or is under way. Its write by the owner finds no such record then, and the list names the ID without the mark
   (`subscriptions.FURTHER`): the row moves to the table of the further records (`_further`) and is written by its ID
   at once, by step 4, over the login it was made of alone. Until it moved it counts as the pending renewal of that ID
   (`Renewer.pending_of`), so the replaced refresh token is not sent a second time. The second program's rows alike.
   Another primary record of the owner, also one at a lower version, takes the former one's place in the cache at the
   same time (`subscriptions.read_primary`), whether the moved row is written or waits.

The tokens exist in memory only for the moment of a request or a seal; the store holds ciphertext only. A guest never
gets the refresh token (`model.operator` hands out `token` alone).
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Coroutine, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import Enum
from typing import Any

import httpx
from psycopg.types.json import Jsonb

from agent_runner.credentials import cache, subscriptions
from agent_runner.credentials.cache import PUT_ATTEMPTS, CredentialUnavailable, RecordRefused
from agent_runner.credentials.subscriptions import Login, Subscription
from agent_runner.login.full_login import LOGIN_END, MAX_SCOPES, login_end
from agent_runner.model import gateways
from agent_runner.orgs.db import session as store_session
from agent_runner.quota import ahead, claims, reading, refusals
from agent_runner.quota.reader import ClientFactory, default_client
from agent_runner.sessions.records import time_text
from agent_runner.sync.http import HubRefusal, HubTransportError

KIND = "oauth_login"
REFUSALS = (400, 401)
"""The answers of a token endpoint that refuse the renewal itself (RFC 6749 section 5.2); any other failure passes."""
REFUSED_FOR = tuple(
    (cause, re.compile(rf"\b(?:{signs})\b"))
    for cause, signs in (
        ("expired", "expired"),
        ("revoked", "revoked|invalidated"),
        ("replaced", "reused|already used|already been used|rotated|replaced"),
        ("not_found", "not found|does not exist"),
    )
)
"""The words a refused renewal is logged with, each with the whole words an answer says for it (`refusal_cause`)."""
DENIES = re.compile(r"\b(?:not|non|no|never|neither|nor|without)\b|n['\u2019]t\b")
"""A word that may turn one of `REFUSED_FOR` into its opposite ("not expired")."""
UNKNOWN = "unknown"
"""The word for an answer that names none of `REFUSED_FOR`, or several of them at once."""


class Outcome(Enum):
    """What became of a login the usage endpoint refused (module docstring, step 5a)."""

    RENEWED = "renewed"
    """A new version was written: it is read next."""
    WAITS = "waits"
    """The renewal failed, and the provider did not refuse it: nothing is known of the login yet."""
    REPLACED = "replaced"
    """Another login took the place of the refused one meanwhile: nothing is said of it, and it is read next."""
    SETTLED = "settled"
    """The reading counts as it is."""


RENEW_BEFORE_S = 1800.0
"""Renew this long before the access token expires (sessions on other devices learn of it through the hint)."""
REFUSED_AGAIN_S = 86_400.0
"""How long after a renewal for a refusal the next refusal renews no login, unless the endpoint took a token since."""
RETRY_S = 60.0
EARLY_RETRY_S = (30.0, 60.0, 120.0, 240.0)
"""Seconds until the next try after each passing failure of an early reading (together less than the poll interval);
after the last one the record waits for its round."""
TIMEOUT_S = 30.0
TIMEOUT = httpx.Timeout(TIMEOUT_S, read=2 * TIMEOUT_S)
"""Of the request for a renewal, both programs: the answer gets twice the time of every other step (module docstring,
step 2), and not more, since the renewals of a round wait for each other. The claim of a renewal lasts longer
(`claims`)."""
MAX_EXPIRES_IN = 366 * 86400
DEFAULT_EXPIRES_IN = 3600
"""The lifetime assumed for an answer whose `expires_in` is out of form (renewed again after half of it)."""
SCOPE_RE = re.compile(r"^[a-z_:]{1,64}$")
TOKEN_RE = re.compile(r"^[!-~]{1,4096}$")
LOGIN_FIELDS = ("token", "refresh_token")
"""What a record must hold to be the renewed login (`_rebase`)."""
TOKEN_FIELDS = (*LOGIN_FIELDS, "expires_at", "scopes", LOGIN_END)
RELOGIN = "renewal_refused"
REPLACED = "request_invalid"
"""The hub's refusal of a primary record's write whose ID is not the stored one (`agent_hub.credentials.records`)."""
UNFILE_PRIMARY = "DELETE FROM runner.credential_renewal WHERE owner_id = %s AND kind = %s"
"""The pending row of the owner's primary record of a program goes."""


@dataclass(frozen=True)
class Pending:
    """A renewal not yet confirmed by the hub (a row of `runner.subscription_renewal`, of a `primary` record one of
    `runner.credential_renewal`)."""

    id: str
    owner: str
    base_version: int
    base_record: Mapping[str, Any]
    record: Mapping[str, Any]
    primary: bool = False


def renewable(body: Mapping[str, object]) -> bool:
    """A full login that holds both tokens."""
    return (
        body.get("kind") == KIND
        and isinstance(body.get("token"), str)
        and isinstance(body.get("refresh_token"), str)
        and isinstance(body.get("expires_at"), str)
    )


def expires(body: Mapping[str, object]) -> float | None:
    """The expiry of the access token (seconds), None when the body is no renewable login."""
    if not renewable(body):
        return None
    try:
        return datetime.fromisoformat(str(body["expires_at"])).timestamp()
    except ValueError:
        return None


def refusal_cause(answer: Mapping[str, Any]) -> str:
    """Why the provider refused a renewal, as one word of `REFUSED_FOR` or `UNKNOWN`, never as its own text. `error` is
    a code (RFC 6749 section 5.2) or an object that holds one; the first text that names exactly one cause counts. A
    text that denies anything beside what it names (`DENIES`) names none: the log never says the opposite of it."""
    error = answer.get("error")
    named = [error.get(name) for name in ("code", "type", "message")] if isinstance(error, Mapping) else [error]
    for text in (*named, answer.get("code"), answer.get("error_description")):
        words = text.lower().replace("_", " ") if isinstance(text, str) else ""
        found = [(cause, signs) for cause, signs in REFUSED_FOR if signs.search(words)]
        if len(found) == 1 and not DENIES.search(found[0][1].sub("", words)):
            return found[0][0]
    return UNKNOWN


def refusal_words(status: int, answer: Mapping[str, Any], *, unanswered: bool) -> str:
    """What the log says of an answer without a new login (module docstring, step 5), for both programs."""
    if status not in REFUSALS:
        return f"status={status}"
    return f"status={status} cause={refusal_cause(answer)} unanswered={'yes' if unanswered else 'no'}"


def was_sent(exc: httpx.HTTPError) -> bool:
    """The request may have reached the provider, which may have answered it with a new refresh token."""
    return not isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout))


def sent_before(notes: dict[str, Login], key: str, login: Login) -> bool:
    """An earlier request for this `login` got no answer (`Renewer.unanswered`); a note of a login that is not the
    record's any more is dropped."""
    if notes.get(key, login) != login:
        del notes[key]
    return key in notes


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.renewal {text}\n")
    context.log.flush()


async def pending(context: Any, record_id: str | None = None) -> list[Pending]:
    """The rows of not yet confirmed renewals (of one record), by ID."""
    query = "SELECT id::text, owner_id::text, base_version, base_record, record FROM runner.subscription_renewal"
    params: tuple[object, ...] = ()
    if record_id is not None:
        query, params = query + " WHERE id = %s", (record_id,)
    async with store_session(context.pool) as conn:
        rows = await (await conn.execute(query + " ORDER BY id", params)).fetchall()
    return [Pending(str(row[0]), str(row[1]), int(row[2]), row[3], row[4]) for row in rows]


FURTHER_TABLES = ("runner.subscription_renewal", "runner.program_renewal")
"""Where the rows of further records stand, by the kind of the record (`further_table`)."""


def further_table(record: Mapping[str, Any]) -> str:
    """The table that keeps the row of a further record of the kind `record` names."""
    first, second = FURTHER_TABLES
    return first if record["header"]["kind"] == subscriptions.KIND else second


async def waits(context: Any, record_id: str) -> bool:
    """A renewal of the further record, of any kind, is not confirmed yet."""
    queries = " UNION ALL ".join(f"SELECT 1 FROM {table} WHERE id = %s" for table in FURTHER_TABLES)
    async with store_session(context.pool) as conn:
        rows = await (await conn.execute(queries, (record_id,) * len(FURTHER_TABLES))).fetchall()
    return bool(rows)


async def pending_primary(context: Any, owner: str) -> Pending | None:
    """The not yet confirmed renewal of the owner's primary record."""
    return next(iter(await pending_primaries(context, owner)), None)


async def pending_primaries(context: Any, owner: str | None = None) -> list[Pending]:
    """The not yet confirmed renewals of the primary records of every owner (of one owner), the oldest first."""
    query = (
        "SELECT record->'header'->>'id', owner_id::text, base_version, base_record, record"
        " FROM runner.credential_renewal WHERE kind = %s"
    )
    params: tuple[object, ...] = (subscriptions.KIND,)
    if owner is not None:
        query, params = query + " AND owner_id = %s", (*params, owner)
    async with store_session(context.pool) as conn:
        rows = await (await conn.execute(query + " ORDER BY created_at, owner_id", params)).fetchall()
    return [Pending(str(row[0]), str(row[1]), int(row[2]), row[3], row[4], primary=True) for row in rows]


async def to_end[Found](context: Any, asking: Coroutine[Any, Any, Found]) -> Found:
    """Carry a request to the provider and the storing of its answer to their end, also when this task is cancelled
    meanwhile (the daemon stops): the provider may have replaced the refresh token already. The task stays cancelled
    whatever became of them; the stop itself waits for them only within its own time (`supervisor`)."""
    running = asyncio.ensure_future(asking)
    try:
        return await asyncio.shield(running)
    except asyncio.CancelledError:
        try:
            await running
        except Exception as exc:
            _line(context, f"renewal_failed_at_stop error={type(exc).__name__}")
        raise


async def noted(context: Any, record_id: str, version: int, now: float) -> None:
    """Mark `version` as the one a renewal after a `401` writes (`refusals`). A failure is logged alone: the login is
    stored, and it is written whether the mark is there or not."""
    try:
        await refusals.note_renewed(context, record_id, version, now)
    except Exception as exc:
        _line(context, f"renewal_not_noted id={record_id} error={type(exc).__name__}")


async def _unfile(conn: Any, owner: str) -> None:
    """The pending row of the owner's primary record goes."""
    await conn.execute(UNFILE_PRIMARY, (owner, subscriptions.KIND))


async def _keep(context: Any, item: Pending, *, instead_of: int | None = None, moved: bool = False) -> None:
    """Store the row, one of a further record in the table of its kind. `instead_of`: the version it was to write before
    it was merged into a newer one (`refusals`). `moved`: it stood as the one of the owner's primary record until now
    (`_further`)."""
    values = (item.base_version, Jsonb(dict(item.base_record)), Jsonb(dict(item.record)))
    async with store_session(context.pool) as conn, conn.transaction():
        if item.primary:
            await conn.execute(
                "INSERT INTO runner.credential_renewal (owner_id, kind, base_version, base_record, record)"
                " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (owner_id, kind) DO UPDATE SET base_version ="
                " EXCLUDED.base_version, base_record = EXCLUDED.base_record, record = EXCLUDED.record",
                (item.owner, item.record["header"]["kind"], *values),
            )
        else:
            await conn.execute(
                f"INSERT INTO {further_table(item.record)} (id, owner_id, base_version, base_record, record)"
                " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (id) DO UPDATE SET base_version = EXCLUDED.base_version,"
                " base_record = EXCLUDED.base_record, record = EXCLUDED.record",
                (item.id, item.owner, *values),
            )
        if moved:
            await _unfile(conn, item.owner)
        if instead_of is not None:
            await refusals.moved(conn, item.id, instead_of, item.base_version + 1)


async def _further(context: Any, item: Pending) -> Pending:
    """The row of a primary record that is a further one now, stored under its ID (module docstring, step 8)."""
    found = replace(item, primary=False)
    await _keep(context, found, moved=True)
    _line(context, f"pending_moved id={item.id}")
    return found


WATCHED = "renewal_watched"
WRITTEN = "written"


def watched(context: Any) -> dict[str, str | None]:
    """Record ID -> why its pending row went (None while it is there), kept only for the records a caller put in: a
    central executor reads how a renewal it took from a runner device ended (`central.renewals`, ADR-538 step P2)."""
    found = getattr(context, WATCHED, None)
    if isinstance(found, dict):
        return found
    made: dict[str, str | None] = {}
    setattr(context, WATCHED, made)
    return made


def went(context: Any, record_id: str, reason: str) -> None:
    """Note why the pending row of a further record went, while somebody watches it (`watched`): the first reason stays,
    since a later row of the record is a renewal of its own."""
    seen = watched(context)
    if record_id in seen and seen[record_id] is None:
        seen[record_id] = reason


async def _drop(context: Any, record_id: str, reason: str) -> None:
    async with store_session(context.pool) as conn:
        await conn.execute("DELETE FROM runner.subscription_renewal WHERE id = %s", (record_id,))
    went(context, record_id, reason)
    _line(context, f"pending_dropped id={record_id} reason={reason}")


async def _end(context: Any, item: Pending, reason: str, *, stands: int | None = None) -> None:
    """Delete the row. `stands`: the version at the hub that holds its login; without one the renewed version is not
    this renewal's any more (`refusals`), unless it was written as it is."""
    async with store_session(context.pool) as conn, conn.transaction():
        if stands is not None:
            await refusals.moved(conn, item.id, item.base_version + 1, stands)
        elif reason != WRITTEN:
            await refusals.dropped(conn, item.id, item.base_version + 1)
        if item.primary:
            await _unfile(conn, item.owner)
    if item.primary:
        _line(context, f"pending_dropped id={item.id} reason={reason}")
    else:
        await _drop(context, item.id, reason)


def _record(item: Pending, *, base: bool) -> Subscription:
    record = item.base_record if base else item.record
    version = item.base_version if base else item.base_version + 1
    return Subscription(item.id, item.owner, item.primary, version, record)


async def _current(context: Any, record_id: str, owner: str, *, primary: bool) -> Subscription | None:
    """The record at the hub now: by its ID, a primary one the owner's."""
    if not primary:
        return await subscriptions.fetch(context, record_id)
    record = await cache.fetch(context, owner, subscriptions.KIND)
    if record is None:
        return None
    header = record["header"]
    return Subscription(str(header["id"]), owner, True, int(header["version"]), record)


async def _write(context: Any, item: Subscription, body: Mapping[str, object], *, renewed: bool = False) -> int | None:
    """Write `body` as the version after `item` over exactly that record; None after a `version_conflict`. `renewed`:
    it holds the login the provider gave for the refresh token of `item` (`cache.send_expecting`), no mark."""
    owner, (version, sig), base = item.owner, item.state, item.record
    sealed = await subscriptions.seal(context, owner, item.id, item.state, body)
    if renewed:
        ahead.stored(context, (item.id, version + 1, cache.signature(sealed)))
    if not item.primary:
        return await subscriptions.put_sealed(
            context, owner, item.id, version, sealed, sig=sig, renewed=renewed, words=base
        )
    kind = str(base["header"]["kind"])
    return await cache.put_renewal(context, owner, kind, sealed, version, sig=sig, renewed=renewed, words=base)


async def _body(context: Any, found: Subscription) -> dict[str, Any]:
    async with subscriptions.opened(context, found) as body:
        return dict(body)


def _merge(current: Mapping[str, Any], new: Mapping[str, Any]) -> dict[str, Any]:
    merged = {name: value for name, value in current.items() if name != "relogin"}
    merged.update({name: new[name] for name in TOKEN_FIELDS if name in new})
    return merged


async def ended(context: Any, record: Mapping[str, Any]) -> bool:
    """The record was stored again after the login `record` was signed, for the renewals of both programs: a hub that
    serves that login once more would take the renewal, with a release its owner withdrew since."""
    async with store_session(context.pool) as conn:
        return await cache.generation_ended(conn, record)


async def flush(context: Any, item: Pending) -> bool:
    """Write the pending renewal (module docstring, step 4); True when no row remains."""
    for _attempt in range(PUT_ATTEMPTS):
        body: dict[str, Any] = {}
        try:
            body = await _body(context, _record(item, base=False))
            stored = None  # a base from before the record was stored again is never written over: rebased or kept
            if not await ended(context, item.base_record):
                stored = await _write(context, _record(item, base=True), body, renewed=True)
            if stored is not None:
                await _end(context, item, WRITTEN)
                _line(context, f"renewed id={item.id} version={stored}")
                return True
            rebased = await _rebase(context, item, body)
        except (CredentialUnavailable, HubTransportError, HubRefusal, RecordRefused) as exc:
            return await _failed(context, item, exc)
        finally:
            body.clear()
        if rebased is None:
            return True
        item = rebased
    _line(context, f"pending_kept id={item.id} error=version_conflict")
    return False


async def _failed(context: Any, item: Pending, exc: Exception) -> bool:
    """A write that failed: a record that is provably gone drops the row (True), one that is no primary record any more
    is written by its ID (step 8), anything else keeps the row (False; module docstring, step 4)."""
    detail, asks = "", False
    if isinstance(exc, CredentialUnavailable):
        detail = f" reason={exc.reason} code={exc.code}"
        asks = exc.code in subscriptions.NOT_HELD or (item.primary and exc.code == REPLACED)
    elif isinstance(exc, RecordRefused):
        detail = f" code={exc.code}"
    if asks:
        held = await subscriptions.held_at_hub(context, item.owner, item.id, primary=item.primary)
        if held == subscriptions.FURTHER:
            moved = await _further(context, item)
            await subscriptions.read_primary(context, item.owner, item.base_record)
            return await flush(context, moved)
        if held is None and (
            not item.primary or await subscriptions.read_primary(context, item.owner, item.base_record)
        ):
            await _end(context, item, "gone")
            return True
        detail += f" record={held or 'gone'}"
    _line(context, f"pending_kept id={item.id} error={type(exc).__name__}{detail}")
    return False


def follows(
    base: Mapping[str, Any], base_version: int, current: Mapping[str, Any], version: int, *, reset: bool = False
) -> bool:
    """`current`, the record at `version`, is still the login of `base`, the record at `base_version` a renewal was made
    of (module docstring, step 4), for the logins of both programs. Two proofs: it holds the same refresh token, or it
    is the mark `relogin` that directly replaced `base_version` - a device marks a version only while it holds the
    refused refresh token, and a mark that was edited stays one. Two records without a refresh token prove nothing: one
    of them may be a logout.

    `reset`: this device knows that the record was stored again after `base` was signed. Its versions count from anew
    then, so the mark is one of another login, whatever its version. The same refresh token still proves the login: it
    is the login itself, and the renewal is the only copy of the token that replaced it."""
    replaced = base.get("refresh_token")
    if replaced is not None and current.get("refresh_token") == replaced:
        return True
    if reset:
        return False
    return version == base_version + 1 and current.get("relogin") == RELOGIN and "refresh_token" not in current


def outdated(base: Mapping[str, Any], new: Mapping[str, Any], current: Mapping[str, Any]) -> bool:
    """`current`, the present record, holds a later renewal than `new`, the pending one of `base`, for the logins of
    both programs: the provider kept the refresh token, so `follows` alone would take the older access token for the
    next one. Every condition is needed, and without its proof the row is kept, which costs one renewal more at most:

    - it holds the refresh token of `new`: one the provider rotated has its only copy in the row;
    - its access token is not the one `new` replaced: that one ended with the renewal, whatever expiry it names;
    - it expires later than `new`: an equal expiry, or one that is missing or not readable on either side, proves
      nothing."""
    refresh = new.get("refresh_token")
    if refresh is None or current.get("refresh_token") != refresh or current.get("token") == base.get("token"):
        return False
    waiting, present = expires(new), expires(current)
    return waiting is not None and present is not None and present > waiting


async def _rebase(context: Any, item: Pending, body: Mapping[str, Any]) -> Pending | None:
    """After a `version_conflict`: the row merged into the current record (kept), or None (dropped): a newer login won,
    a later renewal of the same login did (`outdated`), or the record already holds the renewed login - an earlier write
    arrived, only its answer was lost. Only both tokens prove that: a provider may rotate the refresh token alone, and
    the row is the only copy of the new one."""
    current = await _current(context, item.id, item.owner, primary=item.primary)
    if current is None:
        raise CredentialUnavailable("refused", "not_found")  # no proof yet: `_failed` decides
    if item.primary and current.id != item.id:
        raise CredentialUnavailable("refused", REPLACED)  # `_failed` decides as well
    if current.owner != item.owner:
        await _end(context, item, "gone")
        return None
    if current.primary != item.primary:
        raise CredentialUnavailable("refused", "primary")  # never written by its ID: the row is kept
    base, now = await _body(context, _record(item, base=True)), await _body(context, current)
    try:
        if all(now.get(name) == body.get(name) for name in LOGIN_FIELDS):
            await _end(context, item, WRITTEN, stands=current.version)
            return None
        reset = await ended(context, item.base_record)
        if outdated(base, body, now) or not follows(base, item.base_version, now, current.version, reset=reset):
            await _end(context, item, "newer_login")
            return None
        merged = _merge(now, body)
        sealed = await subscriptions.seal(context, item.owner, item.id, current.state, merged)
        merged.clear()
        rebased = Pending(item.id, item.owner, current.version, current.record, sealed, primary=item.primary)
        await _keep(context, rebased, instead_of=item.base_version + 1)
        return rebased
    finally:
        base.clear()
        now.clear()


@dataclass
class Renewer:
    """The renewals of one device (module docstring)."""

    context: Any
    client: ClientFactory = default_client
    desired: Mapping[str, Any] | None = None
    """The desired state of the poller's round: how this device asks for a renewal (`claims.allowed`)."""
    retry_at: dict[str, float] = field(default_factory=dict)
    """Record ID -> when a failed renewal may be tried again."""
    tried: dict[str, Login] = field(default_factory=dict)
    """Record ID -> the login whose refresh token the failed renewal of `retry_at` used; without one its record was
    not read or written, which holds back every login of the record."""
    denied: dict[str, tuple[Login, float]] = field(default_factory=dict)
    """Record ID -> (the login, its `retry_at`) that an answer of `REFUSALS` set."""
    unanswered: dict[str, Login] = field(default_factory=dict)
    """Record ID -> the login a renewal was sent for that got no answer (module docstring, step 5)."""

    def _held(self, item: Subscription, now: float) -> bool:
        """A failed try holds the next one back, one at the token endpoint only for the login it was made for."""
        if now >= self.retry_at.get(item.id, float("-inf")):
            return False
        return self.tried.get(item.id, item.login) == item.login

    def _hold(self, record_id: str, now: float, login: Login | None = None) -> None:
        self.retry_at[record_id] = now + RETRY_S
        if login is None:
            self.tried.pop(record_id, None)
        else:
            self.tried[record_id] = login

    def waits(self, item: Subscription, now: float) -> bool:
        """The renewal of this version that just failed was not refused by the provider (module docstring, step 5a)."""
        until = self.retry_at.get(item.id, float("-inf"))
        return not (now < until and self.denied.get(item.id) == (item.login, until))

    async def pending_of(self, item: Subscription) -> Pending | None:
        """The not yet confirmed renewal of the record, also one made while it was the primary one (step 8)."""
        filed = await pending_primary(self.context, item.owner)
        if item.primary:
            return filed
        waiting = await pending(self.context, item.id)
        if waiting:
            return waiting[0]
        return filed if filed is not None and filed.id == item.id else None

    async def refused(self, item: Subscription, now: float) -> bool:
        """A `401` for this version settles that its login is refused (`refusals`). While a renewal of the record waits
        for its write, the version it is to write may be another login's, so nothing settles."""
        known = await refusals.known(self.context, item.id)
        return known.settles(item.version, now) and await self.pending_of(item) is None

    async def renew(self, item: Subscription, now: float, *, force: bool = False) -> bool:
        """Renew the record when its fresh version is still due (`force`: after a `401` for the version `item`, not for
        a newer one) (module docstring); True when a new version was written or the record was marked."""
        if self._held(item, now):
            return False
        waiting = await self.pending_of(item)
        if waiting is not None:
            return await self._flush(waiting, now)
        try:
            current = await _current(self.context, item.id, item.owner, primary=item.primary)
            if current is None or (current.id, current.primary) != (item.id, item.primary):
                return False
            body = await _body(self.context, current)
        except (CredentialUnavailable, RecordRefused, HubRefusal, HubTransportError) as exc:
            _line(self.context, f"renew_failed id={item.id} stage=record error={type(exc).__name__}")
            self._hold(item.id, now)
            return False
        try:
            expiry = expires(body)
            forced = force and current.login == item.login  # the `401` says nothing about a login that replaced it
            if expiry is None or not (forced or now >= expiry - RENEW_BEFORE_S):
                return False
            # only due: a new login is read first
            made = forced or ahead.takes(self.context, f"renewal:{current.id}")
            return made and await self._exchange(current, body, now, forced=forced)
        finally:
            body.clear()

    async def write(self, item: Pending, now: float) -> bool:
        """Write a pending renewal unless a failed try is too recent, also one that broke; True when no row remains."""
        if now < self.retry_at.get(item.id, float("-inf")):
            return False
        try:
            return await self._flush(item, now)
        except Exception:
            self._hold(item.id, now)
            raise

    async def _flush(self, item: Pending, now: float) -> bool:
        if await flush(self.context, item):
            self.retry_at.pop(item.id, None)
            return True
        self._hold(item.id, now)
        return False

    async def _exchange(self, current: Subscription, body: dict[str, Any], now: float, *, forced: bool) -> bool:
        try:
            version, sig = current.state
            seal = await cache.sealer(self.context, current.owner, current.kind, current.id, version=version, over=sig)
        except CredentialUnavailable as exc:
            _line(self.context, f"renew_failed id={current.id} stage=key reason={exc.reason}")
            self._hold(current.id, now)
            return False
        grant = await claims.allowed(
            self.context, self.desired, owner=current.owner, record_id=current.id, version=current.version
        )
        if grant is None:
            self._hold(current.id, now, current.login)  # a passing failure: nothing is known of the login
            return False
        request = {
            "grant_type": "refresh_token",
            "refresh_token": body["refresh_token"],
            "client_id": self.context.config.claude_oauth_client_id,
            "scope": " ".join(body.get("scopes") or []),
        }
        answer: dict[str, Any] = {}
        fields: dict[str, Any] = {}

        async def asked() -> tuple[int, Pending | None]:
            at = reading.current(self.context, now)  # what the answer counts from, not the start of the round
            async with self.client() as client:
                response = await client.post(self.context.config.claude_token_url, json=request, timeout=TIMEOUT)
                answer.update(_json(response))
                found = _fields(answer, at, ends=LOGIN_END in body) if response.status_code == 200 else None
                if found is None:
                    return response.status_code, None
                fields.update(found)
                renewed = _renewed(current, body, fields, seal)
                await _keep(self.context, renewed)  # store first: the row is the only copy of the new login
                return response.status_code, renewed

        try:
            before = sent_before(self.unanswered, current.id, current.login)
            status, item = await to_end(self.context, asked())
            if item is not None:
                self.unanswered.pop(current.id, None)
                _line(self.context, f"renewal_stored id={current.id} base={current.version}")
                if forced:
                    await noted(self.context, current.id, current.version + 1, now)
                if not current.primary:
                    await self._hand_over(current, fields["token"], fields["expires_at"])
                return await self._flush(item, now)
            words = refusal_words(status, answer, unanswered=before)
            if status in REFUSALS and answer.get("error") == "invalid_grant":
                _line(self.context, f"renew_refused id={current.id} {words}")
                marked = await self._refused(current, body["refresh_token"], now)
                # a mark that was not written leaves the refusal to the next device
                await self._give_back(current, grant)
                return marked
            _line(self.context, f"renew_failed id={current.id} {words}")
            self._hold(current.id, now, current.login)
            await self._give_back(current, grant)
            if status in REFUSALS:
                self.denied[current.id] = (current.login, self.retry_at[current.id])
            return False
        except httpx.HTTPError as exc:
            self._no_answer(current, exc, now)
            await self._give_back(current, grant)
            return False
        finally:
            request.clear()
            answer.clear()
            fields.clear()

    def _no_answer(self, current: Subscription, exc: httpx.HTTPError, now: float) -> None:
        """Log and hold a renewal that ended without an answer, and note one the provider may have received."""
        _line(self.context, f"renew_failed id={current.id} error={type(exc).__name__}")
        if was_sent(exc):
            self.unanswered[current.id] = current.login
        self._hold(current.id, now, current.login)

    async def _give_back(self, current: Subscription, grant: claims.Grant) -> None:
        owner, version = current.owner, current.version
        await claims.give_back(self.context, grant, owner=owner, record_id=current.id, version=version)

    async def _hand_over(self, current: Subscription, token: str, expires_at: str | None = None) -> None:
        """The new token to this device's sessions on the record first (module docstring, step 3a), with its end
        (`expires_at`), so the pool hands out no token within its margin (`model.operator.renewed`); a failure only
        logs: the pool takes the record once the hub has it."""
        try:
            version = current.version + 1
            await gateways.hand_over(self.context, current.id, version, token, expires_at, replaced=current.record)
        except Exception as exc:
            _line(self.context, f"hand_over_failed id={current.id} error={type(exc).__name__}")

    async def _refused(self, current: Subscription, refused: str, now: float) -> bool:
        """Mark the record "log in again" while it still holds the refused refresh token (module docstring, step 5)."""
        for _attempt in range(PUT_ATTEMPTS):
            body: dict[str, Any] = {}
            try:
                body = await _body(self.context, current)
                if body.get("refresh_token") != refused:
                    return False
                marked = {name: value for name, value in body.items() if name not in ("token", "refresh_token")}
                marked["relogin"] = RELOGIN
                try:
                    stored = None  # never over a login from before the record was stored again: read once more
                    if not await ended(self.context, current.record):
                        stored = await _write(self.context, current, marked)
                except CredentialUnavailable as exc:
                    if not (current.primary and exc.code == REPLACED):
                        raise
                    stored = None  # another record in its place: the read below caches it
                finally:
                    marked.clear()
                if stored is not None:
                    _line(self.context, f"relogin id={current.id} version={stored}")
                    return True
                found = await _current(self.context, current.id, current.owner, primary=current.primary)
            except (CredentialUnavailable, RecordRefused, HubTransportError, HubRefusal) as exc:
                _line(self.context, f"relogin_failed id={current.id} error={type(exc).__name__}")
                self._hold(current.id, now)
                return False
            finally:
                body.clear()
            if found is None or found.id != current.id:  # another record in its place gets its own answer
                return False
            current = found
        return False


def _json(response: httpx.Response) -> dict[str, Any]:
    try:
        found = response.json()
    except ValueError:
        return {}
    return dict(found) if isinstance(found, dict) else {}


def _renewed(current: Subscription, body: Mapping[str, Any], fields: Mapping[str, Any], seal: cache.Seal) -> Pending:
    """The row of a renewal: the body with the new `fields`, sealed; an answer without a refresh token keeps the one of
    `body`, which `_merge` takes over."""
    new = _merge(body, fields)
    try:
        sealed = seal(new)
    finally:
        new.clear()
    return Pending(current.id, current.owner, current.version, current.record, sealed, primary=current.primary)


def _fields(answer: Mapping[str, Any], now: float, *, ends: bool = False) -> dict[str, Any] | None:
    """The token fields of a `200` answer, None without a usable access or refresh token. The provider has rotated the
    refresh token by then, so secondary fields never discard the answer: an `expires_in` out of form counts as
    `DEFAULT_EXPIRES_IN`, scopes out of form are left out. More than a login may name (`login.full_login.MAX_SCOPES`,
    the contract's limit) are out of form as a whole, as at the login: a cut list could miss a scope the login needs.
    Without scopes the record keeps its own, and so it does without an end of the login (`ends`: it has one)."""
    token, refresh, expires_in = answer.get("access_token"), answer.get("refresh_token"), answer.get("expires_in")
    if not isinstance(token, str) or not TOKEN_RE.fullmatch(token):
        return None
    if refresh is not None and not (isinstance(refresh, str) and TOKEN_RE.fullmatch(refresh)):
        return None
    lifetime = expires_in if isinstance(expires_in, (int, float)) and not isinstance(expires_in, bool) else 0
    if not 0 < lifetime <= MAX_EXPIRES_IN:
        lifetime = DEFAULT_EXPIRES_IN
    found: dict[str, Any] = {"token": token, "expires_at": time_text(now + lifetime)}
    if refresh is not None:
        found["refresh_token"] = refresh
    scope = answer.get("scope")
    items = scope.split() if isinstance(scope, str) else []
    scopes = sorted({item for item in items if SCOPE_RE.fullmatch(item)})
    if scopes and len(items) <= MAX_SCOPES:
        found["scopes"] = scopes
    return found | told_end(answer, now, known=ends)


def told_end(answer: Mapping[str, Any], now: float, *, known: bool) -> dict[str, str]:
    """`login_ends_at` of a `200` answer of either provider, nothing when it does not tell it (module docstring,
    step 3); `known`: the record holds an end already."""
    end = login_end(answer.get("refresh_token_expires_in"), now, lasts=True, known=known)
    return {} if end is None else {LOGIN_END: end}
