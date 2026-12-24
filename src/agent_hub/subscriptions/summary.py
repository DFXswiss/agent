"""The figures of "My subscriptions", computed once (ADR-091 sections 3, 3b-3d as of 2026-12-04; 03-api.md section
4.8): `GET /v1/me/subscriptions/summary`.

The page "My subscriptions" (`web/src/ui/screens/subscriptions/SubscriptionsScreen.tsx`) and the agent tool
(`agent-platform subscriptions summary`, the line of `subscriptions list`, `subscriptions history`) show these figures
as they are; neither computes one of its own (2026-12-04: "Ich erwarte nicht von dir, dass du das berechnest. Ich
erwarte von dir, dass du das nachguckst.").

**The rows.** Every subscription record of the caller (`store.rows_for`: its newest reading, `state` and `fable_state`)
and, for the holder of the platform role `operator`, the token files of the organizations the caller is an active member
of and the verified platform log grants the operator's subscriptions (`operator_subscriptions` of
`agent_hub.models.quotas`, once per label: the newest read wins, on a tie the first organization by ID). Whether a
record verifies is the hub's own verdict from the database (`agent_hub.subscriptions.verdict`, owner rule 2026-12-10:
"Das Frontend zeigt an, was in der Datenbank steht."): one that does not is "not verifiable", never usable, in no
figure. What a client could open or load changes no figure: the query parameters `skip` and `unloaded` of older clients
are accepted and ignored. One input of the client stays (an open case of the rule, PR 898: it needs a change of what
is stored sealed):

- `names`: `<id>:<key>` per record with a name, `key` the first 16 hex digits of the SHA-256 of the name in lower case
  (`name_key`). A token file whose label has the same key is that subscription: the record keeps its row, with the
  file's reading when it has none of its own, and the file is not listed again. The clients send keys only for the
  holder of the role `operator` with a granted organization, the only one with token files; the names stay sealed: the
  hub learns a name only by guessing it.

Beside them every subscription of another owner the caller's sessions may use (ADR-703: the operator's pool, an
organization's share; `agent_hub.subscriptions.shared.usable_by`, the scope of `shared` in `GET /v1/me/subscriptions`,
every one, ADR-788): source `shared`, by its ID, category `workspace`, its newest reading and the hub's states by the
rule of a further subscription - figures only, never its owner, its name or the measuring device.

A record's category is that of its use (`workspace`: the primary record, a record whose mirrored use -
`subscription_use`, ADR-090 section 3 - names the pool or an organization, a record that does not verify; `view`:
measure only); a token file is `workspace` (the pool uses it). Every subscription is one of Claude (`PROVIDER`),
except the one below.

While the switch `multi_agent` is on (`agent_hub.features`, the route decides) the caller's own subscription login of
the second agent program is a row as well (`program_rows`, source `program`): by its record's ID, provider its
family, category `workspace`, the newest reading the hub keeps of it and the hub's state and block under the family's
own key (`own:<family>:<owner>`), its need in `program`. The totals, the preview and the course group the rows by
category and provider (`groups`, a line per category and provider), so its figure never mixes into the line of Claude.
The organization's login of that family (ADR-1882 as amended on 2026-12-23: held like the organization's first-program
subscriptions, also after a person moved the own login there) is a row of the organization's subscriptions for every
member (`shared.usable_by` names it, `shared_rows` shows it with source `shared` and its family as the provider),
never a row of the person's own.

**One figure per subscription** (`account_free`): what is left is the product of the shares left of its counted
windows (the 5 hours and the week; a token file its fullest window; with "Fable" also the week of Fable, of the week and
the week of Fable only the fuller one, `factors`), 0 % while the hub's state counts it as not usable, and the time it
is usable again (the release) or its tightest counted window resets.

**Totals** (`totals`) per category (`sections`) and per category and provider (`groups`): the headline is the mean of
the figures of the subscriptions of the category (unreadable ones, ones without a reading and ones without a figure left
out, `subscriptions` says why), `usable` of `counted` ("usable now: x of y", never one only to look at or one that does
not verify), `unreadable`, `view_only`, `unverifiable` and the next release.

**Orders** (`orders`, "Sorted by", 2026-12-04): the rank of every subscription by the figure ascending and by when it
is usable again; subscriptions of one rank and the order by name are the client's (the names are sealed).

**Preview** (`preview`, ADR-091 section 3d): per line (category and provider) its value from now to 7 days later if
nothing more is used (`outlook`: a value changes only at the latest resets of the counted windows and the releases,
`changes`), when it reaches 50, 75 and 100 % (`milestones`) and the subscriptions that do not recover without an
action (`held`: refused by the provider, or not usable without any known end; per reason their number and their keys),
which leave the line just after now
(2026-12-12: the line stayed at about 92 % because they counted 0 % for ever). With `ahead` (seconds, only with a
span) the same preview as long as the chart's range comes as `ahead` (2026-12-04: "Wenn ich 24 Stunden auswähle, will
ich 24 Stunden links, 24 Stunden rechts."): the page draws it after the course, "now" in the middle of the axis; the
milestones keep the 7 days.

**Course** (`history`, ADR-091 section 3c, only with `since`, `step` and optionally `until`, the span of
`agent_hub.subscriptions.history.checked`): per line and step the total of the rows as they were at the step's end
(now for the step that holds now) with their newest measurement then (`sources`: each row's samples looked up by
bisection, `measured`; `course_charts` computes both variants from one lookup per step and a row's figure again only
where its sample or one of its `thresholds` changes), null for a step in which no subscription of the line was measured
in the step or at most `STALE_MS` before its end and for a step that starts after now. Each row's part of a step
depends only on the row's samples (`series_steps`), so the job `subscriptions.prepare_courses`
(`agent_hub.subscriptions.prepared`) keeps it per token file and per own record without a sample of another owner and
step of the web, and the request reads the parts of those rows (`agent_hub.subscriptions.courses`, `prepared_steps`)
with `prepared_at`, the oldest preparation it used (ADR-1191 section 4); every other row's parts it computes from the
row's samples as before (`live`: a subscription of another owner, a record named like a token file - folded as
`sources` folds it -, an own record with a sample of another owner or without a prepared series), and the lines from
all of them (`course_values`). The route reads in its transaction (`read`) and computes afterwards (`compute`).

**Requests** (`owner_requests`, once for both variants and in every answer, also one with `variant`): the keys of the
subscriptions that ask the caller to act (`owner_keys`) and their number, the figure "Action needed" of the page and
its list "Waiting for your login or check"; the tile "Needs a decision" counts by the same rule (`owner_requests`),
without the keys of the sealed names, so there a token file is never taken for the record of its name.

Every figure comes twice: `general` and `fable` (the switch "Fable" of the page, ADR-091 section 3a: on, only what is
left for Fable counts). With `variant` (SUB-VARIANT) only the one asked for is computed and the other one is null: the
page shows one at a time (06-web.md section 12.2a). Times are those of the hub's clock (`at`).

**The figure of an organization** (ADR-1148 section 1): beside the figure per viewer, the same headline "net free" of
`workspace` over the subscriptions the sessions of one organization may use - `org_rows` gives the rows, `org_figure`
the headline of a variant (`OrgFigure`, None without a figure). The rows are the further subscriptions the one rule
releases for the organization (`agent_hub.subscriptions.shared.released_in`: named by their use, or the operator's
pool while the verified platform log grants it), built by `shared_rows`, and, while the log grants it the operator's
subscriptions, the token files of `operator_subscriptions` (`file_row`, once per label by `newest_files`). No own
subscription of a member counts: it serves only its owner's sessions. No other module computes this figure.
"""

from __future__ import annotations

import gc
import hashlib
import re
import threading
from bisect import bisect_left
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from math import isnan, nan
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.credentials.records import MAX_SUBSCRIPTIONS
from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.errors import HubError
from agent_hub.log.platform import PlatformState
from agent_hub.models import limits
from agent_hub.models.quotas import further_state, is_fable, operator_subscriptions
from agent_hub.orgs.logs import member_orgs
from agent_hub.subscriptions import courses, history, orgowned
from agent_hub.subscriptions import verdict as verdict_rule
from agent_hub.subscriptions.shared import Shared, admin_orgs_of, released_in, usable_by
from agent_hub.subscriptions.store import (
    blocked_since,
    family_records,
    need_of,
    owner_records,
    readings_of,
    rows_for,
)
from agent_hub.subscriptions.usage import WINDOWS

Connection = psycopg.Connection[Any]
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
FULLEST = "fullest"
"""The window of a token file: its fullest window, the only one the hub names of it (KOR-50)."""
WHOLE = frozenset({"five_hour", "seven_day", FULLEST})
"""The windows of the whole subscription; a week per model limits only its model (ADR-081 section 2)."""
WINDOW_RE = re.compile(r"^(five_hour|seven_day|weekly:[A-Za-z0-9._-]{1,64})$")
WORKSPACE, VIEW = "workspace", "view"
CATEGORIES = (WORKSPACE, VIEW)
PROVIDER = "claude"
OPERATOR_ROLE = "operator"
PREVIEW_MS = 7 * 86_400_000
MARKS = (50, 75, 100)
REACHED = 1e-9
"""A value that reaches a mark: the figure is a product and a mean of shares, so a mark may be missed by rounding."""
STALE_MS = 30 * 60 * 1000
"""How old the newest measurement of a line may be at the end of a step for the step to have a point."""
KEY_RE = re.compile(r"^[0-9a-f]{16}$")
ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
VERIFIED, UNVERIFIABLE = verdict_rule.VERIFIED, verdict_rule.UNVERIFIABLE


def name_key(name: str) -> str:
    """The key a name is recognised by (module docstring): 16 hex digits of the SHA-256 of the name in lower case."""
    return hashlib.sha256(name.lower().encode()).hexdigest()[:16]


def ms_of(moment: datetime) -> int:
    """Unix ms of a time (the web counts in ms: no float rounding)."""
    return (moment - EPOCH) // timedelta(milliseconds=1)


@lru_cache(maxsize=65_536)
def ms_text(text: str) -> int:
    """Unix ms of a time text, remembered: the samples of a course repeat their times (the resets of the windows, the
    reading of a record in every step it is newest in)."""
    return ms_of(parse_time(text))


def ms(text: str | None) -> int | None:
    return None if text is None else ms_text(text)


def when(at: int | None) -> str | None:
    return None if at is None else format_time(EPOCH + timedelta(milliseconds=at))


# --- the query ---


@dataclass(frozen=True)
class Query:
    """The keys of the sealed names (module docstring) and the span of the course (None: no course)."""

    names: dict[str, str]
    span: history.Query | None
    ahead: int | None = None
    """The length of the chart's preview in ms (`ahead`, only with a span), None: none."""
    variants: tuple[bool, ...] = (False, True)
    """The variants of the switch "Fable" the answer computes (`variant`): both by default, else the one asked for;
    the other one is null in the answer."""


AHEAD_RE = re.compile(r"^[1-9][0-9]{0,7}$")
MAX_AHEAD_S = 92 * 86_400
"""The longest preview of the chart: as long as the longest span of the course (`history.checked`)."""


