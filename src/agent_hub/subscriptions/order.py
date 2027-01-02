"""The one order of the readings of a subscription, wherever they are kept: with their owner (`hub.quota_snapshot`,
`hub.quota_unreadable`, read and written here) or with their record (`hub.subscription_quota`, read and written by
`agent_hub.subscriptions.store`).

What the hub keeps of a subscription is one state (`Kept`): the time of its newest reading, the time of the newest
complete reading or refusal (`whole`), and either the windows that stand, each with the time it was observed at, or the
start of the refusal. Reports arrive in any order: a device sends what waited in its outbox after another one took the
measuring over. `after(state, report)` is the rule, the same for both ways of keeping a reading; it decides by the time
of observation:

- The newest observation says whether the subscription is readable. A report older than it never changes that.
- At the same time a reading that worked goes before a refusal, whichever arrives first: it proves that the provider
  answered then.
- A newer refusal keeps the start of the refusal before it and becomes the newest one; after a reading that worked it is
  the start.
- A reading that worked, not older than the newest refusal, ends the refusal.
- A late one between the start and the newest refusal (or at the start) moves the start to the newest refusal: the
  refusal was interrupted, and of the refusals after it the newest is the only one still known. So the start is never
  before a reading that worked, and it is always the time of a refusal. With a further refusal between the two, whose
  time is not kept, it is later than the true start, never earlier.
- A late refusal never changes whether the subscription is readable nor since when not, also one before the start: a
  reading that worked may lie between the two, and the time of one that came too late is not kept. It ends the windows
  from before it, as below. A late reading that worked from before the start changes nothing.

A reading that worked names windows, and not every one names them all (`complete`): the usage document a device polls is
the whole picture, the headers of an answer the central model relay passed on are a part of it - the 5 hours, the week
or both, never the week of a model -, and so is a report cut at the most windows it may name. Each window counts by the
time it was observed at:

- A complete reading ends every window observed before it that it does not name: the provider no longer names it.
- A partial one changes the windows it names and no other one: an exhausted window it leaves out stays.
- A late reading changes a window only where nothing newer is known of it, and brings none back that a newer complete
  one no longer named.
- A refusal counts as a complete reading without windows: it ends every window observed before it, also when it is late.
- Of two readings that name a window at the same time the higher use stands, then the later reset, then the severity,
  whichever arrives first.

So the same reports leave the same windows in every order. Both ways keep, compare and show the use of a window as one
number (`used_of`), and an answer names every window that stands, however many reports they are from.

The stored times are believed only with the windows they were written with. The hub before them, which runs again after
a rollback, changes the windows and leaves the times as they are; so every row carries a `mark` of the whole state it
belongs to (`mark_of`). Without a mark, or with one that is not of the rows found, the rows are of the hub before:
one whole reading of the time of its newest window. With an owner these are the windows of the device that reported the
newest one, as that hub showed them (`whole_reading`). A state with a mark and no `whole` is another thing: only partial
readings are known, and every window stands.

All these times are of the devices' clocks, which decide the order of the reports alone. What a reading proves of the
login is bound to the hub's clock (`Kept.shown`, the column `shown_at`): the newest time at which a reading worked,
never later than the time the hub received it, so one of a clock that runs fast proves nothing from after its arrival
(`agent_hub.models.refused_login`). A refusal from after it ends it. It is null for a reading the hub does not know that
time of, as for every row of the hub before the column.

The writes of one subscription's readings happen one after the other: every report holds the subscription's record from
its first statement on (`agent_hub.subscriptions.outcomes.of_former`), as a move or a removal of the record does.
"""

from __future__ import annotations

import hashlib
import json
import struct
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any
from uuid import UUID

import psycopg

Connection = psycopg.Connection[Any]
AT = "%(at)s::timestamptz"
Named = tuple[str, float, datetime | None, str | None]
"""A window as a report names it: its name, use, reset and severity."""


def interrupts(at: str, *, start: str, newest: str) -> str:
    """SQL: a reading that worked at `at` lies between the start of a refusal and its newest one."""
    return f"({start} <= {at} AND {at} < {newest})"


