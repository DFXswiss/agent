"""`GET /v1/orgs/{org}/quotas`: the model access of an organization as far as readable (ADR-081 section 6, KOR-50).

`org_quotas(connection, org, user, now=..., window=..., platform=...)` answers, for a member of the org (the caller
checks `org:member`):

- `own`: the caller's own subscriptions. `subscriptions` names every one by its record ID, of every provider in one form:
  its quota windows, since when it refuses the read (`unreadable`) and its latest observed limit (`limited`,
  `hub.subscription_limit`), as `GET /v1/me/quotas` (`agent_hub.subscriptions.ownquotas`, ADR-1892 section 6i). The same
  three fields beside the list stay for older clients: of the one record a form without an ID means (section 6g).
- `operator`: `granted` when the verified platform log grants the organization the operator's subscriptions (the
  latest `org_operator_subscriptions`, ADR-079): the further subscriptions its owner released for the pool then serve
  its sessions (`agent_hub.subscriptions.shared`). `subscriptions` is always empty: it listed the token files of the
  platform devices, which are no subscriptions any more (ADR-538, amended 2026-12-27), and stays for older clients.
- `platform.available`: an online, active platform device is an active member of the organization, or one of the
  organization's devices holds a live per-device DFX key.

With `limit` at most that many of `own.windows` with `windows_total` and of `own.subscriptions` with
`own.subscriptions_total`, and `operator.subscriptions_total`; with `part=subscriptions` the page of the operator's
subscriptions alone with `next_before` and `total`: empty like the list, so both totals of it are 0.

There is no count here (ADR-091 section 3b): the one count of the subscriptions is the hub's `GET
/v1/me/subscriptions/summary` (`agent_hub.subscriptions.summary`, ADR-091 section 3e), over every own subscription, by
the states below.

The rule for one subscription is shared with `GET /v1/me/subscriptions` (ADR-091 section 3), which names it for every
subscription record of the caller (`subscription_usage`, `own_usage`; there always over the windows the record's
reading shows, for the own subscription with its latest limit):

- `binding_window(windows, now)`: the window that binds a subscription now - of its whole windows the one with the
  highest use, a window whose reset has passed counting 0 (it is free again), the week on a tie.
- `subscription_state(windows, now, ...)`: None while it is usable, else its release: it is exhausted while a window
  of the whole subscription reads at least 100 % with a reset in the future (released when the last of them resets)
  or without a known reset (then for an unknown time), or its latest limit has no release time or one in the future.

The same rule with `fable=True` is the state for using Fable only (the switch "Fable" of "My subscriptions", ADR-091
section 3a): the counted windows are the 5 hours, the week and the week of Fable (`weekly:<model>` whose model names
Fable, `is_fable`) - Fable use counts in all three, so the one with the highest use binds, the week of Fable on a tie
(then the week); any of them at 100 % or more with a reset in the future - or without a known reset - exhausts the
subscription for Fable. A reading without a week of Fable counts its 5 hours and week only.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from functools import lru_cache
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.events import ordered
from agent_hub.log.platform import PlatformState
from agent_hub.models import limits
from agent_hub.subscriptions.ownquotas import limited_of, own_quotas
from agent_hub.subscriptions.reported import kind_of
from agent_hub.subscriptions.shared import ADMIN_PRIVATE_LIMIT, admin_reading
from agent_hub.usage.routes import quota_state

Connection = psycopg.Connection[Any]
WHOLE = ("five_hour", "seven_day")
FULL = 100.0
OWN_LIMIT = (
    "SELECT l.at, l.until, l.readable FROM hub.credential c JOIN hub.subscription_limit l ON l.credential_id = c.id"
    " WHERE c.owner_id = %s AND c.kind = %s AND c.is_primary"
)
"""The latest observed limit of an owner's own subscription: by the index `credential_owner_primary`, then the primary
key of the limits."""
MODEL_WEEK = "weekly:"
FABLE = "fable"
FAMILIES = (FABLE, "opus", "sonnet", "haiku")
"""The model families a week per model can count for (ADR-641 section 6)."""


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
    """`state` (with `fable` `fable_state`) of a further subscription in `GET /v1/me/subscriptions`: whether it is
    usable, its binding window and the release of an exhausted one (null when unknown)."""
    return _usage(windows, subscription_state(windows, now, fable=fable), now, fable)


def own_usage(
    connection: Connection,
    user: UUID,
    windows: list[dict[str, Any]],
    now: datetime,
    *,
    fable: bool = False,
    held: Sequence[limits.Limit] | None = None,
) -> dict[str, Any]:
    """The same `state` (with `fable` `fable_state`) of the caller's own (primary) subscription, by the same rule
    (with its latest limit), over `windows`: those its reading in `GET /v1/me/subscriptions`
    shows (`agent_hub.subscriptions.store`). `held`: as in `own_release`."""
    release = own_release(connection, user, windows, now, fable=fable, held=held)
    return _usage(windows, release, now, fable)


def own_release(
    connection: Connection,
    user: UUID,
    windows: list[dict[str, Any]],
    now: datetime,
    *,
    fable: bool = False,
    family: str | None = None,
    blocked: bool = True,
    held: Sequence[limits.Limit] | None = None,
    program: str | None = None,
) -> datetime | None:
    """The release of the caller's own subscription by the rule of `subscription_state` with its latest limit (None
    while it is usable); `family` counts the week of that model family (ADR-641 section 6). The limit the hub keeps
    centrally for it (`agent_hub.models.limits`, ADR-818 section 6: a streak of `429` answers of its sessions, a
    `401`/`403` that blocks it) counts like the one its measuring device reported: the later release of both.
    Without `blocked` a block of the record does not count: the release besides the block, which the decision and the
    model picker read next to the block itself (`agent_hub.models.access.own_step`, `own_refusal`) - "My
    subscriptions" shows the block. `held`: the limits that hold for the record, when the caller read them already
    (`limits.active` of its ID, else `limits.of_own`). `program`: the provider family of a further agent program whose
    subscription `windows` are of; no device reports an observed limit of it."""
    limit = connection.execute(OWN_LIMIT, (user, kind_of(None))).fetchone() if program is None else None
    until = None if limit is None else limit[1]
    found = [subscription_state(windows, now, limited=limit is not None, until=until, fable=fable, family=family)]
    kept = limits.of_own(connection, user, kind_of(program), now) if held is None else held
    central = limits.state([item for item in kept if blocked or item.kind != limits.BLOCKED])
    if central is not None:
        found.append(subscription_state(windows, now, limited=True, until=central.until, fable=fable, family=family))
    releases = [release for release in found if release is not None]
    return max(releases) if releases else None


def further_usage(
    windows: list[dict[str, Any]], now: datetime, limit: limits.Limit | None, *, fable: bool = False
) -> dict[str, Any]:
    """`state` (with `fable` `fable_state`) of a further subscription with the limit the hub keeps centrally for it
    (`limit`: `agent_hub.models.limits.state` of its record ID, ADR-818 section 6; None: none holds):
    `subscription_usage`, not usable while a limit holds - until its end, for a block without a known release. "My
    subscriptions", the course of its figure and the decision of a session's model access read this one state."""
    until = None if limit is None else limit.until
    release = subscription_state(windows, now, limited=limit is not None, until=until, fable=fable)
    return _usage(windows, release, now, fable)


