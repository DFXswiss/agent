"""Gives subscription records of a test the outcome of a measurement (ADR-1892 section 6d): the hub lists a record only
with one, and a test that seeds a record in the database has no device that measures it."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

FAILED = (
    "INSERT INTO hub.subscription_failure (credential_id, owner_id, cause, failed_at)"
    " SELECT id, owner_id, 'no_device', '2020-01-01Z'::timestamptz FROM hub.credential"
    " WHERE id = %s AND kind IN ('claude_subscription', 'openai_subscription') ON CONFLICT DO NOTHING"
)
ALL_FAILED = FAILED.replace("id = %s AND ", "")


def measured(execute: Callable[..., Any], *records: str) -> None:
    """The records have an outcome that names no figure: a failure older than every reading a test reports, also one
    from before its record was stored, so any reading ends it."""
    for record in records:
        execute(FAILED, record)


def all_measured(execute: Callable[[str], Any]) -> None:
    """Every subscription record stored so far has an outcome (`measured`); for a helper that seeds records."""
    execute(ALL_FAILED)


def seen(hub: Any) -> None:
    """`all_measured` for records a client stored through the API of `hub`."""
    with hub.pool.connection() as connection:
        all_measured(connection.execute)