def _ahead(value: str | None, span: history.Query | None) -> int | None:
    """`ahead` in seconds (the chart's preview as long as its range, 2026-12-04), as ms; only with a span."""
    if value is None:
        return None
    if span is None or AHEAD_RE.fullmatch(value) is None or int(value) > MAX_AHEAD_S:
        raise HubError("request_invalid", detail={"pointers": ["/ahead"]})
    return int(value) * 1000


def _ids(value: str | None, pointer: str) -> list[str]:
    items = [] if value is None or value == "" else value.split(",")
    if len(items) > MAX_SUBSCRIPTIONS:
        raise HubError("request_invalid", detail={"pointers": [pointer]})
    return items


def checked(params: Mapping[str, str | None], now: datetime) -> Query:
    """The query of a read (module docstring); `400 request_invalid` with the pointer. `skip` and `unloaded` of older
    clients are not read: what a client could open never changes a figure."""
    names: dict[str, str] = {}
    for item in _ids(params.get("names"), "/names"):
        record, _, key = item.partition(":")
        if ID_RE.fullmatch(record) is None or KEY_RE.fullmatch(key) is None or record in names:
            raise HubError("request_invalid", detail={"pointers": ["/names"]})
        names[record] = key
    since, until, step = params.get("since"), params.get("until"), params.get("step")
    span = None if since is None and until is None and step is None else history.checked(since, until, step, now)
    return Query(names, span, _ahead(params.get("ahead"), span), _variants(params.get("variant")))


VARIANTS = {"general": (False,), "fable": (True,)}
"""`variant`: the one variant of the switch "Fable" a page shows (module docstring, "Every figure comes twice")."""


def _variants(value: str | None) -> tuple[bool, ...]:
    if value is None:
        return (False, True)
    if value not in VARIANTS:
        raise HubError("request_invalid", detail={"pointers": ["/variant"]})
    return VARIANTS[value]


# --- one subscription ---


@dataclass(frozen=True)
class Window:
    window: str
    used: float
    resets: int | None


@dataclass(frozen=True)
class Usage:
    """The hub's state of a subscription: `usable`, `exhausted` or `other` (a token file that is neither)."""

    state: str
    binding: str | None
    release: int | None


@dataclass(frozen=True)
class Reading:
    at: int
    unreadable: bool
    windows: tuple[Window, ...]


@dataclass(frozen=True)
class Row:
    key: str
    source: str
    category: str
    verdict: str
    reading: Reading | None
    usage: Usage | None
    fable_usage: Usage | None
    fable_windows: tuple[Window, ...] | None
    """The windows for Fable when they differ from the reading's (a token file), else None."""
    name: str | None
    """The key of the record's name (`name_key`), None for a token file or a record without one."""
    entry: dict[str, Any] | None
    """A token file's entry as `GET /v1/orgs/{org}/quotas` names it now (what the client shows of it)."""
    by_file: bool = False
    """Its reading is a token file's: a token file, or a record named like one without a reading of its own (its one
    window is the file's fullest, also when the file names none)."""
    blocked: bool = False
    """The provider refused it (`401`/`403`: a `blocked` limit of `agent_hub.models.limits`, a token file in the state
    `blocked`): it is usable again only after a new login, a reading of a token file or - for a record whose block is
    not confirmed - when its current version is shown to work after the block (a reading or an answered request,
    `limits.read`, `limits.worked`), never by a reset - the preview names it apart (`HELD_BLOCKED`)."""
    deferred_until: int | None = None
    """The end of the hub's deferral of a token file in the state `deferred` (its `until`), also on a record that takes
    the file's reading: the preview counts it from then on (`outlook`); None otherwise."""
    asks: bool = False
    """It asks the caller to act (`owner_keys`): an own record the hub verifies whose need names a blocker
    (`store.need_of`: a login or the provider's check for humans, also the login a record the provider refuses needs;
    one the platform logs in itself has none), or a token file that cannot be read (its operator logs it in on the
    device). A record that takes a token file's reading keeps its own; a subscription of another owner never asks
    the caller."""
    provider: str = PROVIDER
    """The provider family it is a subscription of: `PROVIDER` for the first program's, the family of the second
    agent program's own subscription login (`program_rows`)."""
    program: dict[str, Any] | None = None
    """The second agent program's own subscription login (`program_rows`): what the client shows of it besides the
    figures - its `need` (`store.need_of`), as `GET /v1/me/subscriptions` names it for a record of the first
    program; None for every other row."""


@lru_cache(maxsize=4096)
def _kind(name: str) -> tuple[tuple[int, str], bool, bool, bool, bool]:
    """What a window's name says, remembered per name (a course of 200 subscriptions over 90 days asks it about 1.4
    million times for a handful of names): its place in `ordered`, whether it `counts`, whether it is a week
    (`_is_week`), whether it has a form the page shows (`WINDOW_RE`) and whether it is a week of Fable (`is_fable`)."""
    order = (0 if name == "five_hour" else 1 if name == "seven_day" else 2, name)
    fable = is_fable(name)
    valid = WINDOW_RE.fullmatch(name) is not None
    return order, name in WHOLE or fable, name == "seven_day" or fable, valid, fable


def _order(window: Window) -> tuple[int, str]:
    return _kind(window.window)[0]


def ordered(windows: Iterable[Window]) -> list[Window]:
    """5 hours, week, then per model by name (`orderedWindows` of the web)."""
    return sorted(windows, key=_order)


def _windows(items: list[dict[str, Any]]) -> list[Window]:
    """The windows of a reading, ordered; one of another form (not `five_hour`, `seven_day`, `weekly:<model>`) is left
    out, as the page leaves it out. The sort, which is stable, runs only for windows out of order (`ordered`) and gives
    the same list as one over all of them."""
    found = []
    last: tuple[int, str] | None = None
    in_order = True
    for item in items:
        kind = _kind(item["window"])
        if kind[3]:
            found.append(Window(item["window"], float(item["used_percent"]), ms(item["resets_at"])))
            in_order = in_order and (last is None or last <= kind[0])
            last = kind[0]
    return found if in_order else ordered(found)


def reading_of(value: dict[str, Any] | None) -> Reading | None:
    """A reading as `GET /v1/me/subscriptions` names it, None without one."""
    if value is None:
        return None
    return Reading(ms_of(parse_time(value["fetched_at"])), bool(value["unreadable"]), tuple(_windows(value["windows"])))


def _usage(value: dict[str, Any], *, fable: bool) -> Usage:
    binding = value["binding"]
    named = binding in ("five_hour", "seven_day") or (fable and binding is not None and is_fable(binding))
    return Usage("usable" if value["usable"] else "exhausted", binding if named else None, ms(value["release"]))


def usage_of(value: dict[str, Any] | None, *, fable: bool = False) -> Usage | None:
    """`state` (with `fable` its `fable_state`) of a record, None without one; a binding window the rule cannot name
    is none."""
    return None if value is None else _usage(value, fable=fable)


def file_row(entry: dict[str, Any]) -> Row:
    """The row of a token file (KOR-50) by its entry of `GET /v1/orgs/{org}/quotas`: its fullest window, its state
    (`usable` and `exhausted` count, the others are `other`) with the release `until` of an exhausted one, and for Fable
    (ADR-091 section 3a) the fullest of its 5 hours, week and week of Fable - exhausted when the file is or one of them
    is used up, released when the later of both ends. An entry without a Fable part (a sample stored by an older hub)
    has no state for Fable and no window of it, as the page counted it (`fileFable`)."""
    state, until, used = entry["state"], ms(entry["until"]), entry["used_percent"]
    counted = state in ("usable", "exhausted")
    fetched = ms(entry["fetched_at"])
    windows = () if used is None else (Window(FULLEST, float(used), ms(entry["resets_at"])),)
    return Row(
        key=f"operator:{entry['label']}",
        source="operator",
        category=WORKSPACE,
        verdict=VERIFIED,
        reading=None if fetched is None else Reading(fetched, not entry["readable"], windows),
        usage=Usage(
            state if counted else "other",
            None if used is None else FULLEST,
            until if state == "exhausted" else None,
        ),
        **_file_fable(entry, counted=counted, until=until),
        name=None,
        entry=entry,
        by_file=True,
        blocked=state == limits.BLOCKED,
        deferred_until=until if state == limits.DEFERRED else None,
        asks=not entry["readable"],
    )


def _file_fable(entry: dict[str, Any], *, counted: bool, until: int | None) -> dict[str, Any]:
    """`fable_usage` and `fable_windows` of a token file (`file_row`)."""
    fable = entry.get("fable")
    if not isinstance(fable, dict):
        return {"fable_usage": None, "fable_windows": ()}
    state = entry["state"]
    exhausted = state == "exhausted" or fable["release"] is not None
    releases = [at for at in (until if state == "exhausted" else None, ms(fable["release"])) if at is not None]
    return {
        "fable_usage": Usage(
            "other" if not counted else "exhausted" if exhausted else "usable",
            None if fable["used_percent"] is None else FULLEST,
            None if not counted or not exhausted or not releases else max(releases),
        ),
        "fable_windows": ()
        if fable["used_percent"] is None
        else (Window(FULLEST, float(fable["used_percent"]), ms(fable["resets_at"])),),
    }


def is_view(row: Row) -> bool:
    return row.category == VIEW


def unverifiable(row: Row) -> bool:
    return row.verdict == UNVERIFIABLE


def for_fable(rows: Sequence[Row], fable: bool) -> list[Row]:
    """The rows as the switch "Fable" counts them (ADR-091 section 3a). Off: every week of Fable is left out of the
    readings and `state` counts. On: `fable_state` counts, and the readings keep every window Fable use counts in - the
    5 hours, the week and the week of Fable (a token file: its fullest of them) -; a week of another model goes."""
    found = []
    for row in rows:
        if row.reading is None:
            found.append(replace(row, usage=row.fable_usage) if fable else row)
            continue
        if fable:
            windows = row.fable_windows
            if windows is None:
                windows = tuple(window for window in row.reading.windows if counts(window.window))
            found.append(replace(row, usage=row.fable_usage, reading=replace(row.reading, windows=windows)))
        else:
            kept = tuple(window for window in row.reading.windows if not is_fable(window.window))
            # a reading without a week of Fable stays as it is (no copy: the course asks for every row at every step)
            found.append(
                row
                if len(kept) == len(row.reading.windows)
                else replace(row, reading=replace(row.reading, windows=kept))
            )
    return found


def counts(window: str) -> bool:
    """A window that makes the figure of a subscription: the 5 hours, the week, a token file's fullest window and -
    in the rows `for_fable` gives with the switch on - the week of Fable."""
    return _kind(window)[1]


def counted_windows(windows: Iterable[Window]) -> list[Window]:
    """The windows that count, once each, ordered. A reading's windows are ordered already (`_windows`): the sort, which
    is stable, runs only for windows out of order and gives the same list."""
    seen: set[str] = set()
    found = []
    last: tuple[int, str] | None = None
    in_order = True
    for window in windows:
        kind = _kind(window.window)
        if kind[1] and window.window not in seen:
            seen.add(window.window)
            found.append(window)
            in_order = in_order and (last is None or last <= kind[0])
            last = kind[0]
    return found if in_order else ordered(found)


