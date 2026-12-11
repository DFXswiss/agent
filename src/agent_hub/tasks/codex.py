"""Where a Codex task of a person can start now (ADR-431; KONZEPT E-58: the hub decides it once).

`ready(connection, wg_id, now, online_seconds, owner=..., catalog=..., pin=...)` names the devices of the workgroup a
new Codex task of `owner` can be placed on: the scheduler's candidates for the owner (`load.inputs`, with the
placement `pin` of the request) that are online, hold the workgroup's keys and announced `agent.codex-app-server` -
none while the hub's model catalog has no enabled OpenAI route (`ModelCatalog.openai_default`), because such a task
would get no model access. `POST /v1/tasks` refuses a Codex task with `409 peer_outdated` when the list is empty
(`agent_hub.tasks.service`), and `GET /v1/workgroups/{wg}` serves the list without a pin as `codex`, which the web
composer shows the agent choice from; the client computes none of it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.config import ModelCatalog
from agent_hub.device.features import CODEX_APP_SERVER
from agent_hub.scheduler import load

Connection = psycopg.Connection[Any]


def ready(
    connection: Connection,
    wg_id: UUID | str,
    now: datetime,
    online_seconds: int,
    *,
    owner: UUID | str,
    catalog: ModelCatalog,
    pin: load.Pin | None = None,
) -> list[str]:
    """The devices a new Codex task of `owner` can start on now (module docstring), in the scheduler's order."""
    if catalog.openai_default() is None:
        return []
    found = load.inputs(connection, wg_id, now, online_seconds, pin=pin, owner=owner).candidates
    return [item.device_id for item in found if item.online and item.keys and CODEX_APP_SERVER in item.features]


def view(
    connection: Connection,
    wg_id: UUID | str,
    now: datetime,
    online_seconds: int,
    *,
    owner: UUID | str,
    catalog: ModelCatalog,
) -> dict[str, Any]:
    """`codex` of `GET /v1/workgroups/{wg}`: the devices a Codex task of the reader can start on now (`ready` without a
    pin); empty: the composer offers no Codex."""
    return {"codex": {"devices": ready(connection, wg_id, now, online_seconds, owner=owner, catalog=catalog)}}
