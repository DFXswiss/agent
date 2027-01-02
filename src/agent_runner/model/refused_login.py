"""A subscription login the provider refused is read again from the hub at once (HOT-26; ADR-092 section 5;
05-runner.md section 10.7).

The device that renews a subscription gets a new access token, and the provider revokes the former one at that moment.
Every other device learns of the new record by the hint `credentials` or the next reconcile, which may come minutes
later; until then its copy still holds the revoked token, and every session on it is refused. So a refusal is itself
the sign that the copy may be old: the record is read from the hub before it is used on, whoever renewed it.

**Nothing is decided here about the access.** The hub's order stays, the same record is read, and its present version
goes to the sessions whose gateway holds another one (`model.gateways.refresh`, which carries out the order of each).

- `observe(env, session_id, body, at, record)`: one `usage` record of a request the subscription `record` served
  (`model.served.of_request`), of a main session or a subagent, for every kind of subscription alike. An answer `401` or
  `403` of the provider notes the version the gateway held then (`Refused`); an answer of the gateway itself, a model
  the plan does not cover and a version that is not known note nothing. The work runs in a task of its own, one per
  record, never inside the journal's transaction.
- The task gives the device's copy to the sessions that hold another version of the record. While that copy is not newer
  than the refused version, the record is read from the hub: at once, then again at most every
  `operator.FETCH_RETRY_S`. It ends when the copy is newer, when this device holds no copy any more, or
  `revocation.WAIT_S` after the last refusal, which is as long as a refused session waits for a valid access.

A request that was sent before a renewal and is handled after it may note the new version as refused (only a pool entry
keeps since when a gateway holds its version). That costs a few reads which bring nothing, within the same limits.

The notes live in the daemon's memory and hold record IDs, versions and times, never a token. `end(context)` ends the
tasks with the daemon task `model_fallback`; `settle(context)` waits for them (tests).
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from agent_runner.credentials import cache, subscriptions
from agent_runner.model import access, gateways, operator, orders, revocation, served
from agent_runner.orgs.db import session as store_session
from agent_runner.sessions.service import SessionService

ATTRIBUTE = "model_refused_logins"
REFUSED = frozenset({401, 403})
"""The answers of the provider that refuse the login itself."""
HELD_SQL = (
    "SELECT owner_id::text, kind, version, true AS own FROM runner.credential_cache WHERE record->'header'->>'id' = %s"
    " UNION ALL SELECT owner_id::text, record->'header'->>'kind', version, false FROM runner.subscription_cache"
    " WHERE id = %s ORDER BY own DESC LIMIT 1"
)
"""The device's copy of a record: the one under its owner, else the one by its ID."""


@dataclass(frozen=True)
class Refused:
    version: int
    """The version of the record the gateway held when the provider refused it."""
    at: float
    """The daemon's clock at the last refusal of this version."""


@dataclass(frozen=True)
class Copy:
    """What this device holds of a record. `own`: under its owner, as the owner's primary record."""

    owner: str
    kind: str
    version: int
    own: bool


@dataclass
class Logins:
    """Per daemon, by record ID: the refused versions, when the hub was last asked, and the running tasks."""

    refused: dict[str, Refused] = field(default_factory=dict)
    asked: dict[str, float] = field(default_factory=dict)
    tasks: dict[str, asyncio.Task[None]] = field(default_factory=dict)


def logins(context: Any) -> Logins:
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, Logins):
        return found
    created = Logins()
    setattr(context, ATTRIBUTE, created)
    return created


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.model {text}\n")
    context.log.flush()


def _version(stamp: access.Stamp) -> int | None:
    """The record version a provisioning was built from."""
    return stamp.version if stamp.operator is None else stamp.operator[1][2]


def _refused_version(env: Any, session_id: str, record: str, at: str) -> int | None:
    """The version of `record` the session's gateway held at the time `at` of its `usage` record; None when it is not
    known. Only a pool entry keeps since when it is held (`orders.version_at`); for a login provisioned directly it is
    the version the gateway holds now."""
    held = orders.memory(env.context).versions.get(session_id)
    if held is not None and held.entry == operator.SHARED_PREFIX + record:
        try:
            when = datetime.fromisoformat(at).timestamp()
        except ValueError:
            when = env.wall()
        return orders.version_at(env.context, session_id, when)
    stamp = access.provisions(env.context).stamps.get(session_id)
    if stamp is None or stamp.operator is not None or served.record_of(stamp) != record:
        return None
    return stamp.version