def free_percent(used: float, resets: int | None, now: int) -> float:
    """What is left of a window in percent: 100 % less the used share, at least 0 %; 100 % once its reset passed."""
    return 100.0 if resets is not None and resets <= now else max(0.0, 100.0 - used)


@dataclass(frozen=True)
class Factor:
    window: Window
    free: float
    reset: bool
    binds: bool


def _is_week(window: str) -> bool:
    return _kind(window)[2]


def factors(windows: Iterable[Window], now: int) -> list[Factor]:
    """The counted windows as factors of the figure: of the week and the week of Fable (one period, the week of Fable a
    cap inside the week) only the fuller one binds - on a tie the week of Fable -, every other window binds."""
    found = [
        Factor(
            window,
            free_percent(window.used, window.resets, now),
            window.resets is not None and window.resets <= now,
            True,
        )
        for window in counted_windows(windows)
    ]
    week: Factor | None = None
    # ordered week before the week of Fable: on a tie the later one, the week of Fable, binds
    for factor in found:
        if _is_week(factor.window.window) and (week is None or factor.free <= week.free):
            week = factor
    return [replace(factor, binds=not _is_week(factor.window.window) or factor is week) for factor in found]


def uncounted(windows: Iterable[Window]) -> list[Window]:
    """The windows of a reading that are no factor of its figure (a week per model limits only its model)."""
    return ordered(window for window in windows if not counts(window.window))


def window_product(windows: Iterable[Window], now: int) -> float | None:
    """The product of the shares left of the binding windows in percent, None without a counted window: the factors of
    `factors`, multiplied in their order, without building them (the course asks for it for every row and step)."""
    counted = counted_windows(windows)
    if not counted:
        return None
    frees = [free_percent(window.used, window.resets, now) for window in counted]
    week: int | None = None
    # ordered week before the week of Fable: on a tie the later one, the week of Fable, binds (`factors`)
    for index, window in enumerate(counted):
        if _is_week(window.window) and (week is None or frees[index] <= frees[week]):
            week = index
    product = 1.0
    for index, window in enumerate(counted):
        if not _is_week(window.window) or index == week:
            product *= frees[index] / 100
    return product * 100


def tightest_reset(windows: Iterable[Window], now: int) -> int | None:
    """The reset of the counted window with the least left (on a tie the later reset), None when it names none."""
    found: Factor | None = None
    for factor in factors(windows, now):
        if (
            found is None
            or factor.free < found.free
            or (factor.free == found.free and _reset_order(factor) > _reset_order(found))
        ):
            found = factor
    return None if found is None else found.window.resets


def _reset_order(factor: Factor) -> int:
    return -1 if factor.window.resets is None else factor.window.resets


@dataclass(frozen=True)
class Figure:
    free: float
    usable: bool
    at: int | None


def account_free(row: Row, now: int) -> Figure | None:
    """The one figure of a subscription (module docstring); None without a reading, for an unreadable one, without the
    hub's state and without a counted window (unless the hub names it exhausted)."""
    state = None if row.usage is None else row.usage.state
    if state == "exhausted":
        release = row.usage.release if row.usage is not None else None
        return Figure(0.0, False, release if release is not None and release > now else None)
    if state is None or row.reading is None or row.reading.unreadable:
        return None
    product = window_product(row.reading.windows, now)
    if product is None:
        return None
    if state == "usable":
        return Figure(product, True, tightest_reset(row.reading.windows, now))
    return Figure(0.0, False, None)


# --- totals ---


def _part(row: Row, now: int) -> tuple[str | None, float | None, int | None]:
    """A subscription's part in the headline of its category: why it is left out, else its figure and the time of its
    reading."""
    if unverifiable(row):
        return "unverifiable", None, None
    if row.reading is None:
        return "unmeasured", None, None
    if row.reading.unreadable:
        return "unreadable", None, None
    figure = account_free(row, now)
    return ("no-figure", None, None) if figure is None else (None, figure.free, row.reading.at)


def part_free(row: Row, now: int) -> float | None:
    """A subscription's figure in the headline of its own category, None when it is left out: `_part` without the
    reason and the time, and `account_free` without the time it names (the course needs only the figure)."""
    if unverifiable(row) or row.reading is None or row.reading.unreadable:
        return None
    state = None if row.usage is None else row.usage.state
    if state == "exhausted":
        return 0.0
    if state is None:
        return None
    product = window_product(row.reading.windows, now)
    if product is None:
        return None
    return product if state == "usable" else 0.0


def variant_free(row: Row, now: int, fable: bool) -> float | None:
    """`part_free` of the row as `for_fable` shows it with the switch "Fable" off or on, without copying the row and its
    reading (the course asks for both figures of every row at every stretch of its sample)."""
    usage = row.fable_usage if fable else row.usage
    return _free(row, row.reading, usage, fable_windows=row.fable_windows, now=now, fable=fable)


def _free(
    row: Row,
    reading: Reading | None,
    usage: Usage | None,
    *,
    fable_windows: tuple[Window, ...] | None,
    now: int,
    fable: bool,
) -> float | None:
    """`variant_free` of `row` with the reading, the state of the variant and the windows for Fable given apart, so a
    record's sample needs no copy of the row (`_Figures.at`)."""
    if unverifiable(row) or reading is None or reading.unreadable:
        return None
    state = None if usage is None else usage.state
    if state == "exhausted":
        return 0.0
    if state is None:
        return None
    if not fable:
        windows: Iterable[Window] = (window for window in reading.windows if not _kind(window.window)[4])
    elif fable_windows is not None:
        windows = fable_windows
    else:
        windows = reading.windows  # `window_product` counts only the windows `for_fable` keeps (`counts`)
    product = window_product(windows, now)
    if product is None:
        return None
    return product if state == "usable" else 0.0


def totals(members: Sequence[Row], now: int) -> dict[str, Any]:
    """The totals of a set of subscriptions of one category (module docstring)."""
    counted = [row for row in members if not is_view(row) and not unverifiable(row)]
    parts = [(row, *_part(row, now)) for row in members]
    # a part without a reason to be left out has its figure and the time of its reading
    figures = [(free, at) for _row, _left, free, at in parts if free is not None and at is not None]
    headline = None
    if figures:
        headline = {
            "free_percent": sum(free for free, _at in figures) / len(figures),
            "accounts": len(figures),
            "measured_at": when(min(at for _free, at in figures)),
        }
    releases = [
        row.usage.release
        for row in counted
        if row.usage is not None
        and row.usage.state == "exhausted"
        and row.usage.release is not None
        and row.usage.release > now
    ]
    return {
        "headline": headline,
        "unreadable": sum(1 for row in counted if row.reading is not None and row.reading.unreadable),
        "counted": len(counted),
        "view_only": sum(1 for row in members if is_view(row)),
        "unverifiable": sum(1 for row in members if unverifiable(row)),
        "usable": sum(1 for row in counted if row.usage is not None and row.usage.state == "usable"),
        "next_release": when(min(releases)) if releases else None,
        "subscriptions": [{"key": row.key, "free_percent": free, "left": left} for row, left, free, _at in parts],
    }


def groups(rows: Sequence[Row], now: int) -> list[tuple[str, list[Row], dict[str, Any]]]:
    """The rows of one category per provider (by ID) with their totals."""
    found: dict[str, list[Row]] = {}
    for row in rows:
        found.setdefault(row.provider, []).append(row)
    return [(provider, members, totals(members, now)) for provider, members in sorted(found.items())]


def sections(rows: Sequence[Row], now: int) -> list[dict[str, Any]]:
    """The categories that hold a subscription, `workspace` first, each with its totals and its providers."""
    found = []
    for category in CATEGORIES:
        members = [row for row in rows if row.category == category]
        if not members:
            continue
        made = groups(members, now)
        ordered_rows = [row for _provider, rows_of, _totals in made for row in rows_of]
        found.append(
            {
                "category": category,
                **totals(ordered_rows, now),
                "groups": [{"provider": provider, **made_totals} for provider, _rows, made_totals in made],
            }
        )
    return found


def line_totals(rows: Sequence[Row], now: int) -> dict[tuple[str, str], float | None]:
    """The headline of every category and provider (a line of the chart) at `now`."""
    return {
        (section["category"], group["provider"]): None
        if group["headline"] is None
        else group["headline"]["free_percent"]
        for section in sections(rows, now)
        for group in section["groups"]
    }


# --- preview ---


SETTLE_MS = 1
"""What is due at now already but not in the page's figure of now - a release or a latest reset that has passed, a held
subscription leaving its line - happens this long after now, so the preview starts at the figure the page shows
(2026-12-12)."""
HELD_BLOCKED, HELD_UNKNOWN = "blocked", "unknown_release"
HELD_REASONS = (HELD_BLOCKED, HELD_UNKNOWN)
"""Why a subscription does not recover without further use (`Outlook.held`): the provider refused it (a new login, a
reading of a token file, or for a record whose block is not confirmed a reading or an answered request that shows its
current version works ends it: `Row.blocked`), or it is not usable without any known end that a reset or a release
would bring."""


def period(window: str) -> int:
    """The longest a window runs in ms, by the lengths of `agent_hub.subscriptions.usage.WINDOWS`: the 5 hours for the
    5 hours, the week for the week, a week per model and a token file's fullest window (the longest window it can
    be)."""
    _name, length = WINDOWS["five_hour" if window == "five_hour" else "week"]
    return length // timedelta(milliseconds=1)


def latest_reset(window: Window, read: int, now: int) -> int:
    """When a window resets if nothing more is used: its reset, and without one at the latest one period after the
    reading that measured it (a window ends at most its period after any time inside it) - at least just after now."""
    if window.resets is not None:
        return window.resets
    return max(read + period(window.window), now + SETTLE_MS)


@dataclass(frozen=True)
class Outlook:
    """How one subscription its line counts now recovers without further use (ADR-091 section 3d as of 2026-12-12):
    `held` the reason it cannot (it leaves its line just after now and is named apart), else from `release` on (None:
    usable now) the product of `windows` - its counted windows, each with its latest reset (`latest_reset`)."""

    held: str | None
    release: int | None
    windows: tuple[Window, ...]


def _due(at: int, now: int) -> int:
    """A release: one that has passed is due just after now."""
    return max(at, now + SETTLE_MS)


