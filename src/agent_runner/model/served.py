"""Which subscription record served a session's requests (ADR-103 section 1; 05-runner.md section 10.4).

The `usage` handler (`model.usage`) adds `subscription_id` to its item towards a hub whose device state has
`subscriptions.api >= 2` (`api`), so the hub can show who used how much of which subscription. Metadata only: the
record ID, never a token or a name.

`subscription(conn, session)`:

- a session whose access is not `subscription` -> None;
- a session of a further program's family (`runner.session.agent_program`: its own record or its organization's
  subscription of the family, ADR-1882) -> the record the last order that was carried out names or was opened from
  (`runner.session.served_record`, `keep`), None before the first one;
- bound to an entry of the operator's pool (`runner.operator_binding`): a shared subscription `sub-<record ID>` -> that
  record ID; a token file of the operator -> None (a file is no record);
- not bound, but the last resolution of the session chose the pool (`runner.session.model_label` `operator`): the
  entry its access key names (`model_key` `operator:<entry>`, kept by every resolution and every move to another entry,
  `model.access`, `model.operator.bind`) - `sub-<record ID>` -> that record ID, a token file -> None; the relay form
  keeps no access key, there `served_record` names the record. The renewal drops the binding of every session that is
  not live (`model.operator.prune`: suspended, stopped, failed), while the journal can still hand over requests of the
  session; before 2026-12-04 such requests named no subscription (only `runner.operator_origin` was left), so the hub
  kept no row of them (ADR-103 section 5, root cause);
- not bound, the last resolution chose the owner's own subscription (`subscription`) -> the owner's record (below); any
  other label -> None;
- without a label (a session resolved before `model_label` existed): once provisioned from the pool
  (`runner.operator_origin`) -> None (its late usage must not be taken for the owner's own), else the owner's record;
- the owner's own subscription: the ID of the cached primary `claude_subscription` record of the session's owner
  (`runner.credential_cache`, the header's `id`), None when none is cached.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from psycopg import AsyncConnection

from agent_runner.model import limits, provision
from agent_runner.model.operator import SHARED_PREFIX
from agent_runner.model.orders import OWN, Order
from agent_runner.orgs.db import session as store_session
from agent_runner.sessions.records import LocalSession

API = 2
KIND = "claude_subscription"
OWN_LABEL = "subscription"
POOL_LABEL = "operator"
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")


def api(desired: Mapping[str, Any] | None) -> bool:
    """The hub announces `subscriptions.api >= 2` in its device state."""
    found = None if desired is None else desired.get("subscriptions")
    version = found.get("api") if isinstance(found, Mapping) else None
    return isinstance(version, int) and not isinstance(version, bool) and version >= API


def _record_id(value: object) -> str | None:
    return value if isinstance(value, str) and _UUID_RE.fullmatch(value) else None


def _shared(name: str) -> str | None:
    """The record ID of a pool entry `sub-<record ID>`, None for a token file."""
    return _record_id(name[len(SHARED_PREFIX) :]) if name.startswith(SHARED_PREFIX) else None


def _pooled(key: object) -> str | None:
    """The record ID of the pool entry an access key `operator:<entry>` names, None for a token file or another key."""
    return _shared(key[len(limits.OPERATOR) :]) if isinstance(key, str) and key.startswith(limits.OPERATOR) else None


async def _own_access(conn: AsyncConnection[Any], session: LocalSession, label: object) -> bool:
    """The session runs on its owner's own subscription: the last resolution chose it, or - without a stored label -
    the session was never provisioned from the pool (module docstring)."""
    if label is not None:
        return label == OWN_LABEL
    cursor = await conn.execute("SELECT 1 FROM runner.operator_origin WHERE session_id = %s", (session.id,))
    return await cursor.fetchone() is None


async def _own_record(conn: AsyncConnection[Any], owner: str | None, kind: str = KIND) -> str | None:
    """The ID of the cached own subscription record of `owner` of `kind`, None when none is cached."""
    if owner is None:
        return None
    cursor = await conn.execute(
        "SELECT record FROM runner.credential_cache WHERE owner_id = %s AND kind = %s", (owner, kind)
    )
    cached = await cursor.fetchone()
    record = cached[0] if cached is not None else None
    header = record.get("header") if isinstance(record, Mapping) else None
    return _record_id(header.get("id")) if isinstance(header, Mapping) else None


async def keep(env: Any, session_id: str, owner: str, order: Order, stamp: Any, *, program: str | None) -> None:
    """Keep the subscription record the carried out `order` runs the session on (`runner.session.served_record`): the
    one the order names, else the one its provisioning was opened from (`access.Stamp.record`, `opened`), else - the
    owner's own subscription in the relay form, where this device opens nothing - the owner's cached record of the
    program's family; None for a token file and every access that is no subscription. Written with every order that is
    carried out, so a session that moves names the record it runs on now, also after a restart of the daemon."""
    async with store_session(env.context.pool) as conn:
        record = None
        if stamp.access == "subscription":
            record = order.subscription_id or stamp.record or stamp.opened
            kind = provision.CREDENTIAL_KINDS.get(provision.family_of(program) or "", {}).get("subscription")
            if record is None and order.source == OWN and kind is not None:
                record = await _own_record(conn, owner, kind)
        await conn.execute(
            "UPDATE runner.session SET served_record = %s WHERE id = %s AND served_record IS DISTINCT FROM %s",
            (record, session_id, record),
        )


async def measured_key(env: Any, conn: AsyncConnection[Any], session: LocalSession, bound: str | None) -> str | None:
    """The access key under which the quota of the session's access is read after a `429` (`quota.after_limit`): the one
    of `limits.access_key`, but for a subscription of a further program the record that serves the session
    (`operator:sub-<record ID>`, `subscription`), never the owner's first-program subscription; None while no record is
    known."""
    if session.model_access == OWN_LABEL and bound is None:
        cursor = await conn.execute("SELECT agent_program FROM runner.session WHERE id = %s", (session.id,))
        program = (await cursor.fetchone() or (None,))[0]
        if program is not None and provision.family_of(program) != provision.CLAUDE:
            record = await subscription(conn, session)
            return None if record is None else limits.operator_key(SHARED_PREFIX + record)
    return limits.access_key(env, session, bound)


async def subscription(conn: AsyncConnection[Any], session: LocalSession) -> str | None:
    """The record ID of the subscription that serves `session` (module docstring), else None."""
    if session.model_access != "subscription":
        return None
    cursor = await conn.execute("SELECT file_name FROM runner.operator_binding WHERE session_id = %s", (session.id,))
    bound = await cursor.fetchone()
    if bound is not None:
        return _shared(str(bound[0]))
    cursor = await conn.execute(
        "SELECT model_label, model_key, agent_program, served_record FROM runner.session WHERE id = %s", (session.id,)
    )
    label, key, program, kept = await cursor.fetchone() or (None, None, None, None)
    if program is not None and provision.family_of(program) != provision.CLAUDE:
        return _record_id(kept)
    if label == POOL_LABEL:
        return _pooled(key) if key is not None else _record_id(kept)
    return await _own_record(conn, session.owner_id) if await _own_access(conn, session, label) else None
