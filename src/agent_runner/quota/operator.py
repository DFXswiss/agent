"""The quotas of the operator's subscriptions: measured and reported (KOR-50, ADR-081 section 6; ADR-052; KONZEPT E-71,
ADR-818 sections 6 and 10).

On a platform device with the operator's token files (`model.operator`), the task `quota` polls every token file's
quota like an owner's subscription:

- `OperatorPoller.tick(now)`: every `POLL_S` per file (a renewed file at once) the usage endpoint is read with the
  file's token (`quota.reader`) and the reading is kept for the report (`model.limits.note`); after a `429` of the
  provider on a file its read is brought forward (`hasten`, `quota.after_limit`), never before the wait the usage
  endpoint demanded after its own `429` (`reader.ask`). A reading marks nothing
  and feeds no choice on this device: the hub derives the state of a file from the snapshot and decides with it. A
  further subscription of the pool (`sub-<record ID>`) is not read here - its measuring device reports its quota
  (`quota.further`).
- `report(context, desired, now)`: one outbox item `operator_quota` - the whole snapshot of the device's token files -
  when something changed since the last one, at most every `REPORT_S`, and only towards a hub whose device state
  carries `model_fallback.api` (`model.policy.api`). Per file: its name (the label the operator chose), whether this
  device can read it (`usable`, else `ignored`), whether its quota is readable and its windows and the time of the
  reading - never a token. `limited_at` and `until` are always null: this device keeps no limit (the fields stay in
  the item for the hub's contract).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from agent_runner.model import limits, operator, policy
from agent_runner.orgs.db import session as store_session
from agent_runner.quota import reader
from agent_runner.sessions.records import time_text
from agent_runner.sync.runtime import runtime

POLL_S = 900.0
REPORT_S = 60.0
MAX_FILES = 64
MAX_WINDOWS = 16
ATTRIBUTE = "quota_operator_report"


@dataclass
class OperatorPoller:
    context: Any
    next_at: dict[str, tuple[float, operator.Identity]] = field(default_factory=dict)
    waits: dict[str, float] = field(default_factory=dict)
    """File -> the end of the wait the usage endpoint demanded after its last `429`."""
    answered: dict[str, float] = field(default_factory=dict)
    """File -> the time of its last read the usage endpoint answered."""

    def hasten(self, name: str, now: float) -> bool:
        """The file is read in the next round (`quota.after_limit`: the read after a `429` of the access); False
        for a file this device has not read yet (the next round reads it anyway) and while the wait after a `429`
        of the usage endpoint holds."""
        if name not in self.next_at or now < self.waits.get(name, float("-inf")):
            return False
        del self.next_at[name]
        return True

    def settled(self, name: str) -> float:
        """The time of the file's last read the usage endpoint answered, `-inf` without one."""
        return self.answered.get(name, float("-inf"))

    async def tick(self, now: float) -> None:
        pool = operator.pool_for(self.context)
        if pool is None:
            return
        pool.scan()
        entries = pool.files
        for kept in (self.next_at, self.waits, self.answered):
            for name in [name for name in kept if name not in entries]:
                del kept[name]
        for name, entry in entries.items():
            if entry.token is None or entry.identity is None:
                continue
            due = self.next_at.get(name)
            if due is not None and due[1] == entry.identity and now < due[0]:
                continue
            self.next_at[name] = (now + POLL_S, entry.identity)
            reading, wait = await reader.ask(self.context, entry.token, now)
            if wait is not None:
                self.waits[name] = now + wait
            if reading is not None:
                self.answered[name] = now
                limits.note(self.context, limits.operator_key(name), reading)


@dataclass
class Reported:
    body: list[dict[str, Any]] | None = None
    at: float = float("-inf")


def snapshot(context: Any) -> list[dict[str, Any]] | None:
    """The token files as `operator_quota` lists them, None without token files (no directory)."""
    pool = operator.pool_for(context)
    if pool is None or pool.directory is None:
        return None
    found = limits.limits_for(context)
    listed: list[dict[str, Any]] = []
    for name in sorted(pool.files)[:MAX_FILES]:
        reading = found.readings.get(limits.operator_key(name))
        listed.append(
            {
                "name": name,
                "state": pool.state(name),
                "readable": reading is not None and reading.readable,
                "windows": [] if reading is None else [dict(window) for window in reading.windows[:MAX_WINDOWS]],
                "limited_at": None,
                "until": None,
                "fetched_at": None if reading is None else time_text(reading.fetched_at),
            }
        )
    return listed


async def report(context: Any, desired: Mapping[str, Any] | None, now: float) -> bool:
    """One `operator_quota` item when the snapshot changed (module docstring); True when one was written."""
    sync = runtime(context)
    if sync is None or not policy.api(desired):
        return False
    body = snapshot(context)
    found = getattr(context, ATTRIBUTE, None)
    reported = found if isinstance(found, Reported) else Reported()
    setattr(context, ATTRIBUTE, reported)
    if body is None or body == reported.body or now - reported.at < REPORT_S:
        return False
    async with store_session(context.pool) as conn, conn.transaction():
        await sync.enqueue(conn, "operator_quota", {"at": time_text(now), "subscriptions": body})
    sync.pusher.notify()
    reported.body, reported.at = body, now
    return True