RELAYED = frozenset({"five_hour", "seven_day"})
"""The windows an answer of the provider names in its headers (`agent_runner.relay.wires.WINDOW_HEADERS`)."""
NAMED_AT_MOST = 16
"""The most windows a report names: a runner cuts the rest of the first program's usage document
(`agent_runner.quota.parsers.MAX_WINDOWS`, the `maxItems` of the contract). The second program's document has two."""


def complete(
    windows: Collection[str], *, family: str | None, account_ref: str | None, platform: Callable[[], bool]
) -> bool:
    """Whether a reading that worked names every window the provider has for the subscription now, by what the item of
    any released runner tells: only a central executor, a `platform` device, sends the windows of answers, and no answer
    of the second program (`family`) names one; only the poll names the account behind the token or the week of a model.
    A poll that shows none of these counts as partial, and so does one with as many windows as a report may name, since
    the runner may have cut the rest: what it leaves out then stays until its reset, or until a complete reading, and is
    never lost."""
    if family is not None:
        return True
    if len(windows) >= NAMED_AT_MOST:
        return False
    if account_ref is not None or not RELAYED.issuperset(windows):
        return True
    return not platform()


def _real(used: float) -> float:
    """The use as `hub.quota_snapshot` keeps it (`real`); -0.0 is 0.0, as `jsonb` keeps it."""
    return float(struct.unpack("f", struct.pack("f", used))[0]) + 0.0


@lru_cache(maxsize=65_536)
def used_of(used: float) -> float:
    """The use as both ways keep, compare and show it: the shortest number of the same `real`, the one the database
    writes for it, so 33.3 stays 33.3, and 99.999999 is 100. A `real` has at most 9 digits."""
    real = _real(used)
    shorter = (float(f"{real:.{digits}g}") for digits in range(1, 9))
    return next((found for found in shorter if _real(found) == real), float(f"{real:.9g}"))


