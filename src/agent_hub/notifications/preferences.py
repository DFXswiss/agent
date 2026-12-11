"""A person's notification preferences per kind of work management (ADR-906 section 9, rule E-50; work package
WM-16a): stored centrally in `hub.user_settings.work_notifications`, read and written with the person's settings
(`GET /v1/me`, `PUT /v1/me/settings`, `agent_hub.me.routes`).

The stored value is a JSON object from a preference key to a boolean. The keys are those of the registered kinds
(`agent_hub.notifications.kinds`) whose feature is on in the hub's environment; a key the person never set counts as
true, so a kind a later package registers notifies until the person switches it off. A key the object holds beyond
the registered ones (stored while another release or feature was on) stays stored and is neither answered nor
applied.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.errors import HubError
from agent_hub.features import Switches
from agent_hub.notifications import kinds

Connection = psycopg.Connection[Any]
FIELD = "work_notifications"
POINTER = f"/{FIELD}"


def keys(switches: Switches) -> list[str]:
    """The preference keys of the registered kinds whose feature is on here, sorted."""
    return sorted({entry.preference for entry in kinds.registered().values() if switches.enabled(entry.feature)})


def answered(stored: Mapping[str, Any] | None, switches: Switches) -> dict[str, bool] | None:
    """`work_notifications` of the settings an answer carries: every key of `keys` with its switch (true unless the
    person switched it off); None while no key exists (every feature with a kind is off: the answer has no field)."""
    known = keys(switches)
    if not known:
        return None
    return {key: (stored or {}).get(key) is not False for key in known}


def check(requested: Mapping[str, bool], switches: Switches) -> None:
    """A request's `work_notifications`: at least one key, each a key of `keys` (`400 request_invalid` at the field
    otherwise - also while the feature is off, when no key exists; an unknown key is request text and is never
    repeated)."""
    if not requested or not set(requested) <= set(keys(switches)):
        raise HubError("request_invalid", detail={"pointers": [POINTER]})


def store(connection: Connection, user: UUID, requested: Mapping[str, bool]) -> dict[str, bool]:
    """Set the requested keys on the person's settings row (the caller wrote the row in this transaction) and leave
    the others as they are; the keys whose stored value changed, with their new value (for the audit row)."""
    before = connection.execute(
        f"SELECT {FIELD} FROM hub.user_settings WHERE user_id = %s FOR UPDATE", (user,)
    ).fetchall()[0][0]
    changed = {key: value for key, value in requested.items() if (before.get(key) is not False) != value}
    if changed:
        connection.execute(
            f"UPDATE hub.user_settings SET {FIELD} = {FIELD} || %s WHERE user_id = %s", (Jsonb(dict(requested)), user)
        )
    return changed


def switched_off(connection: Connection, users: Collection[UUID], key: str) -> set[UUID]:
    """Those of `users` who switched the preference `key` off."""
    rows = connection.execute(
        f"SELECT user_id FROM hub.user_settings WHERE user_id = ANY(%s) AND {FIELD} -> %s = 'false'::jsonb",
        (list(users), key),
    ).fetchall()
    return {row[0] for row in rows}
