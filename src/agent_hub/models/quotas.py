"""`GET /v1/orgs/{org}/quotas`: the model access of an organization as far as readable (ADR-081 section 6, KOR-50).

`org_quotas(connection, org, user, now=..., window=..., platform=...)` answers, for a member of the org (the caller
checks `org:member`):

- `own`: the caller's subscription a form without an ID means (`agent_hub.subscriptions.ownuse.unnamed`) - its quota
  windows (as `GET /v1/me/quotas`), since when it refuses the read (`unreadable`) and the latest observed limit
  (`limited`, `hub.subscription_limit`).
- `operator`: `granted` when the verified platform log grants the organization the operator's subscriptions (the
  latest `org_operator_subscriptions`, ADR-079); only then `subscriptions`: the newest snapshot of every active
  platform device that is an active member of the organization (`hub.operator_quota`), ordered by device and name,
  each with its `provider` as every list of subscriptions names it (`PROVIDER`; ADR-1882).
  `used_percent` / `resets_at` are those of the subscription's fullest window of the whole subscription
  (`five_hour`, `seven_day`; per-model windows do not count, ADR-081 section 2); null without one. `fable`: for
  using Fable only (ADR-091 section 3a) the fullest of the 5 hours, the week and the week of Fable - Fable use counts
  in all three, the week of Fable is a cap inside the week (2026-12-02), so the Fable value is never freer than the
  general one - and `release`, the time the last of them at 100 % or more resets (`subscription_state` with `fable`;
  null while none is used up).
- `platform.available`: an online, active platform device is an active member of the organization, or one of the
  organization's devices holds a live per-device DFX key.

With `limit` at most that many of `own.windows` and `operator.subscriptions` with `windows_total` and
`subscriptions_total`; with `part=subscriptions` one page of the operator's subscriptions alone with `next_before` and
`total` (`_operator_page`).

There is no count here (ADR-091 section 3b): it listed only the own subscription and the token files, never the
subscriptions the pool uses, and so contradicted the one count of the subscriptions - the hub's `GET
/v1/me/subscriptions/summary` (`agent_hub.subscriptions.summary`, ADR-091 section 3e), over every own subscription and
the token files of this answer (`operator_subscriptions`), by the states below.

The rule for one subscription is shared with `GET /v1/me/subscriptions` (ADR-091 section 3), which names it for every
subscription record of the caller (`subscription_usage`, `own_usage`; there always over the windows the record's
reading shows, of a record with the limit its measuring device observed last with that limit):

- `binding_window(windows, now)`: the window that binds a subscription now - of its whole windows the one with the
  highest use, a window whose reset has passed counting 0 (it is free again), the week on a tie.
- `subscription_state(windows, now, ...)`: None while it is usable, else its release: it is exhausted while a window
  of the whole subscription reads at least 100 % with a reset in the future (released when the last of them resets)
  or without a known reset (then for an unknown time), or its latest limit has no release time or one in the future.
  A token file brings from its device only whether it can be read; the hub decides by the same rule over its windows
  whether it is used up (`used_up_file`).

The same rule with `fable=True` is the state for using Fable only (the switch "Fable" of "My subscriptions", ADR-091
section 3a): the counted windows are the 5 hours, the week and the week of Fable (`weekly:<model>` whose model names
Fable, `is_fable`) - Fable use counts in all three, so the one with the highest use binds, the week of Fable on a tie
(then the week); any of them at 100 % or more with a reset in the future - or without a known reset - exhausts the
subscription for Fable. A reading without a week of Fable counts its 5 hours and week only.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.events import ordered, paging
from agent_hub.log.platform import PlatformState
from agent_hub.models import limits
from agent_hub.subscriptions import ownuse
from agent_hub.subscriptions.shared import ADMIN_PRIVATE_LIMIT, admin_reading
from agent_hub.usage.routes import SUBSCRIPTION, quota_state

Connection = psycopg.Connection[Any]
WHOLE = ("five_hour", "seven_day")
FULL = 100.0
MODEL_WEEK = "weekly:"
FABLE = "fable"
FAMILIES = (FABLE, "opus", "sonnet", "haiku")
"""The model families a week per model can count for (ADR-641 section 6)."""
PROVIDER = "claude"
"""The provider of every token file of a platform device: the first program's (ADR-1882, the amendment of 2026-12-27).
Named here, since `agent_hub.subscriptions.store` with the same word reads this module."""


def _when(value: datetime | None) -> str | None:
    return None if value is None else format_time(value)


def is_fable(window: str) -> bool:
    """A week per model whose model names Fable (`weekly:Fable`, `weekly:claude-fable-5-2`, ...)."""
    return week_family(window) == FABLE


def week_family(window: str) -> str | None:
    """The model family a week per model counts for: the first of `FAMILIES` its model name contains (`weekly:Fable`,
    `weekly:claude-opus-4-8`, ...); None for a window of the whole subscription or a model of no known family."""
    if not window.startswith(MODEL_WEEK):
        return None
    name = window[len(MODEL_WEEK) :].lower()
    return next((family for family in FAMILIES if family in name), None)


def model_family(model_id: str) -> str | None:
    """The family of a model ID (`claude-fable-5-2` -> `fable`), whose week per model counts for it (ADR-641 section
    6); None for a model of no known family (the platform's models)."""
    words = re.split(r"[^a-z0-9]+", model_id.lower())
    return next((family for family in FAMILIES if family in words), None)


def _counted(window: str, family: str | None) -> bool:
    return window in WHOLE or (family is not None and week_family(window) == family)


def _rank(window: str) -> int:
    """The order on a tie: the week of Fable, then the week, then the 5 hours."""
    return 2 if is_fable(window) else 1 if window == "seven_day" else 0


@lru_cache(maxsize=65_536)
def _reset(text: str) -> datetime:
    """The moment of a window's reset text, remembered: the readings keep their reset times until the next reading, and
    the access decision asks for them in every decision, for every candidate (ADR-1191). `parse_time` decides, so a
    text it refuses is refused here as well (and nothing is remembered for it)."""
    return parse_time(text)


def _moment(resets: object) -> datetime:
    """`_reset` of a reset text; anything else is refused by `parse_time` directly (it may be unhashable)."""
    return _reset(resets) if isinstance(resets, str) else parse_time(resets)


def _used_now(window: dict[str, Any], now: datetime) -> float:
    """The use of a window at `now`: 0 once its reset has passed."""
    resets, used = window["resets_at"], cast(float, window["used_percent"])
    if resets is None:
        return used
    return 0 if _moment(resets) <= now else used


def binding_window(windows: list[dict[str, Any]], now: datetime, *, fable: bool = False) -> dict[str, Any] | None:
    """The window of the whole subscription (with `fable` also the week of Fable) that binds it now (module docstring),
    with its use at `now`; None without one. A window per model binds only its model (ADR-081 section 2)."""
    counted = [window for window in windows if _counted(window["window"], FABLE if fable else None)]
    # each window's use at `now` is judged once (the access decision asks it for every candidate, ADR-1191); `max`
    # keeps the first of equal keys, so the window found is the same as with the key computed again for it
    judged = ((_used_now(window, now), _rank(window["window"]), window) for window in counted)
    found = max(judged, key=lambda item: item[:2], default=None)
    return None if found is None else {**found[2], "used_percent": found[0]}


def subscription_state(
    windows: list[dict[str, Any]],
    now: datetime,
    *,
    limited: bool = False,
    until: datetime | None = None,
    fable: bool = False,
    family: str | None = None,
) -> datetime | None:
    """None while a subscription is usable, else its release (module docstring): a counted window (with `fable` also
    the week of Fable, with `family` the week of that model family, ADR-641 section 6) at 100 % or more with a reset in
    the future (released when the last of them resets), or a latest limit (`limited`) without a release (`until`, then
    `now`) or with one in the future. A used-up counted window without a known reset blocks too - for the whole
    subscription as for a model (2026-12-15: one state for the decision, "My subscriptions" and the notice of an
    outage) -, and then the release is unknown (`now`, shown as none) whatever the others reset."""
    counted = FABLE if fable else family
    used_up = [window for window in windows if _counted(window["window"], counted) and window["used_percent"] >= FULL]
    if not used_up and not limited:
        return None
    if any(window["resets_at"] is None for window in used_up):
        # it blocks for an unknown time: a later reset of another used-up window is no release
        return now
    releases = [
        moment
        for moment in (_moment(window["resets_at"]) for window in used_up if window["resets_at"] is not None)
        if moment > now
    ]
    if limited and (until is None or until > now):
        releases.append(until or now)
    return max(releases) if releases else None


def _usage(windows: list[dict[str, Any]], release: datetime | None, now: datetime, fable: bool) -> dict[str, Any]:
    bound = binding_window(windows, now, fable=fable)
    return {
        "usable": release is None,
        "binding": None if bound is None else bound["window"],
        "release": None if release is None or release <= now else format_time(release),
    }


def subscription_usage(windows: list[dict[str, Any]], now: datetime, *, fable: bool = False) -> dict[str, Any]:
    """`state` (with `fable` `fable_state`) of a subscription in `GET /v1/me/subscriptions`: whether it is
    usable, its binding window and the release of an exhausted one (null when unknown)."""
    return _usage(windows, subscription_state(windows, now, fable=fable), now, fable)


@dataclass(frozen=True)
class Known:
    """What is known of the use of one subscription record: its newest `reading` (`agent_hub.subscriptions.store`, None
    before the first one), the limits the hub keeps of it that hold (`held`, `agent_hub.models.limits.active`) and those
    its measuring devices observed (`observed`, `observed_limits`; it may hold other records as well)."""

    record: UUID
    reading: Mapping[str, Any] | None
    held: Sequence[limits.Limit]
    observed: Mapping[UUID, datetime | None]

    @property
    def windows(self) -> list[dict[str, Any]]:
        return [] if self.reading is None else list(self.reading["windows"])


def observed_limits(connection: Connection, records: Sequence[UUID]) -> dict[UUID, datetime | None]:
    """The end of the limit a measuring device observed last of each of `records` that has one
    (`hub.subscription_limit`; None: no known end), in one statement."""
    if not records:
        return {}
    rows = connection.execute(
        "SELECT credential_id, until FROM hub.subscription_limit WHERE credential_id = ANY(%s::uuid[])",
        (list(records),),
    ).fetchall()
    return {UUID(str(record)): until for record, until in rows}


def own_usage(known: Known, now: datetime, *, fable: bool = False) -> dict[str, Any]:
    """The same `state` (with `fable` `fable_state`) of a subscription that serves its owner's own sessions, by the same
    rule with the limit its measuring device observed last (`own_release`), over the windows of its newest reading."""
    return _usage(known.windows, own_release(known, now, fable=fable), now, fable)


def own_release(
    known: Known, now: datetime, *, fable: bool = False, family: str | None = None, blocked: bool = True
) -> datetime | None:
    """The release of a subscription by the rule of `subscription_state` with the limit its measuring device observed
    last (None while it is usable); `family` counts the week of that model family (ADR-641 section 6). The limit the hub
    keeps centrally for it (`agent_hub.models.limits`, ADR-818 section 6: a streak of `429` answers of its sessions, a
    `401`/`403` that blocks it) counts like the observed one: the later release of both. Without `blocked` a block of
    the record does not count: the release besides the block, which the decision and the model picker read next to the
    block itself (`agent_hub.models.access.own_step`, `own_refusal`) - "My subscriptions" shows the block."""
    windows, limited = known.windows, known.record in known.observed
    until = known.observed.get(known.record)
    found = [subscription_state(windows, now, limited=limited, until=until, fable=fable, family=family)]
    central = limits.state([item for item in known.held if blocked or item.kind != limits.BLOCKED])
    if central is not None:
        found.append(subscription_state(windows, now, limited=True, until=central.until, fable=fable, family=family))
    releases = [release for release in found if release is not None]
    return max(releases) if releases else None


def further_usage(
    windows: list[dict[str, Any]], now: datetime, limit: limits.Limit | None, *, fable: bool = False
) -> dict[str, Any]:
    """`state` (with `fable` `fable_state`) of a subscription with the limit the hub keeps centrally for it
    (`limit`: `agent_hub.models.limits.state` of its record ID, ADR-818 section 6; None: none holds):
    `subscription_usage`, not usable while a limit holds - until its end, for a block without a known release. "My
    subscriptions", the course of its figure and the decision of a session's model access read this one state."""
    until = None if limit is None else limit.until
    release = subscription_state(windows, now, limited=limit is not None, until=until, fable=fable)
    return _usage(windows, release, now, fable)


def further_state(
    windows: list[dict[str, Any]] | None, now: datetime, limit: limits.Limit | None, *, fable: bool = False
) -> dict[str, Any] | None:
    """`further_usage` of a subscription whose reading may be missing (`windows` None): None while nothing is
    known of it - no reading and no limit -, else its state. A subscription the hub limits before any reading of it
    (a refused login, a streak of `429` answers) is not usable for the decision of a session's model access, so the
    page shows that state as well: the page and the decision read one state (ADR-818 section 6)."""
    if windows is None and limit is None:
        return None
    return further_usage(windows or [], now, limit, fable=fable)


def unopened(value: dict[str, Any] | None) -> dict[str, Any]:
    """The state of a further login of the second program no device of its organization runs sessions on
    (`agent_hub.subscriptions.shared.Shared.opened`, ADR-1882) from its state by `further_state`: not usable, with no
    known release, like a subscription its provider blocked - whatever its reading says and also without one."""
    return {"usable": False, "binding": None if value is None else value["binding"], "release": None}


def unread(value: dict[str, Any] | None, reading: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The state a list shows of a subscription with its newest `reading`: one whose reading the provider refused is
    not usable, with no known release, because nothing says what is left of it (ADR-1892 section 6f). A state that is
    not usable for another reason stays as it is. The access decision does not read this state: there such a record has
    no figure and ranks last (ADR-818 section 4), and its need for a login excludes it."""
    if value is None or reading is None or not reading["unreadable"] or not value["usable"]:
        return value
    return {"usable": False, "binding": None, "release": None}


def _own(connection: Connection, user: UUID) -> dict[str, Any]:
    """The `own` part: the windows, since when it is not readable and the latest observed limit."""
    record = ownuse.unnamed(connection, user, SUBSCRIPTION)
    windows, unreadable = quota_state(connection, record)
    limit = connection.execute(
        "SELECT at, until, readable FROM hub.subscription_limit WHERE credential_id = %s", (record,)
    ).fetchone()
    return {
        "windows": windows,
        "unreadable": None if unreadable is None else {"since": format_time(unreadable)},
        "limited": None
        if limit is None
        else {"at": format_time(limit[0]), "until": _when(limit[1]), "readable": limit[2]},
    }


def operator_entry(entry: dict[str, Any], now: datetime) -> dict[str, Any]:
    """One token file of a device's snapshot as `operator.subscriptions` names it at `now` (module docstring); also the
    entry of its history sample (`agent_hub.subscriptions.history`, at its measurement time)."""
    fullest = binding_window(entry["windows"], now)
    # for Fable the fullest of the 5 hours, the week and the week of Fable: Fable use counts in all three (the week of
    # Fable is a cap inside the week, 2026-12-02), so the general week limits it as much as its own
    fable = binding_window(entry["windows"], now, fable=True)
    fable_release = subscription_state(entry["windows"], now, fable=True)
    # what the page shows of it, by the hub (owner rule 2026-12-10: the client computes no figure): what is left of
    # its fullest window at `now`, and the time it is usable again (exhausted: the device's release) or the reset
    exhausted = entry["state"] == "exhausted" and entry["until"] is not None
    return {
        "label": entry["name"],
        "state": entry["state"],
        "readable": entry["readable"],
        "used_percent": None if fullest is None else fullest["used_percent"],
        "free_percent": None if fullest is None else max(0.0, FULL - float(fullest["used_percent"])),
        "release_at": entry["until"] if exhausted else None if fullest is None else fullest["resets_at"],
        "resets_at": None if fullest is None else fullest["resets_at"],
        "limited_at": entry["limited_at"],
        "until": entry["until"],
        "fetched_at": entry["fetched_at"],
        "fable": {
            "used_percent": None if fable is None else fable["used_percent"],
            "resets_at": None if fable is None else fable["resets_at"],
            "release": _when(fable_release),
        },
    }


OPERATOR_DEVICES = (
    "SELECT d.id FROM hub.device d JOIN hub.org_member m ON m.org_id = %s AND m.principal_id = d.id"
    " AND m.removed_seq IS NULL WHERE d.kind = 'platform' AND d.state = 'active'"
)
"""The active platform devices that are active members of an organization: whose token files it is granted."""


PARTS = ("subscriptions",)
"""The list of the answer a request with `part` reads page by page; the own windows have their pages in
`GET /v1/me/quotas`."""


def _operator_page(
    connection: Connection, org: UUID | None, now: datetime, wanted: ordered.Wanted
) -> ordered.Page[dict[str, Any]]:
    """One page of `operator.subscriptions` of the granted organization `org` (None: none is granted) in the order of
    `operator_files`. The database counts the files of every device; the snapshots are decoded for the devices of the
    page alone, and so are the limits the hub keeps (ADR-1191). `connection` holds one snapshot."""
    after = None if wanted.before is None else ordered.parsed(wanted.before, (str, str))
    counted = [] if org is None else connection.execute(_REPORTED_COUNTS, (org,)).fetchall()
    asked: list[str] = []
    held = 0
    for device, files in counted:
        if held > wanted.limit:
            break
        if files and (after is None or device >= after[0]):
            asked.append(device)
            held += files if after is None or device > after[0] else 0
    found = _sorted_files(connection.execute(_REPORTED_OF, (asked,)).fetchall()) if asked else []
    behind = [(device, entry) for device, entry in found if after is None or (device, entry["name"]) > after]
    kept, more = paging.cut(behind, wanted.limit)
    following = ordered.cursor((kept[-1][0], kept[-1][1]["name"])) if more else None
    entries = limited_files(connection, [entry for _device, entry in kept], now)
    total = sum(files for _device, files in counted)
    return ordered.Page([operator_entry(entry, now) for entry in entries], following, total)


_REPORTED_COUNTS = (
    "SELECT q.device_id::text, jsonb_array_length(q.snapshot) FROM hub.operator_quota q"
    f" WHERE q.device_id IN ({OPERATOR_DEVICES}) ORDER BY q.device_id"
)
"""How many token files each device of an organization reported (`_reported`)."""
_REPORTED_OF = (
    "SELECT q.device_id, q.snapshot FROM hub.operator_quota q WHERE q.device_id = ANY(%s::uuid[]) ORDER BY q.device_id"
)
"""The newest snapshots of some devices."""


def _reported(connection: Connection, org: UUID) -> list[tuple[str, dict[str, Any]]]:
    """The token files of the newest snapshots, each with its device, ordered by device and name."""
    rows = connection.execute(
        "SELECT q.device_id, q.snapshot FROM hub.operator_quota q"
        f" WHERE q.device_id IN ({OPERATOR_DEVICES}) ORDER BY q.device_id",
        (org,),
    ).fetchall()
    return _sorted_files(rows)


def _sorted_files(rows: list[tuple[UUID, list[dict[str, Any]]]]) -> list[tuple[str, dict[str, Any]]]:
    """The token files of snapshots that come by device, each with its device, by device and name."""
    return [
        (str(device), entry) for device, snapshot in rows for entry in sorted(snapshot, key=lambda entry: entry["name"])
    ]


def operator_files(connection: Connection, org: UUID, now: datetime) -> list[dict[str, Any]]:
    """The token files of the newest snapshots of the platform devices whose files the organization is granted, as
    the devices reported them (`name`, `state`, `windows`, `until`, ...), ordered by device and name, each with the
    limit the hub keeps centrally for its label at `now` (`limited_files`)."""
    return limited_files(connection, [entry for _device, entry in _reported(connection, org)], now)


def whole_used_up(windows: list[dict[str, Any]], now: datetime) -> tuple[bool, datetime | None]:
    """Whether a reading shows the whole subscription used up, and until when: by `subscription_state` without a
    family (a window of the whole subscription at 100 % or more, released when the last of them resets), None for an
    unknown release (such a window without a known reset). A week per model never counts."""
    release = subscription_state(windows, now)
    return release is not None, None if release is None or release <= now else release


def used_up_file(entry: dict[str, Any], now: datetime) -> dict[str, Any]:
    """A token file its device calls usable whose reading shows it used up (`whole_used_up`) is `exhausted` - decided
    by the hub from the windows, not by the device's state, which knows no exhaustion
    (`agent_runner.model.operator.STATES`): until its release, or with an unknown release (`until` null). Every other
    entry is returned as it is."""
    if entry["state"] != "usable":
        return entry
    used, release = whole_used_up(entry["windows"], now)
    if not used:
        return entry
    return {**entry, "state": limits.EXHAUSTED, "until": _when(release)}


def limited_files(connection: Connection, entries: list[dict[str, Any]], now: datetime) -> list[dict[str, Any]]:
    """Token files as their devices reported them, with the state their windows give them (`used_up_file`) and the
    limit the hub keeps centrally for each label (`agent_hub.models.limits.state`, ADR-818 section 6), so every
    reader sees one state: a blocked label is `blocked`; a used-up one `exhausted` until the later of the windows'
    and the hub's release (a release nobody knows stays unknown); a deferred one `deferred` until the end of the hub's
    deferral while it is usable otherwise (a start with nothing else waits for that end,
    `agent_hub.models.access.pool`). A file its device cannot read stays `ignored`."""
    held = limits.states(connection, [limits.operator_key(entry["name"]) for entry in entries], now)
    found = []
    for reported in entries:
        entry = used_up_file(reported, now)
        limit = held.get(limits.operator_key(entry["name"]))
        if limit is None or entry["state"] == "ignored":
            found.append(entry)
        elif limit.kind == limits.BLOCKED:
            found.append({**entry, "state": limits.BLOCKED})
        elif limit.kind == limits.DEFERRED:
            deferred = {**entry, "state": limits.DEFERRED, "until": _when(limit.until)}
            found.append(deferred if entry["state"] == "usable" else entry)
        elif entry["state"] == limits.BLOCKED:
            found.append(entry)
        else:
            unknown = entry["state"] == limits.EXHAUSTED and entry["until"] is None
            later = entry["until"] is not None and limit.until is not None and parse_time(entry["until"]) > limit.until
            until = entry["until"] if unknown or later else _when(limit.until)
            limited_at = entry["limited_at"] or format_time(limit.at)
            found.append({**entry, "state": limits.EXHAUSTED, "until": until, "limited_at": limited_at})
    return found


def operator_subscriptions(connection: Connection, org: UUID, now: datetime) -> list[dict[str, Any]]:
    """`operator.subscriptions` of a granted organization at `now`; also the token files of the figures of "My
    subscriptions" (`agent_hub.subscriptions.summary`)."""
    return [operator_entry(entry, now) for entry in operator_files(connection, org, now)]


def _named(entries: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The token files of an answer, each with its `provider` (`PROVIDER`)."""
    return [{**entry, "provider": PROVIDER} for entry in entries]


def platform_available(connection: Connection, org: UUID, now: datetime, window: int) -> bool:
    """`platform.available` of the answer (module docstring)."""
    row = connection.execute(
        "SELECT EXISTS (SELECT 1 FROM hub.org_member m JOIN hub.device d ON d.id = m.principal_id"
        " AND d.kind = 'platform' AND d.state = 'active' JOIN hub.device_presence p ON p.device_id = d.id"
        " AND p.disconnected_at IS NULL AND p.last_heartbeat_at > %s WHERE m.org_id = %s AND m.removed_seq IS NULL)"
        " OR EXISTS (SELECT 1 FROM hub.dfx_key WHERE org_id = %s AND envelope IS NOT NULL AND revoked_at IS NULL)",
        (now - timedelta(seconds=window), org, org),
    ).fetchone()
    return bool(row is not None and row[0])


def org_quotas(
    connection: Connection,
    org: UUID,
    user: UUID,
    *,
    now: datetime,
    window: int,
    platform: PlatformState | None,
    admin: bool = False,
    wanted: ordered.Wanted | None = None,
) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/quotas` (module docstring); `wanted`: the request of `limit`, `part` and
    `before`. For the owner of an admin's private organization
    while the switch `admin_private_accesses` is on (`admin`, ADR-1907) the operator's subscriptions are granted when
    one of the organizations its sessions are served for is granted (`shared.admin_orgs`, the first granted one's
    snapshots), as the decision places its sessions; never the other way, and nobody else's answer changes. While the
    rule names such organizations the answer says whether they serve it (`admin_private`: `state` `served`, or
    `withheld` while its candidates exceed the volume bound `bound`, `shared.ADMIN_PRIVATE_LIMIT`; then nothing of
    theirs counts here); every other answer stays as before."""
    reading = admin_reading(connection, org, user, on=admin)
    served = [org, *(UUID(found) for found in reading.orgs)]
    granted_to = [found for found in served if platform is not None and platform.operator_subscribed(str(found))]
    granted = bool(granted_to)
    if wanted is not None:
        page = _operator_page(connection, granted_to[0] if granted else None, now, wanted)
        if wanted.part is not None:
            return {"part": wanted.part, "subscriptions": _named(page.rows), **page.extra()}
        own = _own(connection, user)
        own = {**own, "windows": own["windows"][: wanted.limit], "windows_total": len(own["windows"])}
        operator = {"granted": granted, "subscriptions": _named(page.rows), "subscriptions_total": page.total}
    else:
        own = _own(connection, user)
        files = operator_subscriptions(connection, granted_to[0], now) if granted else []
        operator = {"granted": granted, "subscriptions": _named(files)}
    answer: dict[str, Any] = {
        "own": own,
        "operator": operator,
        "platform": {"available": platform_available(connection, org, now, window)},
    }
    if reading.paired:
        answer["admin_private"] = {
            "state": "withheld" if reading.withheld else "served",
            "bound": ADMIN_PRIVATE_LIMIT,
        }
    return answer