def windows_of(stored: Iterable[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    """The windows a report names or a record keeps, with the use of `used_of`, as every reader takes them: another hub
    keeps the number with all the digits the device sent."""
    return [{**item, "used_percent": used_of(item["used_percent"])} for item in stored or ()]


@dataclass(frozen=True)
class Window:
    """A window that stands: what the reading of the time `at` said of it, and the device of that reading. Its use is
    that of `used_of`, wherever it comes from."""

    name: str
    used: float
    resets: datetime | None
    severity: str | None
    at: datetime
    device: UUID

    def __post_init__(self) -> None:
        object.__setattr__(self, "used", used_of(self.used))


@dataclass(frozen=True)
class Kept:
    """What the hub keeps of a subscription's readings (module docstring). `at` and `device`: the newest reading, or
    refusal while `since`, the start of the refusal, is set; `whole`: the newest complete reading or refusal, None while
    only partial readings are known; `windows`: those that stand, by name, none during a refusal. `shown`: when a
    reading last showed that the login works, by the hub's clock, None when that is not known or during a refusal; it
    decides nothing of the other fields and is no part of a comparison."""

    at: datetime
    device: UUID
    whole: datetime | None
    windows: tuple[Window, ...] = ()
    since: datetime | None = None
    shown: datetime | None = field(default=None, compare=False)

    def time_of(self, window: Window) -> datetime:
        """When a window that stands was last known: the newest complete reading confirmed every one of them."""
        return window.at if self.whole is None else max(window.at, self.whole)


@dataclass(frozen=True)
class Report:
    """One report: its time and device, the windows a reading that worked names (None: the provider refused it), and
    whether it is a `complete` one. `received`: when the hub received it, None when that is not known."""

    at: datetime
    device: UUID
    windows: tuple[Named, ...] | None
    whole: bool = True
    received: datetime | None = None


def kept_of(windows: Iterable[Window], *, whole: datetime | None, at: datetime, device: UUID) -> Kept:
    """A readable state: its newest reading is that of its newest window, or of `at` and `device` without a window."""
    standing = tuple(sorted(windows, key=lambda window: window.name))
    if standing:
        at, device = max((window.at, window.device) for window in standing)
    return Kept(at, device, whole, standing)


def after(kept: Kept | None, report: Report) -> Kept:
    """The state after one more report; `kept` itself when the report changes nothing (module docstring)."""
    found = _ordered(kept, report)
    shown = None if found.since is not None else _shown(None if kept is None else kept.shown, report)
    return found if found.shown == shown else replace(found, shown=shown)


def _shown(former: datetime | None, report: Report) -> datetime | None:
    """`Kept.shown` of a readable state after one more report: a reading that worked moves it on, a refusal from after
    it ends it, and a report the hub does not know the arrival of changes nothing."""
    if report.received is None:
        return former
    at = min(report.at, report.received)
    if report.windows is not None:
        return _newest(former, at)
    return None if former is not None and former < at else former


def _ordered(kept: Kept | None, report: Report) -> Kept:
    """`after` without `Kept.shown`."""
    if report.windows is None:
        return _after_refusal(kept, report.at, report.device)
    at, device = report.at, report.device
    named = [Window(name, used, resets, severity, at, device) for name, used, resets, severity in report.windows]
    whole = at if report.whole else None
    if kept is None:
        return kept_of(named, whole=whole, at=at, device=device)
    if kept.since is not None:
        if at >= kept.at:
            return kept_of(named, whole=kept.at if whole is None else whole, at=at, device=device)
        return replace(kept, since=kept.at) if kept.since <= at else kept
    standing = {window.name: window for window in kept.windows}
    if whole is not None:
        left = {window.name for window in named}
        standing = {name: window for name, window in standing.items() if name in left or kept.time_of(window) >= whole}
    if kept.whole is None or kept.whole <= at:
        for window in named:
            former = standing.get(window.name)
            if former is None or (kept.time_of(former), *_rank(former)) < (at, *_rank(window)):
                standing[window.name] = window
    at, device = max((kept.at, kept.device), (at, device))
    found = kept_of(standing.values(), whole=_newest(kept.whole, whole), at=at, device=device)
    return kept if found == kept else found


def _after_refusal(kept: Kept | None, at: datetime, device: UUID) -> Kept:
    if kept is None:
        return Kept(at, device, at, since=at)
    if kept.since is not None:
        return kept if at <= kept.at else Kept(at, device, at, since=kept.since)
    if at > kept.at:
        return Kept(at, device, at, since=at)
    standing = [window for window in kept.windows if kept.time_of(window) >= at]
    found = kept_of(standing, whole=_newest(kept.whole, at), at=kept.at, device=kept.device)
    return kept if found == kept else found


def _newest(one: datetime | None, other: datetime | None) -> datetime | None:
    return max((at for at in (one, other) if at is not None), default=None)


def _rank(window: Window) -> tuple[float, datetime, str]:
    """Which of two readings of a window at the same time stands."""
    return window.used, window.resets or datetime.min.replace(tzinfo=UTC), window.severity or ""


def mark_of(kept: Kept) -> str:
    """The mark of a readable state (module docstring): a digest of its windows and times. The devices are no part of
    it: they decide nothing, and a record keeps that of the newest reading alone."""

    def time(at: datetime | None) -> str | None:
        return None if at is None else at.astimezone(UTC).isoformat()

    windows = [
        [window.name, _real(window.used), time(window.resets), window.severity, time(window.at)]
        for window in kept.windows
    ]
    return hashlib.sha256(json.dumps([time(kept.at), time(kept.whole), windows]).encode()).hexdigest()


def whole_reading(kept: Kept) -> Kept:
    """The state of windows whose times are not known to belong to them: one whole reading of the newest one's time,
    by the device that reported it (module docstring)."""
    return replace(
        kept, whole=kept.at, windows=tuple(window for window in kept.windows if window.device == kept.device)
    )


_OWNER = (
    'SELECT "window", used_percent, resets_at, severity, fetched_at, device_id, whole_at, mark,'
    " shown_at, NULL::timestamptz AS since FROM hub.quota_snapshot WHERE owner_id = %(owner)s::uuid"
    " UNION ALL SELECT NULL, NULL, NULL, NULL, COALESCE(refused_at, since), device_id, NULL, NULL, NULL, since"
    " FROM hub.quota_unreadable WHERE owner_id = %(owner)s::uuid"
)
"""The windows that are kept with their owner, and the refusal. The newest refusal is null in a row of the hub before
the column (migration `20261229080600_quota_unreadable_refused_at`)."""
_REFUSED = (
    "INSERT INTO hub.quota_unreadable (owner_id, since, refused_at, device_id)"
    " VALUES (%(owner)s, %(since)s, %(at)s, %(device)s) ON CONFLICT (owner_id) DO UPDATE SET"
    " since = EXCLUDED.since, refused_at = EXCLUDED.refused_at, device_id = EXCLUDED.device_id"
)
_READABLE = "DELETE FROM hub.quota_unreadable WHERE owner_id = %(owner)s"
_ENDED = 'DELETE FROM hub.quota_snapshot WHERE owner_id = %(owner)s AND "window" <> ALL(%(standing)s::text[])'
"""The windows that stand no more; the history keeps them."""
_STANDING = (
    'INSERT INTO hub.quota_snapshot (owner_id, "window", used_percent, resets_at, severity, fetched_at, device_id,'
    " whole_at, mark, shown_at) VALUES (%(owner)s, %(window)s, %(used)s, %(resets)s, %(severity)s, %(at)s, %(device)s,"
    ' %(whole)s, %(mark)s, %(shown)s) ON CONFLICT (owner_id, "window") DO UPDATE SET'
    " used_percent = EXCLUDED.used_percent, resets_at = EXCLUDED.resets_at, severity = EXCLUDED.severity,"
    " fetched_at = EXCLUDED.fetched_at, device_id = EXCLUDED.device_id, whole_at = EXCLUDED.whole_at,"
    " mark = EXCLUDED.mark, shown_at = EXCLUDED.shown_at"
)


def of_owner(connection: Connection, owner: UUID | str) -> Kept | None:
    """The state that is kept with `owner`, for every reader and for the next report; None before the first reading. A
    stored refusal stands beside whatever windows a hub before left there."""
    windows: list[Window] = []
    marks: set[str | None] = set()
    whole: datetime | None = None
    shown: datetime | None = None
    for name, used, resets, severity, at, device, whole_at, mark, shown_at, since in connection.execute(
        _OWNER, {"owner": owner}
    ).fetchall():
        if since is not None:
            return Kept(at, device, at, since=since)
        windows.append(Window(name, used, resets, severity, at, device))
        marks.add(mark)
        whole, shown = _newest(whole, whole_at), _newest(shown, shown_at)
    if not windows:
        return None
    first = min(windows, key=lambda window: (-window.at.timestamp(), window.name))
    kept = replace(kept_of(windows, whole=whole, at=first.at, device=first.device), shown=shown)
    return kept if marks == {mark_of(kept)} else whole_reading(replace(kept, device=first.device))


def keep_with_owner(connection: Connection, owner: UUID | str, kept: Kept) -> None:
    """Keep the state with `owner`, in the place of the one before."""
    names: dict[str, Any] = {"owner": owner, "standing": [window.name for window in kept.windows]}
    connection.execute(_ENDED, names)
    if kept.since is not None:
        connection.execute(_REFUSED, {**names, "since": kept.since, "at": kept.at, "device": kept.device})
        return
    connection.execute(_READABLE, names)
    names |= {"whole": kept.whole, "mark": mark_of(kept), "shown": kept.shown}
    values = [
        {
            **names,
            "window": window.name,
            "used": window.used,
            "resets": window.resets,
            "severity": window.severity,
            "at": window.at,
            "device": window.device,
        }
        for window in kept.windows
    ]
    with connection.cursor() as cursor:
        cursor.executemany(_STANDING, values)


def _report(connection: Connection, owner: UUID | str, report: Report) -> None:
    kept = of_owner(connection, owner)
    found = after(kept, report)
    if found is not kept:
        keep_with_owner(connection, owner, found)


def refused(
    connection: Connection, owner: UUID | str, at: datetime, device: UUID, *, received: datetime | None = None
) -> None:
    """The provider refused the reading that is kept with `owner` at `at`; `received`: when the hub received the
    report."""
    _report(connection, owner, Report(at, device, None, received=received))


def worked(
    connection: Connection,
    owner: UUID | str,
    at: datetime,
    device: UUID,
    windows: Iterable[Named],
    *,
    whole: bool,
    received: datetime | None = None,
) -> None:
    """A reading that is kept with `owner` worked at `at`, with its `windows`; `whole`: it is a `complete` one;
    `received`: when the hub received it."""
    _report(connection, owner, Report(at, device, tuple(windows), whole, received))
