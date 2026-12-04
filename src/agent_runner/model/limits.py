"""Used-up and refused subscription accesses, kept across restarts (KOR-50, ADR-081 section 2; ADR-052 section 6).

An **access key** names one access whose provider can run out: `own:<owner_id>` (the owner's own Claude
subscription), `operator:<file name>` (a token file of the operator's pool) and `dfxkey:<device_id>` (the limited DFX
key of an org device, ADR-081 section 7). API keys and the platform key of a platform device answer `429` for short
rate limits only and are never limited here.

`Limits` (one per daemon, `limits_for(context)`) mirrors the table `runner.access_limit`:

- `exhausted` rows: the access is used up until `until` - the latest `resets_at` of the full windows of the whole
  subscription when the quota is readable (`readable`), else `now + PROBE_S` after a streak of `429` answers
  (`model.exhaustion`), or `now + DFX_KEY_S` after a `402` of the DFX key. `active(key)` is the row while its
  `until` lies ahead; a row whose `until` passed is released (deleted at the next load or `prune`), so the access is
  tried again by the next start or resume;
- `blocked` rows: the ADR-052 `401`/`403` block of an operator token file with the identity of the file's content it
  was found for (`model.operator` keeps them; a new content releases the block).

The rows are read once per daemon (`load`); rows whose `until` passed are deleted then. A caller that holds a store
connection (the journal consumer in its transaction) passes it (`conn`): the rows are read and written on it, never on
a second connection of the pool (review of HOT-42: a task that holds one connection and waits for another can wait for
ever when every connection is held that way). The memory also holds the
latest quota reading of each access (`readings`, never a token), a change counter for the operator quota
snapshot (`version`) and the models an access does not cover (`models`, HOT-26: the provider answered "usage credits
are required for this model"; per access key, model and the identity of the content that was refused, for
`REFUSED_MODEL_S`; memory only - a restarted daemon learns it again from the next refusal).

`full_until(windows, now)` is the rule of a readable quota: only the windows of the whole subscription count
(`five_hour`, `seven_day`; a per-model `weekly:<model>` window does not, Claude Code changes the model itself); the
access is used up when one of them reports `used_percent >= 100` with `resets_at` in the future, until the latest
such `resets_at`. This holds for every session. A session with a required model (`Desired.model_required`, ADR-641
section 6) counts besides the week of that model's family: `model_week_until(windows, model, now, fetched_at)` is the
latest future release of a `weekly:<name>` window at `used_percent >= 100` whose name contains the family word
(`FAMILIES`: fable, opus, sonnet, haiku) that the model ID contains too - its `resets_at`, or for such a window without
a known reset `fetched_at + PROBE_S` (it blocks like the hub's `quotas.subscription_state` with a family; the probe
time of an unknown release, so the access is tried again once a newer reading may tell) -, and
`Limits.week_until(key, model)` applies it to the latest reading of an access. Such an access is skipped for that model
until then (`model.access`, `model.operator`), and a running session on it is handled as on a used-up access
(`Limits.used_up`, `model.fallback`), without a mark of the whole access. `fullest(windows)` is the highest
`used_percent` of those windows (the operator pool chooses the file with the most room first).
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Callable, Iterable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from agent_runner.orgs.db import session as store_session
from agent_runner.quota.reader import Reading

ATTRIBUTE = "model_limits"
CHECK_S = 60.0
"""The usage endpoint is read for one access at most once in this time after a `429`."""
STREAK = 3
STREAK_S = 300.0
PROBE_S = 900.0
DFX_KEY_S = 120.0
RECHECK_S = 300.0
"""An own credential that cannot be used on this device right now is tried again after this time."""
REFUSED_MODEL_S = 6 * 3600.0
"""A model an access refused ("not in the plan", HOT-26) is tried on that access again after this time."""
WHOLE = ("five_hour", "seven_day")
MODEL_WEEK = "weekly:"
FAMILIES = ("fable", "opus", "sonnet", "haiku")
"""The family words of the Claude models whose week a subscription counts per model (ADR-641 section 6)."""
EXHAUSTED = "exhausted"
BLOCKED = "blocked"
OWN = "own:"
OPERATOR = "operator:"
DFX_KEY = "dfxkey:"


def own_key(owner_id: str) -> str:
    return OWN + owner_id


def operator_key(name: str) -> str:
    return OPERATOR + name


def dfx_key(device_id: str) -> str:
    return DFX_KEY + device_id


@dataclass(frozen=True)
class Limit:
    key: str
    kind: str
    until: float | None
    readable: bool
    limited_at: float
    identity: str | None = None


@dataclass
class Limits:
    """The limits of one daemon (module docstring)."""

    wall: Callable[[], float] = time.time
    rows: dict[str, Limit] = field(default_factory=dict)
    loaded: bool = False
    readings: dict[str, Reading] = field(default_factory=dict)
    version: int = 0
    rechecks: dict[str, float] = field(default_factory=dict)
    models: dict[tuple[str, str], tuple[float, str | None]] = field(default_factory=dict)
    """(access key, model) -> (until, identity of the refused content): models an access does not cover (HOT-26)."""

    def recheck(self, name: str, now: float) -> float:
        """The next try of an own credential that cannot be used right now: `now + RECHECK_S`, kept until it passed,
        so a wait reports the same time for the whole recheck period."""
        due = self.rechecks.get(name)
        if due is None or due <= now:
            due = self.rechecks[name] = now + RECHECK_S
        return due

    def active(self, key: str, now: float | None = None) -> Limit | None:
        """The `exhausted` row of `key` while its `until` lies ahead, else None."""
        row = self.rows.get(key)
        if row is None or row.kind != EXHAUSTED:
            return None
        assert row.until is not None
        return row if row.until > (self.wall() if now is None else now) else None

    def refuse_model(self, key: str, model: str, identity: str | None, now: float) -> None:
        """The access `key` (with the content `identity`) does not cover `model` (HOT-26): until `now +
        REFUSED_MODEL_S`."""
        self.models[(key, model)] = (now + REFUSED_MODEL_S, identity)

    def refuses(self, key: str, model: str | None, identity: str | None, now: float | None = None) -> bool:
        """The access `key` refused `model` for the same content and the time has not passed."""
        found = None if model is None else self.models.get((key, model))
        if found is None:
            return False
        until, refused = found
        return refused == identity and until > (self.wall() if now is None else now)

    def week_until(self, key: str, model: str | None, now: float | None = None) -> float | None:
        """The reset of the week of `model`'s family that the latest reading of `key` shows used up (`model_week_until`;
        ADR-641 section 6), None without a model, a readable reading or such a week."""
        reading = self.readings.get(key)
        if model is None or reading is None or not reading.readable:
            return None
        return model_week_until(reading.windows, model, self.wall() if now is None else now, reading.fetched_at)

    def used_up(self, key: str, model: str | None) -> Limit | None:
        """The access `key` used up for a running session on `model` (None: no required model): its `exhausted` row
        (`active`), or the week of the model's family (`week_until`) when that ends later - then a limit that is not
        stored (ADR-641 section 6)."""
        limit = self.active(key)
        weekly = self.week_until(key, model)
        if weekly is None or (limit is not None and limit.until is not None and limit.until >= weekly):
            return limit
        return Limit(key=key, kind=EXHAUSTED, until=weekly, readable=True, limited_at=self.wall())

    def blocks(self) -> dict[str, str]:
        """Operator file name -> identity text of the persisted `401`/`403` blocks."""
        return {
            key[len(OPERATOR) :]: row.identity
            for key, row in self.rows.items()
            if row.kind == BLOCKED and row.identity is not None
        }


def limits_for(context: Any) -> Limits:
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, Limits):
        return found
    created = Limits()
    setattr(context, ATTRIBUTE, created)
    return created


def _stamp(value: float | None) -> datetime | None:
    return None if value is None else datetime.fromtimestamp(value, UTC)


@asynccontextmanager
async def on(context: Any, held: Any = None) -> AsyncIterator[Any]:
    """`held` when the caller holds a store connection, else one of the pool (module docstring)."""
    if held is not None:
        yield held
        return
    async with store_session(context.pool) as conn:
        yield conn


async def load(context: Any, conn: Any = None) -> Limits:
    """The limits of the store, once per daemon; rows whose `until` passed are released."""
    found = limits_for(context)
    if found.loaded:
        return found
    now = _stamp(found.wall())
    async with on(context, conn) as db:
        await db.execute("DELETE FROM runner.access_limit WHERE kind = 'exhausted' AND until <= %s", (now,))
        cursor = await db.execute(
            "SELECT access_key, kind, until, readable, limited_at, identity FROM runner.access_limit"
        )
        rows = await cursor.fetchall()
    for key, kind, until, readable, limited_at, identity in rows:
        found.rows[key] = Limit(
            key=key,
            kind=kind,
            until=None if until is None else until.timestamp(),
            readable=readable,
            limited_at=limited_at.timestamp(),
            identity=identity,
        )
    found.loaded = True
    found.version += 1
    return found


async def mark(context: Any, limit: Limit, conn: Any = None) -> None:
    """Record `limit` (replaces an earlier row of its key)."""
    found = await load(context, conn)
    async with on(context, conn) as db:
        await db.execute(
            "INSERT INTO runner.access_limit (access_key, kind, until, readable, limited_at, identity)"
            " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (access_key) DO UPDATE SET kind = EXCLUDED.kind,"
            " until = EXCLUDED.until, readable = EXCLUDED.readable, limited_at = EXCLUDED.limited_at,"
            " identity = EXCLUDED.identity",
            (limit.key, limit.kind, _stamp(limit.until), limit.readable, _stamp(limit.limited_at), limit.identity),
        )
    found.rows[limit.key] = limit
    found.version += 1


async def release(context: Any, keys: Iterable[str], conn: Any = None) -> None:
    """Drop the rows of `keys` (released accesses, blocks of a renewed file)."""
    found = await load(context, conn)
    gone = [key for key in keys if key in found.rows]
    if not gone:
        return
    async with on(context, conn) as db:
        await db.execute("DELETE FROM runner.access_limit WHERE access_key = ANY(%s)", (gone,))
    for key in gone:
        del found.rows[key]
    found.version += 1


async def prune(context: Any) -> None:
    """Release the `exhausted` rows whose `until` passed."""
    found = await load(context)
    now = found.wall()
    await release(context, [key for key, row in found.rows.items() if row.until is not None and row.until <= now])


def resets(window: Mapping[str, Any]) -> float | None:
    """`resets_at` of a window (contract time) as Unix time, None when absent."""
    value = window.get("resets_at")
    if not isinstance(value, str):
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def full_until(windows: Iterable[Mapping[str, Any]], now: float) -> float | None:
    """The release time of a readable quota that is used up, else None (module docstring)."""
    found = [
        when
        for window in windows
        if window.get("window") in WHOLE and window.get("used_percent", 0) >= 100
        for when in [resets(window)]
        if when is not None and when > now
    ]
    return max(found) if found else None


def family(model: str) -> str | None:
    """The family word of a model ID (`FAMILIES`), None for a model of no family (another provider's)."""
    lowered = model.lower()
    return next((word for word in FAMILIES if word in lowered), None)


def model_week_until(windows: Iterable[Mapping[str, Any]], model: str, now: float, fetched_at: float) -> float | None:
    """The release of the week of `model`'s family when a reading taken at `fetched_at` shows it used up (module
    docstring: a window without a known reset is released at `fetched_at + PROBE_S`), else None."""
    word = family(model)
    if word is None:
        return None
    found = [
        fetched_at + PROBE_S if when is None else when
        for window in windows
        for name in [window.get("window")]
        if isinstance(name, str)
        and name.startswith(MODEL_WEEK)
        and word in name[len(MODEL_WEEK) :].lower()
        and window.get("used_percent", 0) >= 100
        for when in [resets(window)]
    ]
    later = [when for when in found if when > now]
    return max(later) if later else None


def fullest(windows: Iterable[Mapping[str, Any]]) -> float | None:
    """The highest `used_percent` of the windows of the whole subscription, None without one."""
    found = [float(window["used_percent"]) for window in windows if window.get("window") in WHOLE]
    return max(found) if found else None


async def apply(context: Any, key: str, reading: Reading) -> Limit | None:
    """A quota reading of `key` (exhaustion check or quota poll): a full window marks the access used up until the
    provider's release time; a readable quota that is no longer full releases a mark that came from a readable quota
    (a streak mark keeps its probe time: the figures may lag). Returns the new mark, else None."""
    found = await load(context)
    found.readings[key] = reading
    found.version += 1
    if not reading.readable:
        return None
    until = full_until(reading.windows, reading.fetched_at)
    current = found.rows.get(key)
    if until is not None:
        if current is not None and current.kind == EXHAUSTED and current.readable and current.until == until:
            return None
        limit = Limit(key=key, kind=EXHAUSTED, until=until, readable=True, limited_at=reading.fetched_at)
        await mark(context, limit)
        return limit
    if current is not None and current.kind == EXHAUSTED and current.readable:
        await release(context, [key])
    return None
