"""Gives subscription records of a test the outcome of a measurement (ADR-1892 section 6d): the hub lists a record only
with one, and a test that seeds a record in the database has no device that measures it."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from tests.platform.hub.seeding import seeding
from tests.platform.kind_cases import KINDS

FAILED = (
    "INSERT INTO hub.subscription_failure (credential_id, owner_id, cause, failed_at)"
    " SELECT id, owner_id, 'no_device', '2020-01-01Z'::timestamptz FROM hub.credential"
    f" WHERE id = %s AND kind = ANY ('{{{','.join(KINDS)}}}') ON CONFLICT DO NOTHING"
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
    """`all_measured` for every record of `hub`, stored through its API or by a test that committed it: outside the
    hub's pool, whose statements the guard times (`tests.platform.hub.seeding`) - this one reads every record."""
    with seeding(hub.pool) as connection:
        all_measured(connection.execute)