def further_state(
    windows: list[dict[str, Any]] | None, now: datetime, limit: limits.Limit | None, *, fable: bool = False
) -> dict[str, Any] | None:
    """`further_usage` of a further subscription whose reading may be missing (`windows` None): None while nothing is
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


def _own(connection: Connection, user: UUID, kinds: Sequence[str]) -> dict[str, Any]:
    """The `own` part: every own subscription by its ID, and the fields of before for the one a form without an ID
    means."""
    windows, unreadable = quota_state(connection, user)
    limit = connection.execute(OWN_LIMIT, (user, kind_of(None))).fetchone()
    return {
        "windows": windows,
        "unreadable": None if unreadable is None else {"since": format_time(unreadable)},
        "limited": None if limit is None else limited_of(*limit),
        "subscriptions": own_quotas(connection, user, kinds),
    }


PARTS = ("subscriptions",)
"""The list of the answer a request with `part` reads page by page, always empty (module docstring); the own windows
have their pages in `GET /v1/me/quotas`, and the own subscriptions come whole without `limit`."""


def whole_used_up(windows: list[dict[str, Any]], now: datetime) -> tuple[bool, datetime | None]:
    """Whether a reading shows the whole subscription used up, and until when: by `subscription_state` without a
    family (a window of the whole subscription at 100 % or more, released when the last of them resets), None for an
    unknown release (such a window without a known reset). A week per model never counts."""
    release = subscription_state(windows, now)
    return release is not None, None if release is None or release <= now else release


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
    kinds: Sequence[str],
    admin: bool = False,
    wanted: ordered.Wanted | None = None,
) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/quotas` (module docstring); `kinds`: the kinds of subscriptions the hub serves
    (`usage.polling.subscription_kinds`); `wanted`: the request of `limit`, `part` and `before`. For the owner of an
    admin's private organization while the switch `admin_private_accesses` is on (`admin`, ADR-1907) the operator's
    subscriptions are granted when one of the organizations its sessions are served for is granted
    (`shared.admin_orgs`), as the decision places its sessions; never the other way, and nobody else's answer changes.
    While the rule names such organizations the answer says whether they serve it (`admin_private`: `state` `served`, or
    `withheld` while its candidates exceed the volume bound `bound`, `shared.ADMIN_PRIVATE_LIMIT`; then nothing of
    theirs counts here); every other answer stays as before."""
    reading = admin_reading(connection, org, user, on=admin)
    served = [org, *(UUID(found) for found in reading.orgs)]
    granted = platform is not None and any(platform.operator_subscribed(str(found)) for found in served)
    if wanted is not None and wanted.part is not None:
        if wanted.before is not None:
            ordered.parsed(wanted.before, (str, str))  # one no hub wrote stays `400 request_invalid`
        return {"part": wanted.part, "subscriptions": [], **ordered.Page([], None, 0).extra()}
    own = _own(connection, user, kinds)
    operator: dict[str, Any] = {"granted": granted, "subscriptions": []}
    if wanted is not None:
        lists = ("windows", "subscriptions")
        own |= {f"{name}_total": len(own[name]) for name in lists} | {name: own[name][: wanted.limit] for name in lists}
        operator["subscriptions_total"] = 0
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
