"""The steps of the course of "net free" (migration 20261224090005_subscription_step; slice 1 of 3: written, not read)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

Connection = psycopg.Connection[Any]
STEPS = (300, 1800, 7200, 21600)
KEPT = {300: 290, 1800: 338, 7200: 362, 21600: 362}
BATCH = 100


@dataclass(frozen=True)
class Pruned:
    removed: int
    credential: UUID | None
    device: UUID | None


def write_record(
    connection: Connection,
    credential: UUID,
    owner: UUID,
    at: datetime,
    values: tuple[dict[str, Any], dict[str, Any], dict[str, Any]],
) -> None:
    return None


def write_file(connection: Connection, device: UUID, label: str, at: datetime, entry: dict[str, Any]) -> None:
    return None


def put_record(connection: Connection, credential: UUID, owner: UUID, rows: list[tuple[Any, ...]]) -> None:
    return None


def prune(
    connection: Connection, now: datetime, credential: UUID | None, device: UUID | None, *, batch: int = BATCH
) -> Pruned:
    return Pruned(0, None, None)