def outlook(row: Row, now: int) -> Outlook | None:
    """The outlook of a subscription (`Outlook`); None for one its line leaves out now (`_part`: unmeasured,
    unreadable, not verifiable, no figure).

    - refused by the provider (`blocked`): held (`HELD_BLOCKED`), whatever its state and windows say - also a record
      that takes the reading and the state of a usable token file named like it;
    - usable: its windows recover at their latest resets;
    - not usable with a known release: 0 % until the release (a passed one just after now), then its windows;
    - a token file the hub defers (`deferred`, a few minutes): 0 % until the deferral ends, then its windows;
    - not usable without a known release: 0 % until the latest reset of its used-up counted windows (with a week of
      Fable without a reset: at the latest a week after its reading) when they are what holds it, else held
      (`HELD_UNKNOWN`: a limit or a device's state that names no end)."""
    if _part(row, now)[0] is not None:
        return None
    reading, usage = row.reading, row.usage
    # `_part` counts only a read subscription with a state
    assert reading is not None
    assert usage is not None
    windows = tuple(
        replace(window, resets=latest_reset(window, reading.at, now)) for window in counted_windows(reading.windows)
    )
    if row.blocked:
        return Outlook(HELD_BLOCKED, None, windows)
    if usage.state == "usable":
        return Outlook(None, None, windows)
    if usage.state == "other":
        until = row.deferred_until
        return Outlook(HELD_UNKNOWN, None, windows) if until is None else Outlook(None, _due(until, now), windows)
    if usage.release is not None:
        return Outlook(None, _due(usage.release, now), windows)
    # used up: the windows that read 100 % now (`free_percent`), each until its latest reset
    used_up = [
        window.resets for window in windows if window.resets is not None and window.resets > now and window.used >= 100
    ]
    return Outlook(None, max(used_up), windows) if used_up else Outlook(HELD_UNKNOWN, None, windows)


def outlook_figure(found: Outlook | None, at: int) -> float | None:
    """The figure of a subscription at `at` after now by its outlook (`outlook`), None where its line leaves it out."""
    if found is None or found.held is not None:
        return None
    if found.release is not None and at < found.release:
        return 0.0
    return window_product(found.windows, at)


def outlook_moments(found: Outlook | None, now: int, length: int = PREVIEW_MS) -> set[int]:
    """The moments in `(now, now + length]` at which the figure of a subscription changes by its outlook: the latest
    resets of its windows and its release, or just after now for a held one."""
    if found is None:
        return set()
    if found.held is not None:
        return {now + SETTLE_MS}
    moments = [window.resets for window in found.windows]
    if found.release is not None:
        moments.append(found.release)
    return {at for at in moments if at is not None and now < at <= now + length}


def moments_of(row: Row, now: int, length: int = PREVIEW_MS) -> set[int]:
    """The moments in `(now, now + length]` at which the figure of one subscription can change (`outlook_moments`)."""
    return outlook_moments(outlook(row, now), now, length)


def changes(rows: Sequence[Row], now: int, length: int = PREVIEW_MS) -> list[int]:
    """The moments in `(now, now + length]` at which a figure can change (`moments_of`), ascending, each once."""
    found: set[int] = set()
    for row in rows:
        found.update(moments_of(row, now, length))
    return sorted(found)


def held_of(rows: Sequence[Row], outlooks: Sequence[Outlook | None], line: tuple[str, str]) -> list[dict[str, Any]]:
    """The subscriptions of a line (category and provider) that do not recover without further use (`Outlook.held`),
    per reason in the order of `HELD_REASONS`: their number and their keys (`Row.key`, as `subscriptions[].key` names
    them) in the order of the rows; a reason without one is left out."""
    keys: dict[str, list[str]] = {reason: [] for reason in HELD_REASONS}
    for row, found in zip(rows, outlooks, strict=True):
        if (row.category, row.provider) == line and found is not None and found.held is not None:
            keys[found.held].append(row.key)
    return [{"reason": reason, "count": len(held), "subscriptions": held} for reason, held in keys.items() if held]


class _Lines:
    """The headline of every line (category and provider) of the preview, kept per moment: a subscription's figure
    changes only at its own moments (`outlook_moments`), so a moment recomputes only the subscriptions due then and the
    means of their lines - each mean summed in the order of the rows, as `totals` sums the group of a provider, so the
    value at now equals that of `line_totals`."""

    def __init__(self, rows: Sequence[Row], now: int) -> None:
        self.rows, self.now = rows, now
        self.outlooks = [outlook(row, now) for row in rows]
        self.figures = [_part(row, now)[1] for row in rows]
        self.members: dict[tuple[str, str], list[int]] = {}
        for position, row in enumerate(rows):
            self.members.setdefault((row.category, row.provider), []).append(position)
        self.means = {line: self._mean(line) for line in self.members}

    def _mean(self, line: tuple[str, str]) -> float | None:
        figures = (self.figures[position] for position in self.members[line])
        found = [figure for figure in figures if figure is not None]
        return sum(found) / len(found) if found else None

    def advance(self, due: Iterable[int], at: int) -> None:
        """The subscriptions at the positions `due` at `at` (every other one keeps its figure)."""
        touched = set()
        for position in due:
            self.figures[position] = outlook_figure(self.outlooks[position], at)
            touched.add((self.rows[position].category, self.rows[position].provider))
        for line in touched:
            self.means[line] = self._mean(line)

    def point(self, lines: Sequence[tuple[str, str]]) -> list[float | None]:
        return [self.means.get(line) for line in lines]


def preview(
    rows: Sequence[Row], lines: Sequence[tuple[str, str]], now: int, length: int = PREVIEW_MS
) -> dict[str, Any]:
    """How every line recovers over `length` ms from now without further use (module docstring): the 7 days of the
    milestones, or the range of the chart (`ahead`). Each line names the subscriptions that do not recover (`held`,
    `held_of`): they count at now, as on the page, and leave the line just after now."""
    end = now + length
    current = _Lines(rows, now)
    due: dict[int, list[int]] = {}
    for position, found in enumerate(current.outlooks):
        for at in outlook_moments(found, now, length):
            due.setdefault(at, []).append(position)
    moments = [now, *sorted(at for at in due if at < end), end]
    x: list[int] = []
    values: list[list[float | None]] = [[] for _ in lines]
    for position, at in enumerate(moments):
        if position > 0:
            current.advance(due.get(at, ()), at)
        point = current.point(lines)
        inner = 0 < position < len(moments) - 1
        if inner and all(value == values[index][-1] for index, value in enumerate(point)):
            continue
        x.append(at)
        for index, value in enumerate(point):
            values[index].append(value)
    return {
        "from": when(now),
        "to": when(end),
        "x": [when(at) for at in x],
        "lines": [
            {
                "category": line[0],
                "provider": line[1],
                "values": values[index],
                "milestones": milestones(x, values[index]),
                "held": held_of(rows, current.outlooks, line),
            }
            for index, line in enumerate(lines)
        ],
    }


def milestones(x: Sequence[int], values: Sequence[float | None]) -> list[dict[str, Any]] | None:
    """When a line reaches 50, 75 and 100 %: the first point with at least the mark (null: not within the preview);
    None for a line without a figure in the whole preview."""
    if all(value is None for value in values):
        return None
    return [
        {
            "mark": mark,
            "at": next(
                (when(x[index]) for index, value in enumerate(values) if value is not None and value >= mark - REACHED),
                None,
            ),
        }
        for mark in MARKS
    ]


# --- course ---


@dataclass(frozen=True)
class RecordSample:
    at: int
    reading: Reading
    usage: Usage
    fable_usage: Usage


@dataclass(frozen=True)
class FileSample:
    at: int
    entry: dict[str, Any]
    later: tuple[tuple[int, dict[str, Any]], ...]


Sample = RecordSample | FileSample


def entry_at(sample: FileSample, at: int) -> dict[str, Any]:
    """A token file's entry at `at`: the newest of its later entries from before `at`, else the one of its time."""
    found = sample.entry
    for start, entry in sample.later:
        if start <= at:
            found = entry
    return found


class Series[T: (RecordSample, FileSample)]:
    """The samples of one subscription, oldest first, with their times: the newest before a time by bisection."""

    def __init__(self, samples: Sequence[T]) -> None:
        self.samples: list[T] = list(samples)
        self.ats: list[int] = [sample.at for sample in self.samples]

    def before(self, end: int) -> T | None:
        """The newest sample before `end`, whatever its age."""
        index = bisect_left(self.ats, end)
        return self.samples[index - 1] if index > 0 else None


def fresh(sample: Sample | None, start: int, end: int) -> bool:
    """A sample in the step `[start, end)` or at most `STALE_MS` old at its end."""
    return sample is not None and (sample.at >= start or end - sample.at <= STALE_MS)


def state_at(usage: Usage | None, at: int) -> Usage | None:
    """A record's state at `at`: a used-up one whose release has passed by then is usable again (an unknown release
    stays used up)."""
    if usage is not None and usage.state == "exhausted" and usage.release is not None and usage.release <= at:
        return Usage("usable", None, None)
    return usage


@dataclass(frozen=True)
class Course:
    records: dict[str, list[RecordSample]]
    files: dict[str, list[FileSample]]


class FileSeries:
    """The samples of a token file: the newest read one before a time, one of a device that never read the file only
    without one (the page keeps the newest read of a label)."""

    def __init__(self, samples: Sequence[FileSample]) -> None:
        self.read = Series([sample for sample in samples if sample.entry["fetched_at"] is not None])
        self.all = Series(samples)

    def before(self, end: int) -> FileSample | None:
        return self.read.before(end) or self.all.before(end)


class Source:
    """Where the measurements of one row come from: a token file's, a record's own, else those of the token file named
    like it."""

    def __init__(self, own: Series[RecordSample] | None, file: FileSeries | None) -> None:
        self.own = own
        self.file = file

    def before(self, end: int) -> Sample | None:
        found = None if self.own is None else self.own.before(end)
        if found is None and self.file is not None:
            return self.file.before(end)
        return found


def sources(course: Course, rows: Sequence[Row]) -> list[Source]:
    """The source of every row, each built once (the keys of the labels too)."""
    files = {label: FileSeries(samples) for label, samples in course.files.items()}
    by_key: dict[str, FileSeries] = {}
    for label, series in files.items():
        by_key.setdefault(name_key(label), series)
    found = []
    for row in rows:
        if row.source == "operator":
            found.append(Source(None, files.get(row.key.removeprefix("operator:"))))
        else:
            named = None if row.name is None else by_key.get(row.name)
            found.append(Source(Series(course.records.get(row.key, [])), named))
    return found


def measured(row: Row, sample: Sample | None, at: int) -> Row:
    """A row as `sample` measured it, at `at` (None: not measured then)."""
    if sample is None:
        return replace(row, reading=None, usage=None, fable_usage=None, fable_windows=None)
    if isinstance(sample, FileSample):
        file = file_row(entry_at(sample, at))
        return replace(
            row, reading=file.reading, usage=file.usage, fable_usage=file.fable_usage, fable_windows=file.fable_windows
        )
    return replace(
        row,
        reading=sample.reading,
        usage=state_at(sample.usage, at),
        fable_usage=state_at(sample.fable_usage, at),
        fable_windows=None,
    )


def _measurement(sample: Sample | None) -> Sample | None:
    """A token file's sample of a device that never read it is no measurement."""
    if isinstance(sample, FileSample) and sample.entry["fetched_at"] is None:
        return None
    return sample


