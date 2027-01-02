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
from dataclasses import dataclass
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
CHANGED = "notifications.preferences"
"""The signal (`user_id`) that a person's preferences changed, sent after the commit."""


_state = {"taken": True}


def keys(switches: Switches) -> list[str]:
    """The preference keys of the registered kinds whose feature is on here, sorted."""
    return sorted({entry.preference for entry in kinds.registered().values() if switches.enabled(entry.feature)})


def configure(switches: Switches) -> None:
    """Whether a request body may carry `work_notifications` in this hub (`taken`): only while a preference key exists
    here. The app sets it when it is built (`agent_hub.app.create_app`), as it sets the event kinds it takes."""
    _state["taken"] = bool(keys(switches))


def taken() -> bool:
    """While no preference key exists here (the feature is off), `work_notifications` is no field of a request body
    (`agent_hub.me.routes.Settings`): it is refused like a field the hub does not take, byte for byte."""
    return _state["taken"]


def answered(stored: Mapping[str, Any] | None, switches: Switches) -> dict[str, bool]:
    """`work_notifications` of the settings an answer carries: every key of `keys` with its switch (true unless the
    person switched it off; `stored` None: a person without a settings row)."""
    return {key: (stored or {}).get(key) is not False for key in keys(switches)}


def check(requested: Mapping[str, bool], switches: Switches) -> None:
    """A request's `work_notifications`: at least one key, each a key of `keys` (`400 request_invalid` at the field
    otherwise; an unknown key is request text and is never repeated). While the feature is off the body never carries
    the field (`taken`)."""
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


def answer(connection: Connection, user: UUID, switches: Switches) -> dict[str, Any]:
    """What an answer adds to the person's settings: `{work_notifications: …}` (`answered`), read from the person's
    row by the column's name; empty, and without a read, while no key exists (the feature is off)."""
    if not keys(switches):
        return {}
    found = connection.execute(f"SELECT {FIELD} FROM hub.user_settings WHERE user_id = %s", (user,)).fetchone()
    return {FIELD: answered(None if found is None else found[0], switches)}


@dataclass(frozen=True)
class Put:
    """What a write of the settings did to the preferences: the part of its answer and of its audit detail."""

    answer: dict[str, Any]
    audit: dict[str, bool]


def put(connection: Connection, user: UUID, requested: Mapping[str, bool] | None, switches: Switches) -> Put:
    """Inside `PUT /v1/me/settings`, after the person's row was written: store the requested keys (None: none,
    every preference stays) and answer `Put` - the audit detail names each changed key as `notify_<key>`."""
    changed = {} if requested is None else store(connection, user, requested)
    return Put(answer(connection, user, switches), {f"notify_{key}": value for key, value in changed.items()})


def switched_off(connection: Connection, users: Collection[UUID], key: str) -> set[UUID]:
    """Those of `users` who switched the preference `key` off."""
    rows = connection.execute(
        f"SELECT user_id FROM hub.user_settings WHERE user_id = ANY(%s) AND {FIELD} -> %s = 'false'::jsonb",
        (list(users), key),
    ).fetchall()
    return {row[0] for row in rows}
