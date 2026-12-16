"""The address of this central executor's archive channel at the hub (rule E-62, ADR-538 section 4b point 3, step P4;
03-api.md sections 4.16a and 6.1; hub side `agent_hub.central.channel`).

A central executor reports the URL of its archive channel - its setting `ARCHIVE_URL` - in the outbox item
`central_channel {url, at}` (`report`, reconcile step `central_channel`), so the hub names it as routing metadata in the
answer of `POST /v1/device/central-checks/route` and in `central.transfers`. It reports only:

- with a setting `ARCHIVE_URL` (`config.archive_url`);
- to a hub whose `central.api` is at least `API` (an older hub does not know the item kind);
- while a valid central certificate names this installation (`role.acting`): the hub takes the item only from a valid
  central executor;
- once per URL and daemon start (`Memory`): a new setting is reported once, and a restart reports again, so an item the
  hub refused (the role ended between the check and the push) is sent again with the next start.

The channel itself (the executor's TLS front that carries the archive parts) is a later step; this module only reports
its address. Nothing here chooses: the setting is the operator's, the role the root's signature, the level the hub's.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from agent_runner.central import role
from agent_runner.orgs.db import session
from agent_runner.sessions.records import time_text
from agent_runner.sync.runtime import runtime

API = 3
"""The `central.api` of the hub from which it takes the outbox item `central_channel` (03-api.md section 6.1)."""
KIND = "central_channel"
ATTRIBUTE = "central_channel"


@dataclass
class Memory:
    """The URL this daemon reported last (`report`)."""

    reported: str | None = None


def memory_for(context: Any) -> Memory:
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, Memory):
        return found
    made = Memory()
    setattr(context, ATTRIBUTE, made)
    return made


def takes(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes the item: its `central.api` is an integer of at least `API`."""
    level = role.section(desired).get("api")
    return isinstance(level, int) and not isinstance(level, bool) and level >= API


async def report(context: Any, desired: Mapping[str, Any] | None) -> bool:
    """Report `ARCHIVE_URL` to the hub (module docstring); True when an item was written."""
    url = getattr(context.config, "archive_url", None)
    if not isinstance(url, str) or not takes(desired) or not role.acting(context, desired):
        return False
    memory = memory_for(context)
    if memory.reported == url:
        return False
    sync = runtime(context)
    assert sync is not None  # an installation that acts as a central executor is enrolled (`role.acting`)
    async with session(context.pool) as conn, conn.transaction():
        await sync.enqueue(conn, KIND, {"url": url, "at": time_text(sync.wall())})
    sync.pusher.notify()
    memory.reported = url
    context.log.write("runner.central channel_reported\n")
    context.log.flush()
    return True