def thresholds(sample: Sample) -> list[int]:
    """The times at which a row measured by `sample` can change its figure, ascending: the resets of its windows, the
    releases of its states and, for a token file, the starts of its later entries and their own resets and releases.
    Between two of them the figure stays the same (`free_percent`, `state_at` and `entry_at` compare with them only)."""
    found: set[int] = set()

    def add(windows: Iterable[Window] | None, usages: Iterable[Usage | None]) -> None:
        found.update(window.resets for window in windows or () if window.resets is not None)
        found.update(usage.release for usage in usages if usage is not None and usage.release is not None)

    if isinstance(sample, RecordSample):
        add(sample.reading.windows, (sample.usage, sample.fable_usage))
        return sorted(found)
    for start, entry in ((sample.at, sample.entry), *sample.later):
        found.add(start)
        file = file_row(entry)
        add(None if file.reading is None else file.reading.windows, (file.usage, file.fable_usage))
        add(file.fable_windows, ())
    return sorted(found)


class _Figures:
    """The figure of every row at a step's end (`_part` of the row as its sample measured it, `measured`), computed
    once per row and stretch between two `thresholds` of its sample, for both variants at once: the course of 400
    steps needs a figure again only where a window reset, a release passed or a token file's entry changed."""

    def __init__(self, rows: Sequence[Row], variants: tuple[bool, ...] = (False, True)) -> None:
        self.rows = rows
        self.variants = variants
        self.kept: dict[tuple[int, bool], tuple[int, int, float | None]] = {}
        self.marks: dict[int, list[int]] = {}

    def at(self, index: int, sample: Sample, at: int, fable: bool) -> float | None:
        marks = self.marks.get(id(sample))
        if marks is None:
            marks = self.marks[id(sample)] = thresholds(sample)
        passed = bisect_left(marks, at + 1)
        kept = self.kept.get((index, fable))
        if kept is not None and kept[0] == id(sample) and kept[1] == passed:
            return kept[2]
        # both variants of the switch "Fable" at once (the course asks for both at every step), or only the one the
        # answer computes (`variants`)
        row = self.rows[index]
        if isinstance(sample, RecordSample):
            # a record's sample as `measured` gives it - its reading, its states at `at`, no windows for Fable -
            # without a copy of the row: a course of 200 subscriptions over 90 days measures 72 200 of them
            for variant in self.variants:
                usage = state_at(sample.fable_usage if variant else sample.usage, at)
                free = _free(row, sample.reading, usage, fable_windows=None, now=at, fable=variant)
                self.kept[(index, variant)] = (id(sample), passed, free)
            return self.kept[(index, fable)][2]
        made = measured(row, sample, at)
        for variant in self.variants:
            self.kept[(index, variant)] = (id(sample), passed, variant_free(made, at, variant))
        return self.kept[(index, fable)][2]


def course_charts(
    course: Course,
    rows: Sequence[Row],
    lines: Sequence[tuple[str, str]],
    span: history.Query,
    now: int,
    *,
    variants: tuple[bool, ...] = (False, True),
) -> dict[bool, dict[str, Any]]:
    """Per line and step the total at the step's end (module docstring), with the switch "Fable" off (`False`) and on
    (`True`), or only the `variants` the answer computes (SUB-VARIANT); `rows` without the ones that do not verify.
    Every row's measurement of a step is looked up once (by bisection) and serves both; a line's total is the mean of
    its rows' figures in the order of the rows, as `totals` sums it (`_Figures`). A step that starts after now has no
    value."""
    return course_values(rows, lines, series_steps(course, rows, span, now, variants=variants), span, variants=variants)


NO_SAMPLE, SAMPLED, FRESH = 0, 1, 2
"""What a row's source holds at a step's end (`Columns.codes`): no sample before it (or the step starts after now), a
sample that is no fresh measurement, a fresh measurement (`fresh` of `_measurement`)."""


@dataclass(frozen=True)
class Columns:
    """One row's parts of the steps of a course, one entry per step: `codes` and the figure per variant (NaN: no
    figure)."""

    codes: bytes
    general: Sequence[float]
    fable: Sequence[float]


def series_steps(
    course: Course, rows: Sequence[Row], span: history.Query, now: int, *, variants: tuple[bool, ...] = (False, True)
) -> list[Columns]:
    """Per row (`sources`) its `Columns` over the steps of `span`, each at the step's end (now for the step that holds
    now): the part of the row in its line's total, which depends only on the row's samples (`_free` reads no other
    field of the row than its verdict, and the rows of the course are the ones that verify). A step that starts after
    now has none."""
    found = sources(course, rows)
    figures = _Figures(rows, variants)
    until, step = ms_of(span.until), span.step * 1000
    codes: list[list[int]] = [[] for _ in rows]
    general: list[list[float]] = [[] for _ in rows]
    fable: list[list[float]] = [[] for _ in rows]
    start = ms_of(span.since)
    while start < until:
        at = min(start + step, now)
        for index, source in enumerate(found):
            sample = None if start > now else source.before(at)
            if sample is None:
                codes[index].append(NO_SAMPLE)
                general[index].append(nan)
                fable[index].append(nan)
                continue
            codes[index].append(FRESH if fresh(_measurement(sample), start, at) else SAMPLED)
            for variant, made in ((False, general[index]), (True, fable[index])):
                value = figures.at(index, sample, at, variant) if variant in variants else None
                made.append(nan if value is None else value)
        start += step
    return [Columns(bytes(codes[index]), general[index], fable[index]) for index in range(len(rows))]


def course_values(
    rows: Sequence[Row],
    lines: Sequence[tuple[str, str]],
    columns: Sequence[Columns],
    span: history.Query,
    *,
    variants: tuple[bool, ...] = (False, True),
) -> dict[bool, dict[str, Any]]:
    """The course of `course_charts` from each row's `Columns` (`series_steps`, or the prepared series of
    `agent_hub.subscriptions.courses`): per line and step the mean of its rows' figures in the order of the rows (the
    same sum in the same order, so the same value), null for a step in which no row of the line has a fresh
    measurement. Per line the steps are read across its rows at once (`zip`), not row by row."""
    members: dict[tuple[str, str], list[int]] = {}
    for index, row in enumerate(rows):
        members.setdefault((row.category, row.provider), []).append(index)
    until, step = ms_of(span.until), span.step * 1000
    x: list[str | None] = []
    start = ms_of(span.since)
    while start < until:
        x.append(when(start))
        start += step
    values: dict[bool, list[list[float | None]]] = {fable: [] for fable in variants}
    for line in lines:
        found = [columns[member] for member in members.get(line, ())]
        if not found:
            for made in values.values():
                made.append([None] * len(x))
            continue
        measuring = [FRESH in codes for codes in zip(*(column.codes for column in found), strict=True)]
        for fable, made in values.items():
            per_step = zip(*(column.fable if fable else column.general for column in found), strict=True)
            line_values: list[float | None] = []
            for measured, parts in zip(measuring, per_step, strict=True):
                counted = [part for part in parts if not isnan(part)] if measured else []  # NaN: no figure
                line_values.append(sum(counted) / len(counted) if counted else None)
            made.append(line_values)
    return {
        fable: {
            "since": format_time(span.since),
            "until": format_time(span.until),
            "step": span.step,
            "x": x,
            "lines": [
                {"category": line[0], "provider": line[1], "values": made[index]} for index, line in enumerate(lines)
            ],
        }
        for fable, made in values.items()
    }


def _record_rows(rows: Iterable[tuple[Any, ...]]) -> dict[str, list[RecordSample]]:
    """Per record its samples from the rows of `history.own_rows` and `history.shared_rows` (its sample before the
    span first, then oldest first), each with its reading and both states; the time of a sample is the database's,
    never formatted and parsed again."""
    found: dict[str, list[RecordSample]] = {}
    for record, at, reading, state, fable in rows:
        found.setdefault(str(record), []).append(_record_sample(ms_of(at), reading, state, fable))
    return found


def _record_sample(at: int, reading: dict[str, Any], state: dict[str, Any], fable: dict[str, Any]) -> RecordSample:
    """One sample of a record: its reading and both states as the hub stores them."""
    return RecordSample(
        at,
        Reading(ms_text(reading["fetched_at"]), bool(reading["unreadable"]), tuple(_windows(reading["windows"]))),
        _usage(state, fable=False),
        _usage(fable, fable=True),
    )


def _read_order(sample: FileSample) -> tuple[int, int]:
    """By the time of the read (a file never read last), then by the measurement."""
    read = ms(sample.entry["fetched_at"])
    return (-1 if read is None else read, sample.at)


def _file_samples(per_org: Iterable[list[dict[str, Any]]], since: int, step: int) -> dict[str, list[FileSample]]:
    """Per label the newest sample of each step of the granted organizations, oldest first."""
    newest: dict[str, dict[int, FileSample]] = {}
    for items in per_org:
        for item in items:
            steps = newest.setdefault(item["label"], {})
            for value in item["samples"]:
                later = sorted(
                    ((ms_of(parse_time(found["from"])), found["entry"]) for found in value.get("later", [])),
                    key=lambda pair: pair[0],
                )
                sample = FileSample(ms_of(parse_time(value["at"])), value["entry"], tuple(later))
                index = (sample.at - since) // step
                known = steps.get(index)
                if known is None or _read_order(sample) > _read_order(known):
                    steps[index] = sample
    return {label: sorted(steps.values(), key=lambda sample: sample.at) for label, steps in newest.items()}


# --- the answer ---


def _granted(connection: Connection, user: UUID, platform: PlatformState | None) -> list[UUID]:
    """The organizations whose token files the caller is shown: none without the platform role `operator`."""
    if platform is None or not platform.has_role(str(user), OPERATOR_ROLE):
        return []
    return [org.id for org in member_orgs(connection, user) if platform.operator_subscribed(str(org.id))]


def _records(
    connection: Connection, user: UUID, query: Query, now: datetime, platform: PlatformState | None
) -> list[Row]:
    shared = {
        str(row[0])
        for row in connection.execute("SELECT credential_id FROM hub.subscription_use WHERE owner_id = %s", (user,))
    }
    # the hub's own verdict from the stored records and keys (`verdict_rule`), never what the client could open
    stored = owner_records(connection, user)
    verdicts = {str(key): found for key, found in verdict_rule.verdicts(connection, user, stored, platform).items()}
    # the limits the hub keeps centrally (ADR-818 section 6): a block ends with a new login or, for a further record,
    # unless the block is confirmed, when its current version is shown to work after the block (`Row.blocked`)
    own = limits.own_key(user)
    held = limits.states(connection, [own, *(str(identity.id) for identity in stored)], now)
    rows = []
    for item in rows_for(connection, user, now, stored):
        record = item["id"]
        verdict = verdicts.get(record, UNVERIFIABLE)
        known = verdict == VERIFIED
        workspace = item["primary"] or record in shared or not known
        rows.append(
            Row(
                key=record,
                source="record",
                category=WORKSPACE if workspace else VIEW,
                verdict=verdict,
                reading=reading_of(item["reading"]),
                usage=usage_of(item["state"]) if known else None,
                fable_usage=usage_of(item["fable_state"], fable=True) if known else None,
                fable_windows=None,
                # only an opened record has a name the client could send
                name=query.names.get(record) if known else None,
                entry=None,
                blocked=_blocked(held.get(own if item["primary"] else record)),
                asks=known and item["need"] is not None and item["need"]["blocker"] is not None,
            )
        )
    return rows


def _blocked(limit: limits.Limit | None) -> bool:
    return limit is not None and limit.kind == limits.BLOCKED


