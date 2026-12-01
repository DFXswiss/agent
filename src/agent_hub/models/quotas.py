"""`GET /v1/orgs/{org}/quotas`: the model access of an organization as far as readable (ADR-081 section 6, KOR-50).

`org_quotas(connection, org, user, now=..., window=..., platform=...)` answers, for a member of the org (the caller
checks `org:member`):

- `own`: the caller's own subscription - its quota windows (as `GET /v1/me/quotas`), since when it refuses the read
  (`unreadable`) and the latest observed limit (`limited`, `hub.quota_limit`).
- `operator`: `granted` when the verified platform log grants the organization the operator's subscriptions (the
  latest `org_operator_subscriptions`, ADR-079); only then `subscriptions`: the newest snapshot of every active
  platform device that is an active member of the organization (`hub.operator_quota`), ordered by device and name.
  `used_percent` / `resets_at` are those of the subscription's fullest window of the whole subscription
  (`five_hour`, `seven_day`; per-model windows do not count, ADR-081 section 2); null without one. `fable`: for
  using Fable only (ADR-091 section 3a) the fullest of the factors - the 5 hours and the week of Fable, never the week
  of all models - and `release`, the time the last of the 5 hours, the week and the week of Fable at 100 % or more
  resets (`subscription_state` with `fable`: a used-up week of all models blocks Fable; null while none is used up).
- `platform.available`: an online, active platform device is an active member of the organization, or one of the
  organization's devices holds a live per-device DFX key.
- `summary`: over the listed subscriptions - the own one (when the caller has any record of it: windows, an
  unreadable mark or a limit) and the operator's. The own subscription is exhausted while its latest limit has no
  release time or one in the future, or a window of the whole subscription reads at least 100 % with a reset in the
  future (`subscription_state`); an operator subscription by its state (`usable` and `exhausted` count, the others
  not). `next_release` is the earliest future release time of the exhausted ones.

The rule for one subscription is shared with `GET /v1/me/subscriptions` (ADR-091 section 3), which names it for every
subscription record of the caller (`subscription_usage`, `own_usage`; there always over the windows the record's
reading shows, for the own subscription those of the newest measuring device with its latest limit):

- `binding_window(windows, now)`: the window that binds a subscription now - of its whole windows the one with the
  highest use, a window whose reset has passed counting 0 (it is free again), the week on a tie.
- `subscription_state(windows, now, ...)`: None while it is usable, else its release (above).

The same rule with `fable=True` is the state for using Fable only (the switch "Fable" of "My subscriptions", ADR-091
section 3a): the counted windows are the 5 hours, the week and the week of Fable (`weekly:<model>` whose model names
Fable, `is_fable`) - Fable use counts in all three, so the one with the highest use binds, the week of Fable on a tie
(then the week); any of them at 100 % or more with a reset in the future - or without a known reset - exhausts the
subscription for Fable. A reading without a week of Fable counts its 5 hours and week only.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.log.platform import PlatformState
from agent_hub.usage.routes import quota_rows

Connection = psycopg.Connection[Any]
WHOLE = ("five_hour", "seven_day")
FULL = 100.0
MODEL_WEEK = "weekly:"
FABLE = "fable"


def _when(value: datetime | None) -> str | None:
    return None if value is None else format_time(value)


def is_fable(window: str) -> bool:
    """A week per model whose model names Fable (`weekly:Fable`, `weekly:claude-fable-5-2`, ...)."""
    return window.startswith(MODEL_WEEK) and FABLE in window[len(MODEL_WEEK) :].lower()


def _counted(window: str, fable: bool) -> bool:
    return window in WHOLE or (fable and is_fable(window))


def _rank(window: str) -> int:
    """The order on a tie: the week of Fable, then the week, then the 5 hours."""
    return 2 if is_fable(window) else 1 if window == "seven_day" else 0


def _used_now(window: dict[str, Any], now: datetime) -> float:
    """The use of a window at `now`: 0 once its reset has passed."""
    resets = window["resets_at"]
    return 0 if resets is not None and parse_time(resets) <= now else window["used_percent"]


def binding_window(windows: list[dict[str, Any]], now: datetime, *, fable: bool = False) -> dict[str, Any] | None:
    """The window of the whole subscription (with `fable` also the week of Fable) that binds it now (module docstring),
    with its use at `now`; None without one. A window per model binds only its model (ADR-081 section 2)."""
    counted = [window for window in windows if _counted(window["window"], fable)]
    found = max(counted, key=lambda window: (_used_now(window, now), _rank(window["window"])), default=None)
    return None if found is None else {**found, "used_percent": _used_now(found, now)}


def subscription_state(
    windows: list[dict[str, Any]],
    now: datetime,
    *,
    limited: bool = False,
    until: datetime | None = None,
    fable: bool = False,
) -> datetime | None:
    """None while a subscription is usable, else its release (module docstring): a counted window (with `fable` also
    the week of Fable) at 100 % or more with a reset in the future (released when the last of them resets), or a latest
    limit (`limited`) without a release (`until`, then `now`) or with one in the future. With `fable` a used-up window
    without a known reset blocks too, and then the release is unknown (`now`, shown as none) whatever the others
    reset."""
    used_up = [window for window in windows if _counted(window["window"], fable) and window["used_percent"] >= FULL]
    if fable and any(window["resets_at"] is None for window in used_up):
        # it blocks for an unknown time: a later reset of another used-up window is no release
        return now
    releases = [
        moment
        for moment in (parse_time(window["resets_at"]) for window in used_up if window["resets_at"] is not None)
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
    """`state` (with `fable` `fable_state`) of a further subscription in `GET /v1/me/subscriptions`: whether it is
    usable, its binding window and the release of an exhausted one (null when unknown)."""
    return _usage(windows, subscription_state(windows, now, fable=fable), now, fable)


def own_usage(
    connection: Connection, user: UUID, windows: list[dict[str, Any]], now: datetime, *, fable: bool = False
) -> dict[str, Any]:
    """The same `state` (with `fable` `fable_state`) of the caller's own (primary) subscription, by the rule the
    `summary` counts with (with its latest limit), over `windows`: those its reading in `GET /v1/me/subscriptions`
    shows (the newest measuring device's, `agent_hub.subscriptions.store`), so that its binding window and release
    never come from a stale row of another device."""
    limit = connection.execute("SELECT until FROM hub.quota_limit WHERE owner_id = %s", (user,)).fetchone()
    release = subscription_state(
        windows, now, limited=limit is not None, until=None if limit is None else limit[0], fable=fable
    )
    return _usage(windows, release, now, fable)


def _own(connection: Connection, user: UUID, now: datetime) -> tuple[dict[str, Any], datetime | bool | None]:
    """The `own` part and its state: False (no record), None (usable) or the release time (exhausted)."""
    windows = quota_rows(connection, user)
    unreadable = connection.execute("SELECT since FROM hub.quota_unreadable WHERE owner_id = %s", (user,)).fetchone()
    limit = connection.execute(
        "SELECT at, until, readable FROM hub.quota_limit WHERE owner_id = %s", (user,)
    ).fetchone()
    part = {
        "windows": windows,
        "unreadable": None if unreadable is None else {"since": format_time(unreadable[0])},
        "limited": None
        if limit is None
        else {"at": format_time(limit[0]), "until": _when(limit[1]), "readable": limit[2]},
    }
    if not windows and unreadable is None and limit is None:
        return part, False
    return part, subscription_state(windows, now, limited=limit is not None, until=None if limit is None else limit[1])


def _subscriptions(connection: Connection, org: UUID, now: datetime) -> list[dict[str, Any]]:
    rows = connection.execute(
        "SELECT q.snapshot FROM hub.operator_quota q JOIN hub.device d ON d.id = q.device_id AND d.kind = 'platform'"
        " AND d.state = 'active' JOIN hub.org_member m ON m.org_id = %s AND m.principal_id = d.id"
        " AND m.removed_seq IS NULL ORDER BY d.id",
        (org,),
    ).fetchall()
    found = []
    for (snapshot,) in rows:
        for entry in sorted(snapshot, key=lambda entry: entry["name"]):
            fullest = binding_window(entry["windows"], now)
            # for Fable the factors are the 5 hours and the week of Fable; the week of all models only blocks (release)
            factors = [window for window in entry["windows"] if window["window"] != "seven_day"]
            fable = binding_window(factors, now, fable=True)
            fable_release = subscription_state(entry["windows"], now, fable=True)
            found.append(
                {
                    "label": entry["name"],
                    "state": entry["state"],
                    "readable": entry["readable"],
                    "used_percent": None if fullest is None else fullest["used_percent"],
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
            )
    return found


def _platform(connection: Connection, org: UUID, now: datetime, window: int) -> bool:
    row = connection.execute(
        "SELECT EXISTS (SELECT 1 FROM hub.org_member m JOIN hub.device d ON d.id = m.principal_id"
        " AND d.kind = 'platform' AND d.state = 'active' JOIN hub.device_presence p ON p.device_id = d.id"
        " AND p.last_heartbeat_at > %s WHERE m.org_id = %s AND m.removed_seq IS NULL)"
        " OR EXISTS (SELECT 1 FROM hub.dfx_key WHERE org_id = %s AND envelope IS NOT NULL AND revoked_at IS NULL)",
        (now - timedelta(seconds=window), org, org),
    ).fetchone()
    return bool(row is not None and row[0])


def org_quotas(
    connection: Connection, org: UUID, user: UUID, *, now: datetime, window: int, platform: PlatformState | None
) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/quotas` (module docstring)."""
    own, own_state = _own(connection, user, now)
    granted = platform is not None and platform.operator_subscribed(str(org))
    subscriptions = _subscriptions(connection, org, now) if granted else []
    usable = 1 if own_state is None else 0
    releases: list[datetime] = []
    if isinstance(own_state, datetime):
        releases.append(own_state)
    exhausted = len(releases)
    for entry in subscriptions:
        if entry["state"] == "usable":
            usable += 1
        elif entry["state"] == "exhausted":
            exhausted += 1
            if entry["until"] is not None:
                releases.append(parse_time(entry["until"]))
    future = [moment for moment in releases if moment > now]
    return {
        "own": own,
        "operator": {"granted": granted, "subscriptions": subscriptions},
        "platform": {"available": _platform(connection, org, now, window)},
        "summary": {
            "usable": usable,
            "exhausted": exhausted,
            "next_release": _when(min(future)) if future else None,
        },
    }