def observe(env: Any, session_id: str, body: Mapping[str, Any], at: str, record: str | None) -> None:
    """One `usage` record of a session, answered at `at` and served by the subscription `record` (module docstring)."""
    context, status = env.context, body.get("status")
    if context is None or record is None or gateways.running_service(context) is None:
        return
    if isinstance(status, bool) or not isinstance(status, int) or status not in REFUSED:
        return
    if body.get(orders.GATEWAY_REFUSAL) is True or body.get("refusal") == orders.MODEL_NOT_IN_PLAN:
        return
    version = _refused_version(env, session_id, record, at)
    found = logins(context)
    noted = found.refused.get(record)
    if version is None or (noted is not None and noted.version > version):
        return
    found.refused[record] = Refused(version, context.host.clock())
    running = found.tasks.get(record)
    if running is None or running.done():
        _start(context, record)


def _start(context: Any, record: str) -> None:
    found = logins(context)
    task: asyncio.Task[None] = asyncio.ensure_future(_follow(context, record))
    found.tasks[record] = task

    def done(finished: asyncio.Task[None]) -> None:
        if found.tasks.get(record) is finished:
            del found.tasks[record]
        if not finished.cancelled() and finished.exception() is not None:
            _line(context, f"login_follow_failed id={record} error={type(finished.exception()).__name__}")

    task.add_done_callback(done)


async def end(context: Any) -> None:
    """Cancel the running tasks and wait for them."""
    running = logins(context).tasks
    while running:
        tasks = list(running.values())
        for task in tasks:
            task.cancel()
        await asyncio.wait(tasks)


async def settle(context: Any) -> None:
    """Wait until no task runs."""
    running = logins(context).tasks
    while running:
        await asyncio.gather(*list(running.values()), return_exceptions=True)


async def _held(context: Any, record: str) -> Copy | None:
    async with store_session(context.pool) as conn:
        row = await (await conn.execute(HELD_SQL, (record, record))).fetchone()
    return None if row is None else Copy(str(row[0]), str(row[1]), int(row[2]), bool(row[3]))


async def _follow(context: Any, record: str) -> None:
    """The task of one refused record (module docstring)."""
    found, clock = logins(context), context.host.clock
    while True:
        refused, service = found.refused.get(record), gateways.running_service(context)
        if refused is None or service is None or clock() - refused.at >= revocation.WAIT_S:
            break
        held = await _held(context, record)
        if held is None:
            break
        await _provision(service, record, held.version)
        if held.version > refused.version:
            if found.refused.get(record) is refused:  # else it was refused again meanwhile
                del found.refused[record]
            continue
        wait = found.asked.get(record, float("-inf")) + operator.FETCH_RETRY_S - clock()
        if wait > 0:
            await context.host.sleep(wait)
            continue
        found.asked[record] = clock()
        await _read(context, record, held, refused.version)
    found.refused.pop(record, None)


async def _read(context: Any, record: str, held: Copy, refused: int) -> None:
    """Read the record from the hub into the cache that holds it. A read that brings nothing leaves the copy as it is;
    a record the hub holds no more is purged by the read, whose listeners withdraw it from the sessions."""
    _line(context, f"login_read_again id={record} refused_version={refused}")
    try:
        if held.own:
            await cache.fetch(context, held.owner, held.kind)
        else:
            await subscriptions.fetch(context, record, held.kind)
    except Exception as exc:
        _line(context, f"login_read_failed id={record} error={type(exc).__name__}")


async def _provision(service: SessionService, record: str, version: int) -> None:
    """Renew every running session whose gateway holds another version of `record` than `version`. One that fails is
    logged and left to the regular renewals, and the next one still gets its login."""
    env = service.env
    stamps = access.provisions(env.context).stamps
    for session in await gateways.live_sessions(env, set(service.tasks), gateways.RENEWED):
        stamp = stamps.get(session.id)
        if stamp is None or served.record_of(stamp) != record or _version(stamp) == version:
            continue
        try:
            await gateways.refresh(env, session)
        except Exception as exc:
            _line(env.context, f"login_refresh_failed session_id={session.id} error={type(exc).__name__}")