PROGRAM = "program"
"""The source of the owner's own subscription login of the second agent program (`program_rows`)."""


def program_rows(connection: Connection, user: UUID, now: datetime, platform: PlatformState | None) -> list[Row]:
    """The rows of the caller's own subscription logins of the second agent program, while the switch `multi_agent`
    is on (the caller of `read` decides; module docstring): one per family (`store.family_records`, its record and
    the newest reading the hub keeps of it in `subscription_quota`), by the record's ID, provider its family, category
    `workspace` (it serves only its owner's sessions, as the first program's primary record). Its state is the rule of
    a further subscription over that reading with the limit the hub keeps under the family's own key
    (`limits.own_key(user, family)`, `own:<family>:<owner>`; `quotas.further_state`, the state the family's own step of
    the decision reads, `agent_hub.models.access.program_step`), so a block of it is the block of that key; its need is
    `store.need_of` of that block and reading, and it asks the caller to act as an own record does. Its verdict is the
    one rule of the first program's own record (`verdict_rule.verdicts`, `platform` the verified platform state): the
    record is sealed under the owner's `CK` like the first program's (`agent_hub.crypto.credential.KINDS`), so its
    stored header, author key, signature and `CK` epoch are checked the same way; one that does not verify is
    `unverifiable` - no state, no need, in no figure and never usable, as `_records` treats such a record. One read of
    the records, one of the verdicts, one of the limits."""
    found = family_records(connection, user)
    if not found:
        return []
    verdicts = verdict_rule.verdicts(connection, user, [item.identity for item in found], platform)
    keys = {item.family: limits.own_key(user, item.family) for item in found}
    active = limits.active(connection, list(keys.values()), now)
    rows = []
    for item in found:
        verdict = verdicts.get(item.identity.id, UNVERIFIABLE)
        known = verdict == VERIFIED
        held = active.get(keys[item.family], [])
        limit = limits.state(held)
        windows = None if item.reading is None else item.reading["windows"]
        wanted = need_of(None, item.reading, blocked_since(held)) if known else None
        rows.append(
            Row(
                key=str(item.identity.id),
                source=PROGRAM,
                category=WORKSPACE,
                verdict=verdict,
                reading=reading_of(item.reading),
                usage=usage_of(further_state(windows, now, limit)) if known else None,
                fable_usage=usage_of(further_state(windows, now, limit, fable=True), fable=True) if known else None,
                fable_windows=None,
                name=None,
                entry=None,
                blocked=_blocked(limit),
                asks=wanted is not None and wanted["blocker"] is not None,
                provider=item.family,
                program={"need": wanted},
            )
        )
    return rows


def shared_rows(
    connection: Connection,
    usable: Sequence[Shared],
    now: datetime,
    platform: PlatformState | None,
    *,
    held: Mapping[str, limits.Limit] | None = None,
    readings: Mapping[UUID, dict[str, Any]] | None = None,
) -> list[Row]:
    """The rows of the subscriptions of other owners the caller's sessions may use (ADR-703, `usable_by`): each by
    its ID, in "DFX Workspace" (its use is never "measure only"), with its newest reading and the hub's states by
    the rule of a further subscription, as `shared` of `GET /v1/me/subscriptions` names them; never a name (it
    stays sealed for everybody but the owner). Also the rows the hub ranks the further subscriptions of an
    organization by when it decides the model access of a session (`agent_hub.models.access`, ADR-818 section 3):
    one figure for the page and for the choice. The states hold the limits the hub keeps centrally
    (`agent_hub.models.limits`, ADR-818 section 6), read once for all of them. Each row carries the hub's verdict of
    the record (`verdict_rule.of_records`, the one the owner's own rows show; `platform` the verified platform
    state): a record that does not verify is in no figure, here as there. `held` and `readings`: the limits
    (`limits.states` of the records' IDs at `now`) and the newest readings (`readings_of`) of exactly these records when
    the caller read them already in its transaction - the access decision needs them besides the rows
    (`agent_hub.models.access._org_reads`, ADR-1191: no second read of the same rows); None reads them here. The
    organization's subscription login of a further program's family (`Shared.family`, ADR-1882 as amended on
    2026-12-23) is such a row with that family as its provider, verified by the rule of both programs' subscription
    kinds (`verdict_rule.KINDS`)."""
    if held is None:
        held = limits.states(connection, [str(shared.id) for shared in usable], now)
    pairs = [(shared.id, shared.owner) for shared in usable]
    if any(shared.family is not None for shared in usable):
        verdicts = verdict_rule.of_records(connection, pairs, platform, kinds=verdict_rule.KINDS)
    else:
        verdicts = verdict_rule.of_records(connection, pairs, platform)
    if readings is None:
        # every reading in one read (owner rule 2026-12-12: the page loads within 100 ms, also with hundreds of them)
        readings = readings_of(connection, [shared.id for shared in usable])
    rows = []
    for shared in usable:
        reading = readings.get(shared.id)
        windows, limit = None if reading is None else reading["windows"], held.get(str(shared.id))
        verdict = verdicts[shared.id]
        known = verdict == VERIFIED
        rows.append(
            Row(
                key=str(shared.id),
                source="shared",
                category=WORKSPACE,
                verdict=verdict,
                reading=reading_of(reading),
                usage=usage_of(further_state(windows, now, limit)) if known else None,
                fable_usage=usage_of(further_state(windows, now, limit, fable=True), fable=True) if known else None,
                fable_windows=None,
                name=None,
                entry=None,
                blocked=_blocked(limit),
                provider=shared.family or PROVIDER,
            )
        )
    return rows


def _files(connection: Connection, orgs: Sequence[UUID], now: datetime) -> list[dict[str, Any]]:
    """The token files of the granted organizations (`newest_files`)."""
    return newest_files(operator_subscriptions(connection, org, now) for org in orgs)


def _read(entry: dict[str, Any]) -> int:
    read = ms(entry["fetched_at"])
    return -1 if read is None else read


def newest_files(per_org: Iterable[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Once per label, by label: the newest read of the organizations (on a tie the first, a file never read last)."""
    newest: dict[str, dict[str, Any]] = {}
    for entries in per_org:
        for entry in entries:
            known = newest.get(entry["label"])
            if known is None or _read(entry) > _read(known):
                newest[entry["label"]] = entry
    return [newest[label] for label in sorted(newest)]


def subscription_rows(
    records: list[Row], files: Sequence[dict[str, Any]], shared: Sequence[Row] = (), programs: Sequence[Row] = ()
) -> list[Row]:
    """The records, then the own subscription logins of the second agent program (`programs`, `program_rows`), then
    every token file that is no record, then the subscriptions of other owners (`shared`, ADR-703; module
    docstring)."""
    by_name = {row.name: index for index, row in enumerate(records) if row.name is not None}
    listed = []
    for entry in files:
        file = file_row(entry)
        index = by_name.get(name_key(entry["label"]))
        if index is None:
            listed.append(file)
        elif records[index].reading is None:
            records[index] = replace(
                records[index],
                reading=file.reading,
                usage=file.usage,
                fable_usage=file.fable_usage,
                fable_windows=file.fable_windows,
                by_file=True,
                blocked=records[index].blocked or file.blocked,
                deferred_until=file.deferred_until,
            )
    return [*records, *programs, *listed, *shared]


def _window(window: Window) -> dict[str, Any]:
    return {"window": window.window, "used_percent": window.used, "resets_at": when(window.resets)}


def subscription(row: Row, now: int) -> dict[str, Any]:
    """One subscription with its figure (module docstring) as the variant counts it."""
    figure = account_free(row, now)
    windows = () if row.reading is None else row.reading.windows
    found: dict[str, Any] = {
        "key": row.key,
        "source": row.source,
        "category": row.category,
        "provider": row.provider,
        "verdict": row.verdict,
        "measured_at": None if row.reading is None else when(row.reading.at),
        "by_file": row.by_file,
        "unreadable": row.reading is not None and row.reading.unreadable,
        "state": None if row.usage is None else row.usage.state,
        "release": None if row.usage is None else when(row.usage.release),
        "figure": None
        if figure is None
        else {"free_percent": figure.free, "usable": figure.usable, "at": when(figure.at)},
        "factors": [
            {**_window(factor.window), "free": factor.free, "reset": factor.reset, "binds": factor.binds}
            for factor in factors(windows, now)
        ],
        "uncounted": [_window(window) for window in uncounted(windows)],
    }
    if row.entry is not None:
        found["entry"] = row.entry
    if row.program is not None:
        found["program"] = row.program
    return found


def _ranks(keys: Sequence[tuple[str, tuple[int, float]]]) -> list[dict[str, Any]]:
    """Every key with its rank (0, 1, ...; equal sort values share one rank), in the order of the ranks and, on a tie,
    of the rows."""
    found: list[dict[str, Any]] = []
    values = sorted({value for _key, value in keys})
    rank = {value: index for index, value in enumerate(values)}
    for key, value in sorted(keys, key=lambda item: item[1]):
        found.append({"key": key, "rank": rank[value]})
    return found


def orders(rows: Sequence[Row], now: int) -> dict[str, list[dict[str, Any]]]:
    """The ranks of the subscriptions in the orders of "Sorted by" that follow a figure (2026-12-04). Subscriptions of
    one rank are equal for the order: the client orders them by name, as in "alphabetical", which is the client's alone
    (the names are sealed):

    - `least_free`: by the one figure ascending, one without a figure last;
    - `usable_again`: the ones usable now first, then the not usable ones by the time they are usable again (soonest
      first, an unknown time after them), one without a figure last."""
    figures = [(row.key, account_free(row, now)) for row in rows]

    def free(figure: Figure | None) -> tuple[int, float]:
        return (1, 0.0) if figure is None else (0, figure.free)

    def again(figure: Figure | None) -> tuple[int, float]:
        if figure is None:
            return (3, 0)
        if figure.usable:
            return (0, 0)
        return (2, 0) if figure.at is None else (1, figure.at)

    return {
        "least_free": _ranks([(key, free(figure)) for key, figure in figures]),
        "usable_again": _ranks([(key, again(figure)) for key, figure in figures]),
    }


def lines_of(rows: Sequence[Row], now: int) -> list[tuple[str, str]]:
    """The lines of the chart and the preview: every category and provider of the rows that verify."""
    return list(line_totals([row for row in rows if not unverifiable(row)], now))


def variant(
    rows: Sequence[Row], fable: bool, now: int, course: dict[str, Any] | None, ahead: int | None = None
) -> dict[str, Any]:
    """Every figure of the page with the switch "Fable" off or on (`course`: its course, None without a span; `ahead`:
    the length of the chart's preview in ms, None without one)."""
    shown = for_fable(rows, fable)
    lines = lines_of(rows, now)
    return {
        "subscriptions": [subscription(row, now) for row in shown],
        "orders": orders(shown, now),
        "sections": sections(shown, now),
        "preview": preview(shown, lines, now),
        "ahead": None if ahead is None else preview(shown, lines, now, ahead),
        "history": course,
    }


@dataclass(frozen=True)
class PreparedCourse:
    """The prepared series of a request's course (`agent_hub.subscriptions.courses.read`), the key of the series of
    each row that verifies, in the order of the rows (`series_key`; None: a row the request computes from its samples,
    `live`), the time of the last pass that prepared every series with samples (`courses.filled`), and per series key
    the scope the request expects of it (`scopes`: the caller for an own record, the token file's scope now; module
    docstring of `agent_hub.subscriptions.courses`)."""

    series: dict[str, courses.Series]
    keys: list[str | None]
    filled_at: datetime | None = None
    scopes: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Inputs:
    """What the figures are computed from, read in one transaction (`read`): the rows and, with a span, the prepared
    series of its course (`prepared`, `agent_hub.subscriptions.courses`) and the database's rows of the samples of the
    rows whose course is not prepared (`own`: of the records, `history.own_rows` and `history.shared_rows`; `files`: per
    granted organization the token files such a record is named like, `history.named_rows`), which `course_of` turns
    into samples outside the transaction. The job that prepares the series (`agent_hub.subscriptions.prepared`) gives
    the same rows of a piece (`own`: per record, `files`: per organization `history.operator_label_rows`)."""

    rows: list[Row]
    own: list[tuple[Any, ...]] | None = None
    files: list[list[tuple[Any, ...]]] | None = None
    prepared: PreparedCourse | None = None
    tail: Tail | None = None


@dataclass(frozen=True)
class Tail:
    """The last step of a span that its end cuts (`last_step`), of the rows whose prepared series holds it: their keys
    and the database's rows of their samples in that step (`own`: `history.own_rows` of the records, `files`: per
    granted organization `history.file_tail_rows`), which the request computes as it computes a row without a series."""

    keys: frozenset[str]
    own: list[tuple[Any, ...]]
    files: list[list[tuple[Any, ...]]]


def last_step(span: history.Query) -> history.Query | None:
    """The last step of `span` from its start to `until` when `until` cuts it (a span of no whole number of steps, as
    the default end now gives it), else None. A prepared series holds the whole step, computed from the samples up to
    the step's end, which lie after `until`: the request computes that step of its prepared rows from their samples
    before `until`, as it computes a row without a series (Review 2 of #2028 at 46899235)."""
    start = span.since + timedelta(seconds=(history.steps_of(span) - 1) * span.step)
    if start + timedelta(seconds=span.step) <= span.until:
        return None
    return history.Query(start, span.until, span.step)


def holds(series: courses.Series | None, moment: datetime, step: int) -> bool:
    """`series` holds the step that starts at `moment`."""
    if series is None:
        return False
    index = int((moment - series.since).total_seconds()) // step
    return 0 <= index < len(series.codes)


def series_key(row: Row, user: UUID | str, named: Iterable[str] = ()) -> str | None:
    """The prepared series of a row (`agent_hub.subscriptions.courses`): a token file's as `user` is shown it, an own
    record's (as `history.OWN_SAMPLES` read it); None for a row whose course is not prepared (option 3 of #2028), a
    subscription of another owner and a record whose name is one of `named` (the keys of the names of the token files
    the caller's granted organizations list now: the record takes the file's part where it has none of its own,
    `sources`)."""
    if row.source == "operator":
        return courses.file_series(user, row.key.removeprefix("operator:"))
    if row.source == "shared" or (row.name is not None and row.name in named):
        return None
    return courses.record_series(row.key)


def live(rows: Sequence[Row], prepared: PreparedCourse) -> list[Row]:
    """The rows of `rows` (those that verify, in the order of `prepared.keys`) the request computes from their samples
    (`series_key` None)."""
    return [row for row, key in zip(rows, prepared.keys, strict=True) if key is None]


def prepared_columns(series: courses.Series | None, span: history.Query, count: int) -> Columns:
    """A prepared series' parts of the `count` steps of `span`: those it holds, no sample for the others."""
    if series is None:
        return Columns(bytes(count), [nan] * count, [nan] * count)
    first = int((span.since - series.since).total_seconds()) // span.step
    held = len(series.codes)
    low, high = max(first, 0), min(first + count, held)
    before, after = max(0, -first), max(0, count - max(0, -first) - max(0, high - low))
    if high <= low:
        return Columns(bytes(count), [nan] * count, [nan] * count)
    return Columns(
        bytes(before) + series.codes[low:high] + bytes(after),
        [nan] * before + series.general[low:high].tolist() + [nan] * after,
        [nan] * before + series.fable[low:high].tolist() + [nan] * after,
    )


def prepared_steps(
    rows: Sequence[Row], prepared: PreparedCourse, span: history.Query
) -> tuple[list[Columns | None], datetime | None]:
    """Each row's `Columns` over the steps of `span` from its prepared series (None for a row the request computes from
    its samples, `live`), and the oldest preparation of the series used (None without one). Each row takes the parts
    of its own series only, never of another series: a step the series does not hold has no sample. A token file's
    series of another scope than the request expects (`PreparedCourse.scopes`: a file whose devices changed since its
    preparation) is none until the job computes it again; before the first pass that prepared every series with
    samples (`filled_at` None) no token file has a part: the course would be a partial one. An own record has a key only
    when its series of the expected scope was read (`read`), so it always has its series."""
    count = history.steps_of(span)
    found: list[Columns | None] = []
    times: list[datetime] = []
    for row, key in zip(rows, prepared.keys, strict=True):
        if key is None:
            found.append(None)
            continue
        series = courses.of_scope(prepared.series.get(key), prepared.scopes.get(key, ""))
        if row.source == "operator" and prepared.filled_at is None:
            series = None
        if series is not None:
            times.append(series.prepared_at)
        found.append(prepared_columns(series, span, count))
    return found, min(times, default=None)


@dataclass(frozen=True)
class CourseRows:
    """The rows of a user (`course_rows`) with what the samples of their course are read for: the granted
    organizations of the token files and the subscriptions of other owners the user's sessions may use."""

    rows: list[Row]
    orgs: list[UUID]
    usable: list[Shared]
    labels: list[str]
    """The token files the granted organizations list now (`_files`), also those folded into a record named like
    them: the files of the course (`sources` takes them by their name)."""


def operator_file_rows(connection: Connection, user: UUID, platform: PlatformState | None, now: datetime) -> CourseRows:
    """The token files `user` is shown (`_files` of the granted organizations, `file_row`) with those organizations;
    none without the platform role `operator` (the job that prepares the course, `agent_hub.subscriptions.prepared`)."""
    orgs = _granted(connection, user, platform)
    entries = _files(connection, orgs, now)
    return CourseRows([file_row(entry) for entry in entries], list(orgs), [], [entry["label"] for entry in entries])


def operators(platform: PlatformState | None) -> list[str]:
    """The users with the platform role `operator`: the only ones shown token files (`_granted`)."""
    return [] if platform is None else sorted(user for user, role in platform.roles if role == OPERATOR_ROLE)


def course_rows(
    connection: Connection,
    user: UUID,
    query: Query,
    platform: PlatformState | None,
    now: datetime,
    *,
    programs: bool = False,
) -> CourseRows:
    """The rows of `user` (module docstring) and the scopes of their samples; `programs` as for `read`."""
    orgs = _granted(connection, user, platform)
    usable = usable_by(connection, user, platform)
    entries = _files(connection, orgs, now)
    rows = subscription_rows(
        _records(connection, user, query, now, platform),
        entries,
        shared_rows(connection, usable, now, platform),
        program_rows(connection, user, now, platform) if programs else (),
    )
    return CourseRows(rows, list(orgs), list(usable), [entry["label"] for entry in entries])


def read(
    connection: Connection,
    user: UUID,
    query: Query,
    platform: PlatformState | None,
    now: datetime,
    *,
    programs: bool = False,
) -> Inputs:
    """The rows and, with a span, the course of the span (module docstring): the reads of the answer, nothing computed
    yet (`compute` runs outside the transaction). The course of a token file and of an own record without a sample of
    another owner is the one the job prepared (`agent_hub.subscriptions.courses`, ADR-1191 section 4: computing it here
    read 72,200 samples at 200 subscriptions over 90 days); every other row's samples are read here as the request read
    them before #2028, restricted to those rows (`live`, option 3 of #2028: a subscription of another owner, a record
    named like a token file with that file's samples, an own record without a prepared series of the caller - one with
    a sample of another owner, or one the job has not prepared yet). `programs`: the switch `multi_agent` is on, so the
    caller's own subscription logins of the second agent program are rows too (`program_rows`); off, they are read not
    at all."""
    if query.span is not None:
        courses.checked(query.span, now)  # a span the job prepares, before any read
    found = course_rows(connection, user, query, platform, now, programs=programs)
    rows = found.rows
    if query.span is None:
        return Inputs(rows)
    span = query.span
    countable = [row for row in rows if not unverifiable(row)]
    named = {name_key(label) for label in found.labels}
    wanted = [series_key(row, user, named) for row in countable]
    # the scope each series must have (`agent_hub.subscriptions.courses`): the caller for an own record, a token file's
    # devices that list it now, each of the rule of now (`courses.RULE`)
    devices = {str(org): history.file_devices(connection, org) for org in found.orgs} if found.labels else {}
    scopes: dict[str, str] = {}
    for row, key in zip(countable, wanted, strict=True):
        if key is None:
            continue
        if row.source == "operator":
            scopes[key] = courses.file_scope(found.orgs, devices, row.key.removeprefix("operator:"))
        else:
            scopes[key] = courses.record_scope(user)
    series = courses.read(connection, [key for key in wanted if key is not None], span)
    # an own record without its series of the caller (a sample of another owner, not prepared yet, another owner when
    # it was prepared) is computed from its samples
    keys = [
        None
        if key is not None and row.source != "operator" and courses.of_scope(series.get(key), scopes[key]) is None
        else key
        for row, key in zip(countable, wanted, strict=True)
    ]
    course = PreparedCourse(series, keys, courses.filled(connection), scopes)
    tail = _tail(connection, user, countable, course, span, orgs=found.orgs, programs=programs)
    computed = [row for row, key in zip(countable, keys, strict=True) if key is None]
    if not computed:
        return Inputs(rows, prepared=course, tail=tail)
    # the reads of the request before #2028, of these rows only: the caller's samples of each (`OWN_SAMPLES`, also of
    # a subscription of another owner, as before), every sample of the subscriptions of other owners, the token files
    # a record is named like
    records = history.own_rows(connection, user, span, families=programs, records=[UUID(row.key) for row in computed])
    others = [UUID(row.key) for row in computed if row.source == "shared"]
    if others:
        records += history.shared_rows(connection, others, span)
    names = {row.name for row in computed if row.name is not None}
    labels = [label for label in found.labels if name_key(label) in names]
    files = [history.named_rows(connection, org, labels, span) for org in found.orgs] if labels else []
    return Inputs(rows, records, files, course, tail)


def _tail(
    connection: Connection,
    user: UUID,
    countable: Sequence[Row],
    course: PreparedCourse,
    span: history.Query,
    *,
    orgs: Sequence[UUID],
    programs: bool,
) -> Tail | None:
    """The samples of the last step of `span` that its end cuts (`last_step`) of the rows whose prepared series holds
    that step (`prepared_steps` takes their parts from it), restricted to them as `read` reads a row without a series:
    an own record's samples (`history.own_rows`), a token file's by its rule (`history.file_tail_rows`); None when the
    span ends with a whole step or no such row is prepared."""
    step = last_step(span)
    if step is None:
        return None
    held = [
        row
        for row, key in zip(countable, course.keys, strict=True)
        if key is not None
        and holds(courses.of_scope(course.series.get(key), course.scopes.get(key, "")), step.since, span.step)
        and (row.source != "operator" or course.filled_at is not None)
    ]
    if not held:
        return None
    records = [UUID(row.key) for row in held if row.source != "operator"]
    labels = [row.key.removeprefix("operator:") for row in held if row.source == "operator"]
    own = history.own_rows(connection, user, step, families=programs, records=records)
    files = [history.file_tail_rows(connection, org, labels, step) for org in orgs] if labels else []
    return Tail(frozenset(row.key for row in held), own, files)


def owner_keys(rows: Sequence[Row]) -> list[str]:
    """The keys of the subscriptions that ask the caller to act (`Row.asks`), in the order of the rows: the one rule
    behind the figure "Action needed" and the list "Waiting for your login or check" of the page (`owner_requests` of
    `GET /v1/me/subscriptions/summary`) and behind the tile "Needs a decision" (`owner_requests`). The rows of the page
    fold a token file named like one of the caller's records into that record (`subscription_rows` with the keys of the
    sealed names); the tile's rows have no names, so there such a file is a row of its own and the numbers can
    differ."""
    return [row.key for row in rows if row.asks]


def owner_requests(
    connection: Connection, user: UUID, platform: PlatformState | None, now: datetime, *, programs: bool = False
) -> int:
    """How many of the caller's subscriptions ask their owner to act (`subscription_requests` of `GET
    /v1/me/attention/summary`, the tile "Needs a decision"), from the database (owner rule 2026-12-10): `owner_keys`
    of the caller's records, with `programs` (the switch `multi_agent` on) of the caller's own subscription logins of
    the second agent program (`program_rows`) and, for the holder of the role `operator`, the token files of the
    granted organizations. Without the keys of the sealed names no token file is matched to a record - an unreadable
    token file named like one of the caller's records counts on its own here, while the page folds it into that record
    (`owner_keys`) - and the subscriptions of other owners are not read: they never ask the caller."""
    records = _records(connection, user, Query({}, None), now, platform)
    files = _files(connection, _granted(connection, user, platform), now)
    own = program_rows(connection, user, now, platform) if programs else ()
    return len(owner_keys(subscription_rows(records, files, programs=own)))


def org_owner_keys(connection: Connection, org: UUID, platform: PlatformState | None, now: datetime) -> list[str]:
    """The keys of the organization's subscriptions that ask its admins to act (ADR-1892): `owner_keys` over the
    organization's records (`_records` with the organization as owner) - the rule of the tile (`org_requests`) and of
    `owner_requests` of `GET /v1/orgs/{org}/subscriptions`, which the page "My subscriptions" lists to every admin."""
    return owner_keys(subscription_rows(_records(connection, org, Query({}, None), now, platform), []))


def org_requests(connection: Connection, user: UUID, platform: PlatformState | None, now: datetime) -> int:
    """How many subscriptions of the organizations the caller is an active admin of ask their owner to act (ADR-1892):
    every admin sees the cases of the organization's subscriptions waiting for a login or check (`org_owner_keys`)."""
    return sum(len(org_owner_keys(connection, org, platform, now)) for org in orgowned.admin_orgs(connection, user))


def course_of(inputs: Inputs, span: history.Query, *, later_until: datetime | None = None) -> Course:
    """The samples of the course, built from the database's rows (`Inputs.own` and `Inputs.files`, the reads of a piece
    of the job that prepares the course, `agent_hub.subscriptions.prepared`; no rows, no samples). `later_until`: the
    end of the whole span the piece `span` is part of, up to which a token file's later entries are built (default the
    piece's end): a reset at exactly the end of a piece is the entry of the piece's last step, as in one computation
    over the whole span."""
    until = span.until if later_until is None else later_until
    per_org = (history.operator_grouped(rows, until) for rows in inputs.files or ())
    return Course(_record_rows(inputs.own or ()), _file_samples(per_org, ms_of(span.since), span.step * 1000))


@dataclass(frozen=True)
class OrgFigure:
    """The headline "net free" of an organization (module docstring): the mean figure, the time of its oldest reading
    and how many subscriptions it counts."""

    free_percent: float
    measured_at: datetime
    accounts: int


def org_rows(
    connection: Connection,
    org: UUID,
    now: datetime,
    platform: PlatformState | None,
    devices: Sequence[UUID | str] | None = None,
    *,
    admin: bool = False,
) -> list[Row]:
    """The rows of the subscriptions the sessions of `org` may use (module docstring): the token files while the
    verified platform log grants it the operator's subscriptions, then the further subscriptions the one rule releases
    for it - the order of the rows of a viewer without own records (`subscription_rows`), so both sum alike.
    `devices`: only the further subscriptions whose owner's records one of these devices opens
    (`agent_hub.credentials.eligibility.eligible_owners_of`: the rule of `eligible_owners`, which the decision of a
    session's access applies, `agent_hub.models.access._shared`, in one statement for every device) - the
    subscriptions the sessions on these devices may actually run on; None: all of them. For an admin's private
    organization while the switch `admin_private_accesses` is on (`admin`, ADR-1907) also those of the organizations
    its sessions are served for (`shared.admin_orgs_of`), as they are placed on them; never the other way."""
    served = [org, *(UUID(found) for found in admin_orgs_of(connection, [str(org)], on=admin))]
    # the read holds the volume bound itself for an admin's private organization (ADR-1907 section 7a)
    private = str(org) if len(served) > 1 else None
    releases = released_in(connection, [str(found) for found in served], platform, private=private)
    if devices is not None:
        # imported here: only the urgency figure asks for it, and the summary's import graph stays as it was
        from agent_hub.credentials.eligibility import eligible_owners_of  # noqa: PLC0415

        opened = eligible_owners_of(connection, devices, {str(release.owner) for release in releases})
        releases = [release for release in releases if UUID(str(release.owner)) in opened]
    usable = [
        Shared(release.id, release.owner, bool(release.pooled), release.named, release.pooled) for release in releases
    ]
    granted = [found for found in served if platform is not None and platform.operator_subscribed(str(found))]
    files = [file_row(entry) for entry in _files(connection, granted, now)]
    return [*files, *shared_rows(connection, usable, now, platform)]


def org_figure(rows: Sequence[Row], now: datetime, *, fable: bool) -> OrgFigure | None:
    """The headline of `workspace` (`totals`) over `rows` as the switch "Fable" counts them (`for_fable`); None when no
    subscription has a figure."""
    shown = [row for row in for_fable(rows, fable) if row.category == WORKSPACE]
    headline = totals(shown, ms_of(now))["headline"]
    if headline is None:
        return None
    return OrgFigure(headline["free_percent"], parse_time(headline["measured_at"]), headline["accounts"])


class _CollectorPause:
    """The cyclic garbage collector paused while at least one summary is computed (`compute`), and on again after the
    last one only if it was on before the first (another pause of the process is kept). A summary of 200 subscriptions
    over 90 days builds about a million small objects that form no cycle - samples, readings, windows, figures -, and
    each collection the allocations trigger walks the objects of the process: about half of the summary's time in a
    test process, more in one that holds more (run 49664884862 measured above 2.5 s for 0.45 s of computing). The
    objects are freed by their reference counts as before; only the search for cycles waits until the summary ends.
    `compute` runs in a thread of its own (`routes.py`), so the count is kept under a lock."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.depth = 0
        self.restore = False

    def __enter__(self) -> None:
        with self.lock:
            if self.depth == 0:
                self.restore = gc.isenabled()
                gc.disable()
            self.depth += 1

    def __exit__(self, *_: object) -> None:
        with self.lock:
            self.depth -= 1
            if self.depth == 0 and self.restore:
                gc.enable()


_PAUSE = _CollectorPause()


def compute(inputs: Inputs, query: Query, now: datetime) -> dict[str, Any]:
    """`GET /v1/me/subscriptions/summary` from what `read` read (module docstring), with the collector of cycles paused
    (`_CollectorPause`)."""
    with _PAUSE:
        return _compute(inputs, query, now)


def course_steps(
    inputs: Inputs,
    prepared: PreparedCourse,
    span: history.Query,
    now: int,
    *,
    variants: tuple[bool, ...] = (False, True),
) -> tuple[list[Columns], datetime | None]:
    """Each row's `Columns` that verifies (`unverifiable`), in the order of the rows: from its prepared series
    (`prepared_steps`), or from its samples read in the request's transaction (`live`: `course_of` and `series_steps`
    of those rows, as the request computed every row before #2028), with the oldest preparation of the series used. A
    last step that the span's end cuts is computed from the samples of that step (`Inputs.tail`, `last_step`) also for
    a row whose series holds it, never taken from the series."""
    countable = [row for row in inputs.rows if not unverifiable(row)]
    found, prepared_at = prepared_steps(countable, prepared, span)
    computed = live(countable, prepared)
    rest = iter(series_steps(course_of(inputs, span), computed, span, now, variants=variants) if computed else ())
    steps = [next(rest) if columns is None else columns for columns in found]
    tail, step = inputs.tail, last_step(span)
    if tail is None or step is None:
        return steps, prepared_at
    cut = [row for row in countable if row.key in tail.keys]
    course = course_of(Inputs(cut, tail.own, tail.files), step)
    ends = dict(zip((row.key for row in cut), series_steps(course, cut, step, now, variants=variants), strict=True))
    for index, row in enumerate(countable):
        if row.key in ends:
            columns, end = steps[index], ends[row.key]
            steps[index] = Columns(
                columns.codes[:-1] + end.codes,
                [*columns.general[:-1], *end.general],
                [*columns.fable[:-1], *end.fable],
            )
    return steps, prepared_at


def _compute(inputs: Inputs, query: Query, now: datetime) -> dict[str, Any]:
    rows, at = inputs.rows, ms_of(now)
    charts: dict[bool, dict[str, Any] | None] = {False: None, True: None}
    if inputs.prepared is not None and query.span is not None:
        countable = [row for row in rows if not unverifiable(row)]
        steps, prepared_at = course_steps(inputs, inputs.prepared, query.span, at, variants=query.variants)
        made = course_values(countable, lines_of(rows, at), steps, query.span, variants=query.variants)
        # no series used: the time of the last pass that prepared every series with samples
        prepared_at = prepared_at or inputs.prepared.filled_at
        if prepared_at is not None:
            for chart in made.values():
                chart["prepared_at"] = format_time(prepared_at)
        charts = {**charts, **made}
    # the same for both variants: in every answer, also one that computes only one variant (SUB-VARIANT)
    asking = owner_keys(rows)
    return {
        "at": when(at),
        "owner_requests": {"count": len(asking), "subscriptions": asking},
        "general": variant(rows, False, at, charts[False], query.ahead) if False in query.variants else None,
        "fable": variant(rows, True, at, charts[True], query.ahead) if True in query.variants else None,
    }
