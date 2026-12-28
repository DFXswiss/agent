"""The figures of "My subscriptions", computed once (ADR-091 sections 3, 3b-3d as of 2026-12-04; 03-api.md section
4.8): `GET /v1/me/subscriptions/summary`.

The pages "My subscriptions" and "All subscriptions" (`web/src/ui/screens/subscriptions/`) and the agent tool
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
Asked with `list=one` (PR-3381, `agent_hub.subscriptions.onelist`), the own subscriptions of both providers are rows of
one kind instead: source `record`, made by `_records` alone, their need in the list of the subscriptions and no
`program`. An older client, which does not ask, keeps the row with the source `program`.

**One figure per subscription** (`account_free`): what is left is the product of the shares left of its counted
windows (the 5 hours and the week; a token file its fullest window; with "Fable" also the week of Fable, of the week and
the week of Fable only the fuller one, `factors`), 0 % while the hub's state counts it as not usable, and the time it
is usable again (the release) or its tightest counted window resets.

**Totals** (`totals`) per category (`sections`) and per category and provider (`groups`): the headline is the mean of
the figures of the subscriptions of the category (unreadable ones, ones without a reading and ones without a figure left
out, `subscriptions` says why), `usable` of `counted` ("usable now: x of y", never one only to look at or one that does
not verify), `unreadable`, `view_only`, `unverifiable` and the next release; and, so that no client counts the rows
itself (SUB-OVERVIEW-COUNTS), how many subscriptions it holds (`total`), how many of them ask the caller to act
(`asking`) and how many its headline leaves out per reason (`left_out`). A variant names how many subscriptions it
holds as well (`total`).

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
(now for the step that holds now) with their newest measurement then, null for a step in which no subscription of the
line was measured in the step or at most `STALE_MS` before its end and for a step that starts after now. Every value is
read from the rows prepared with the samples, never from a sample (`agent_hub.subscriptions.stepcourse`, ADR-2721), for
the span the prepared rows hold (`stepcourse.held`; `history` names it). The course is read in pages of subscriptions
(`agent_hub.subscriptions.coursepages`, ADR-2469) and answered whole; `history_page` names how many it counts and
whether the prepared rows are complete. The answer is made outside the request (`agent_hub.subscriptions.orders`): read
in one transaction (`read`), computed afterwards (`compute`).

**Requests** (`owner_requests`, once for both variants and in every answer, also one with `variant`): the keys of the
subscriptions that ask the caller to act (`owner_keys`) and their number, the figure "Action needed" of the page and
its list "Waiting for your login or check"; the tile "Needs a decision" counts by the same rule (`owner_requests`),
without the keys of the sealed names, so there a token file is never taken for the record of its name.

Every figure comes twice: `general` and `fable` (the switch "Fable" of the page, ADR-091 section 3a: on, only what is
left for Fable counts). With `variant` (SUB-VARIANT) only the one asked for is computed and the other one is null: the
page shows one at a time (06-web.md section 12.2a). Times are those of the hub's clock (`at`).

With `limit` (1 to 200), `sort` (`least_free`, the default, or `usable_again`) or `before` each variant lists only the
subscriptions of one page in that order (`_listed`), with `next_before`; every figure, `total` too, stays
the one of all of them. A cursor holds the figures of one variant, so `before` goes only with `variant`.
With `part` the answer is one page of one list instead (`PARTS`, `part_page`), made from the same rows.

**The figure of an organization** (ADR-1148 section 1): beside the figure per viewer, the same headline "net free" of
`workspace` over the subscriptions the sessions of one organization may use - `org_rows` gives the rows, `org_figure`
the headline of a variant (`OrgFigure`, None without a figure). The rows are the further subscriptions the one rule
releases for the organization (`agent_hub.subscriptions.shared.released_in`: named by their use, or the operator's
pool while the verified platform log grants it), built by `shared_rows`, and, while the log grants it the operator's
subscriptions, the token files of `operator_subscriptions` (`file_row`, once per label by `newest_files`), and the
subscriptions of a further program's family the organization holds (`shared.org_programs`, their family as provider).
A stored subscription no list shows yet is in no figure (`shared.listed`, ADR-1892 sections 6d and 6e).
The headline is one per program (`provider`): a session draws only on its own program's subscriptions, so the mean over
both would judge it by a quota it cannot use (`agent_hub.urgency.rule.VARIANTS`). No own
subscription of a member counts: it serves only its owner's sessions. No other module computes this figure.
"""

from __future__ import annotations

import hashlib
import re
from bisect import bisect_left
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any
from uuid import UUID

import psycopg

from agent_hub import collector
from agent_hub.credentials.records import MAX_SUBSCRIPTIONS, SUBSCRIPTION, Identity
from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.errors import HubError
from agent_hub.events import ordered as paging
from agent_hub.log.platform import PlatformState
from agent_hub.models import limits
from agent_hub.models.quotas import further_state, is_fable, operator_subscriptions, unopened
from agent_hub.orgs.logs import member_orgs
from agent_hub.subscriptions import coursepages, history, onelist, orgowned, outcomes
from agent_hub.subscriptions import verdict as verdict_rule
from agent_hub.subscriptions.shared import (
    Shared,
    admin_orgs_of,
    admin_within_bound,
    listed,
    org_programs,
    records_devices,
    released_in,
    usable_by,
)
from agent_hub.subscriptions.store import (
    FamilyRecord,
    access_keys,
    blocked_since,
    family_records,
    need_of,
    owner_records,
    provider_of,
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
FAMILIES = ("claude", "openrouter", "openai", "google")
"""Every provider family of the contract (ADR-1027): the values of `provider`."""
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
class Page:
    """At most `limit` subscriptions in the order `sort` (`orders`) after the cursor `before`."""

    limit: int
    sort: str
    before: str | None


@dataclass(frozen=True)
class Part:
    """One page of one list of the summary (`part`), without its other figures: at most `limit` entries after the cursor
    `before`; `fable` the variant of the lists that depend on it; `category` and `provider` name the total whose
    `parts` are asked for, `provider` also narrows `subscriptions`, listed in the order `sort`."""

    name: str
    limit: int
    before: str | None
    fable: bool = False
    category: str | None = None
    provider: str | None = None
    sort: str = "least_free"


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
    open_end: bool = False
    """A span asked for without `until` ends when its work begins (`begun`)."""
    page: Page | None = None
    """The rows of a variant's `subscriptions` the answer lists (`limit`, `sort`, `before`), None: every one."""
    part: Part | None = None
    """The one list the answer is a page of, None: the summary."""

    def begun(self, now: datetime) -> Query:
        """The query whose work begins at `now`, after the request that asked for it (`agent_hub.subscriptions.orders`).
        The span was checked at the request; `stepcourse.held` keeps its steps within their bound."""
        if self.span is None or not self.open_end:
            return self
        return replace(self, span=replace(self.span, until=max(self.span.until, now)))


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
    clients are not read: what a client could open never changes a figure; nor is `cursor`, by which one read the
    course of an earlier hub page by page: every answer holds the whole course."""
    names: dict[str, str] = {}
    for item in _ids(params.get("names"), "/names"):
        record, _, key = item.partition(":")
        if ID_RE.fullmatch(record) is None or KEY_RE.fullmatch(key) is None or record in names:
            raise HubError("request_invalid", detail={"pointers": ["/names"]})
        names[record] = key
    since, until, step = params.get("since"), params.get("until"), params.get("step")
    span = None if since is None and until is None and step is None else history.checked(since, until, step, now)
    ahead, variants = _ahead(params.get("ahead"), span), _variants(params.get("variant"))
    part = _part_of(params, spanned=span is not None)
    return Query(names, span, ahead, variants, until is None, None if part is not None else _page(params), part)


PARTS: dict[str, tuple[type[paging.Scalar], ...]] = {
    "owner_requests": (int, str),
    "urgency_holds": (int, str),
    "parts": (int, float, str),
    "subscriptions": (int, float, str),
}
"""The lists of the summary that are read page by page (`part`), each with the types of its places (`part_page`):
`owner_requests` the longest waiting first, `urgency_holds` the organization with the most held tasks first, `parts`
(the subscriptions of one total) and `subscriptions` by their figure."""


def _part_of(params: Mapping[str, str | None], *, spanned: bool) -> Part | None:
    """`part` with `section`, `provider`, `sort`, `before` and `limit`; `400 request_invalid` at the first one that is
    unknown, missing or no matter of the list."""
    name, variant, provider = params.get("part"), params.get("variant"), params.get("provider")
    section, sort, before = params.get("section"), params.get("sort"), params.get("before")
    judged = name in ("parts", "subscriptions")
    wrong = {
        "/part": name is not None and name not in PARTS,
        "/since": name is not None and spanned,
        "/variant": judged and variant is None,
        "/section": (name == "parts") != (section is not None) or section not in (None, *CATEGORIES),
        "/provider": provider is not None and (not judged or provider not in FAMILIES),
        "/sort": name is not None and sort is not None and (name != "subscriptions" or sort not in SORTS),
    }
    for pointer, found in wrong.items():
        if found:
            raise HubError("request_invalid", detail={"pointers": [pointer]})
    if name is None:
        return None
    if before is not None:
        paging.parsed(before, PARTS[name])  # refused at the request, not by the work of its order
    return Part(name, paging.size(params.get("limit")), before, variant == "fable", section, provider, sort or SORTS[0])


PLACE = (int, float, str)
"""The types of the place of a row in `orders`, for the cursor of a page: its rank value and its key."""


def _page(params: Mapping[str, str | None]) -> Page | None:
    """`limit`, `sort` and `before`: a cursor holds figures of one variant, so it goes only with `variant`."""
    limit, sort, before = params.get("limit"), params.get("sort"), params.get("before")
    if limit is None and sort is None and before is None:
        return None
    if sort is not None and sort not in SORTS:
        raise HubError("request_invalid", detail={"pointers": ["/sort"]})
    if before is not None:
        if params.get("variant") is None:
            raise HubError("request_invalid", detail={"pointers": ["/before"]})
        paging.parsed(before, PLACE)  # refused at the request, not by the work of its order
    return Page(paging.size(limit), sort or SORTS[0], before)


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
    asks_since: int | None = None
    """Since when it asks: the time of its need, None for a token file (its reading's time stands for it)."""
    provider: str = PROVIDER
    """The provider family it is a subscription of: `PROVIDER` for the first program's, the family of the second
    agent program's own subscription login (`program_rows`)."""
    program: dict[str, Any] | None = None
    """The second agent program's own subscription login (`program_rows`): what the client shows of it besides the
    figures - its `need` (`store.need_of`), as `GET /v1/me/subscriptions` names it for a record of the first
    program; None for every other row."""
    failure: dict[str, Any] | None = None
    """Why its measurement gave no reading (`{cause, at}`, `agent_hub.subscriptions.outcomes`); None with a reading."""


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


def unread_usage(value: Usage | None, reading: dict[str, Any] | None, *, blocked: bool) -> Usage | None:
    """The state of a record with its newest `reading`: `other` for one whose reading the provider refused - never
    usable, in no figure and without a release (`quotas.unread`) -, unless the hub keeps a limit of it: a block
    (`blocked`) or one with an end stays `exhausted`."""
    if value is None or reading is None or not reading["unreadable"] or blocked or value.release is not None:
        return value
    return Usage("other", None, None)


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
    # a token file has no report of its own about a failed read: only a file the device ignores names why
    cause = "unopened" if state == "ignored" else outcomes.UNNAMED
    failure = None if fetched is not None else {"cause": cause, "at": None}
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
        failure=failure,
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
        return "failed", None, None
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


def reading_free(
    reading: Reading | None,
    usage: Usage | None,
    *,
    fable_windows: tuple[Window, ...] | None,
    now: int,
    fable: bool,
) -> float | None:
    """The figure before the row's verdict: what a reading and the state of the variant give at `now`, whatever row
    shows them (the steps of the course keep it per sample, `agent_hub.subscriptions.steps`)."""
    if reading is None or reading.unreadable:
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


LEFT_OUT = ("unverifiable", "failed", "unreadable", "no-figure")
"""Why a headline leaves a subscription out (`_part`)."""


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
        "total": len(members),
        "asking": len(owner_keys(members)),
        "left_out": {reason: sum(1 for _row, left, _free, _at in parts if left == reason) for reason in LEFT_OUT},
        # each part names its provider itself (SUB-PROVIDER), so a category of several needs no join by key
        "subscriptions": [
            {"key": row.key, "provider": row.provider, "free_percent": free, "left": left}
            for row, left, free, _at in parts
        ],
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
                # of one provider alone the totals of the category are the provider's: the same rows in the same order
                **(made[0][2] if len(made) == 1 else totals(ordered_rows, now)),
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
    """The outlook of a subscription (`Outlook`); None for one its line leaves out now (`_part`: failed,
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


def state_at(usage: Usage | None, at: int) -> Usage | None:
    """A record's state at `at`: a used-up one whose release has passed by then is usable again (an unknown release
    stays used up)."""
    if usage is not None and usage.state == "exhausted" and usage.release is not None and usage.release <= at:
        return Usage("usable", None, None)
    return usage


class FileSeries:
    """The samples of a token file: the newest read one before a time, one of a device that never read the file only
    without one (the page keeps the newest read of a label)."""

    def __init__(self, samples: Sequence[FileSample]) -> None:
        self.read = Series([sample for sample in samples if sample.entry["fetched_at"] is not None])
        self.all = Series(samples)

    def before(self, end: int) -> FileSample | None:
        return self.read.before(end) or self.all.before(end)


def sample_free(sample: Sample, at: int, fable: bool) -> float | None:
    """The figure `sample` gives its subscription at `at` with the switch "Fable" off or on, before the verdict of the
    row that shows it (`unverifiable` leaves a row out at the read): a record's reading with its state at `at`
    (`state_at`), a token file's entry at `at` (`entry_at`, `file_row`). The prepared rows of the course keep it per
    sample (`agent_hub.subscriptions.steps`)."""
    if isinstance(sample, RecordSample):
        usage = state_at(sample.fable_usage if fable else sample.usage, at)
        return reading_free(sample.reading, usage, fable_windows=None, now=at, fable=fable)
    file = file_row(entry_at(sample, at))
    usage = file.fable_usage if fable else file.usage
    return reading_free(file.reading, usage, fable_windows=file.fable_windows, now=at, fable=fable)


def file_sample_of(at: int, value: dict[str, Any]) -> FileSample:
    """One sample of a token file from `history.file_sample` (its entry and the later ones), as the course reads it."""
    later = sorted(
        ((ms_of(parse_time(found["from"])), found["entry"]) for found in value.get("later", [])),
        key=lambda pair: pair[0],
    )
    return FileSample(at, value["entry"], tuple(later))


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


def record_sample(at: int, reading: dict[str, Any], state: dict[str, Any], fable: dict[str, Any]) -> RecordSample:
    """One sample of a record: its reading and both states as the hub stores them."""
    return RecordSample(
        at,
        Reading(ms_text(reading["fetched_at"]), bool(reading["unreadable"]), tuple(_windows(reading["windows"]))),
        _usage(state, fable=False),
        _usage(fable, fable=True),
    )


# --- the answer ---


def _granted(connection: Connection, user: UUID, platform: PlatformState | None) -> list[UUID]:
    """The organizations whose token files the caller is shown: none without the platform role `operator`."""
    if platform is None or not platform.has_role(str(user), OPERATOR_ROLE):
        return []
    return [org.id for org in member_orgs(connection, user) if platform.operator_subscribed(str(org.id))]


def _records(
    connection: Connection,
    user: UUID,
    query: Query,
    now: datetime,
    platform: PlatformState | None,
    *,
    stored: list[Identity] | None = None,
    active: Mapping[str, list[limits.Limit]] | None = None,
    listed: Sequence[Mapping[str, Any]] | None = None,
    check: bool = True,
) -> list[Row]:
    """The rows of the caller's own records of either provider, `stored` when the caller read them already; `active`:
    the limits that hold for their keys (`access_keys`) and `listed` their rows of `rows_for`, when the caller read
    them already. Nothing more is read for no record."""
    stored = owner_records(connection, user) if stored is None else stored
    if not stored:
        return []
    shared = {
        str(row[0])
        for row in connection.execute("SELECT credential_id FROM hub.subscription_use WHERE owner_id = %s", (user,))
    }
    # the hub's own verdict from the stored records and keys (`verdict_rule`), never what the client could open
    judged = verdict_rule.verdicts(connection, user, stored, platform, check=check)
    verdicts = {str(key): found for key, found in judged.items()}
    # the limits the hub keeps centrally (ADR-818 section 6): a block ends with a new login or, for a further record,
    # unless the block is confirmed, when its current version is shown to work after the block (`Row.blocked`)
    keys = {str(identity.id): access_keys(identity) for identity in stored}
    if active is None:
        active = limits.active(connection, (key for found in keys.values() for key in found), now)
    rows = []
    for item in rows_for(connection, user, now, stored, held=active) if listed is None else listed:
        record = item["id"]
        held = limits.state([limit for key in keys[record] for limit in active.get(key, [])])
        verdict = verdicts.get(record, UNVERIFIABLE)
        known = verdict == VERIFIED
        workspace = item["primary"] or record in shared or not known
        blocked = _blocked(held)
        usage, fable = usage_of(item["state"]), usage_of(item["fable_state"], fable=True)
        rows.append(
            Row(
                key=record,
                source="record",
                category=WORKSPACE if workspace else VIEW,
                verdict=verdict,
                reading=reading_of(item["reading"]),
                usage=unread_usage(usage, item["reading"], blocked=blocked) if known else None,
                fable_usage=unread_usage(fable, item["reading"], blocked=blocked) if known else None,
                fable_windows=None,
                # only an opened record has a name the client could send, and a token file is one of the first provider
                name=query.names.get(record) if known and item["provider"] == PROVIDER else None,
                entry=None,
                blocked=blocked,
                asks=known and item["need"] is not None and item["need"]["blocker"] is not None,
                failure=item["failure"],
                asks_since=None if item["need"] is None else ms_text(item["need"]["since"]),
                provider=item["provider"],
            )
        )
    return rows


def _blocked(limit: limits.Limit | None) -> bool:
    return limit is not None and limit.kind == limits.BLOCKED


PROGRAM = "program"
"""The source of the owner's own subscription login of the second agent program (`program_rows`)."""


def program_rows(
    connection: Connection,
    user: UUID,
    now: datetime,
    platform: PlatformState | None,
    *,
    found: list[FamilyRecord] | None = None,
    active: Mapping[str, list[limits.Limit]] | None = None,
) -> list[Row]:
    """The rows of the caller's own subscription logins of the second agent program, while the switch `multi_agent`
    is on (the caller of `read` decides; module docstring): one per family (`store.family_records`, its record and
    the newest reading the hub keeps of it in `subscription_quota`), by the record's ID, provider its family, category
    `workspace` (it serves only its owner's sessions, as the first program's primary record). Its state is the rule of
    a further subscription over that reading with the limit the hub keeps under the family's own key
    (`limits.own_key(user, family)`, `own:<family>:<owner>`; `quotas.further_state`, the state the family's own step of
    the decision reads, `agent_hub.models.access.program_step`), so a block of it is the block of that key; its need is
    `store.need_of` of its stored need (the measuring device's), that block and reading, and it asks the caller to act
    as an own record does. Its verdict is the
    one rule of the first program's own record (`verdict_rule.verdicts`, `platform` the verified platform state): the
    record is sealed under the owner's `CK` like the first program's (`agent_hub.crypto.credential.KINDS`), so its
    stored header, author key, signature and `CK` epoch are checked the same way; one that does not verify is
    `unverifiable` - no state, no need, in no figure and never usable, as `_records` treats such a record. One read of
    the records, one of the verdicts, one of the limits; `found` and `active`: the records and the limits that hold
    for their keys, when the caller read them already (`read`)."""
    found = family_records(connection, user) if found is None else found
    if not found:
        return []
    verdicts = verdict_rule.verdicts(connection, user, [item.identity for item in found], platform)
    keys = {item.family: limits.own_key(user, item.family) for item in found}
    active = limits.active(connection, list(keys.values()), now) if active is None else active
    rows = []
    for item in found:
        verdict = verdicts.get(item.identity.id, UNVERIFIABLE)
        known = verdict == VERIFIED
        held = active.get(keys[item.family], [])
        limit = limits.state(held)
        windows = None if item.reading is None else item.reading["windows"]
        wanted = need_of(item.need, item.reading, blocked_since(held)) if known else None
        state = usage_of(further_state(windows, now, limit))
        fable_state = usage_of(further_state(windows, now, limit, fable=True), fable=True)
        rows.append(
            Row(
                key=str(item.identity.id),
                source=PROGRAM,
                category=WORKSPACE,
                verdict=verdict,
                reading=reading_of(item.reading),
                usage=unread_usage(state, item.reading, blocked=_blocked(limit)) if known else None,
                fable_usage=unread_usage(fable_state, item.reading, blocked=_blocked(limit)) if known else None,
                fable_windows=None,
                name=None,
                entry=None,
                blocked=_blocked(limit),
                asks=wanted is not None and wanted["blocker"] is not None,
                asks_since=None if wanted is None else ms_text(wanted["since"]),
                provider=item.family,
                program={"need": wanted},
                failure=item.failure,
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
    organization's subscription login of a further program's family (`Shared.kind`, ADR-1882 as amended on
    2026-12-23) is such a row; every row names the provider of its record's kind and is verified as a record of
    that kind; a further one no device of the organization runs sessions on is not usable
    (`Shared.opened`, `quotas.unopened`)."""
    if held is None:
        held = limits.states(connection, [str(shared.id) for shared in usable], now)
    pairs = [(shared.id, shared.owner) for shared in usable]
    verdicts = verdict_rule.of_records(connection, pairs, platform, kinds={shared.kind for shared in usable})
    if readings is None:
        # every reading in one read (owner rule 2026-12-12: the page loads within 100 ms, also with hundreds of them)
        readings = readings_of(connection, [shared.id for shared in usable])
    failed = outcomes.failures(connection, [shared.id for shared in usable])
    return [
        replace(
            shared_row(shared, verdicts[shared.id], readings.get(shared.id), held.get(str(shared.id)), now),
            failure=outcomes.beside(failed.get(shared.id), readings.get(shared.id)),
        )
        for shared in usable
    ]


def shared_row(
    shared: Shared, verdict: str, reading: dict[str, Any] | None, limit: limits.Limit | None, now: datetime
) -> Row:
    """The row of one subscription of another owner (`shared_rows`): its verdict, newest reading (`readings_of`) and
    the limit the hub keeps for it (`limits.states`); a further record no device of the organization runs sessions on
    is not usable (`Shared.opened`, `quotas.unopened`). The access decision makes it only for the log of a candidate it
    excludes (`agent_hub.models.access._figure`)."""
    windows = None if reading is None else reading["windows"]
    known = verdict == VERIFIED
    state, fable_state = (further_state(windows, now, limit, fable=fable) for fable in (False, True))
    if not shared.opened:
        state, fable_state = unopened(state), unopened(fable_state)
    return Row(
        key=str(shared.id),
        source="shared",
        category=WORKSPACE,
        verdict=verdict,
        reading=reading_of(reading),
        usage=unread_usage(usage_of(state), reading, blocked=_blocked(limit)) if known else None,
        fable_usage=unread_usage(usage_of(fable_state, fable=True), reading, blocked=_blocked(limit))
        if known
        else None,
        fable_windows=None,
        name=None,
        entry=None,
        blocked=_blocked(limit),
        provider=provider_of(shared.kind),
    )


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
                failure=file.failure,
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
        "failure": row.failure,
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
    values = _rank_values(rows, now)
    return {sort: _ranks([(row.key, each[sort]) for row, each in zip(rows, values, strict=True)]) for sort in SORTS}


SORTS = ("least_free", "usable_again")
"""The orders of `orders`, the first one the order of a page without `sort`."""


def _rank_values(rows: Sequence[Row], now: int) -> list[dict[str, tuple[int, float]]]:
    """Per row the value each order of `orders` ranks it by."""

    def free(figure: Figure | None) -> tuple[int, float]:
        return (1, 0.0) if figure is None else (0, figure.free)

    def again(figure: Figure | None) -> tuple[int, float]:
        if figure is None:
            return (3, 0)
        if figure.usable:
            return (0, 0)
        return (2, 0) if figure.at is None else (1, figure.at)

    figures = [account_free(row, now) for row in rows]
    return [{"least_free": free(figure), "usable_again": again(figure)} for figure in figures]


def lines_of(rows: Sequence[Row]) -> list[tuple[str, str]]:
    """The lines of the chart and the preview: every category and provider of the rows that verify, in the order of
    `line_totals`, without a figure of them."""
    found = {(row.category, row.provider) for row in rows if not unverifiable(row)}
    return [line for category in CATEGORIES for line in sorted(found) if line[0] == category]


def variant(
    rows: Sequence[Row],
    fable: bool,
    now: int,
    course: dict[str, Any] | None,
    ahead: int | None = None,
    *,
    page: Page | None = None,
) -> dict[str, Any]:
    """Every figure of the page with the switch "Fable" off or on (`course`: its course, None without a span; `ahead`:
    the length of the chart's preview in ms, None without one; `page`: the rows to list, `_listed`)."""
    shown = for_fable(rows, fable)
    lines = lines_of(rows)
    listed: dict[str, Any] = {
        "subscriptions": [subscription(row, now) for row in shown],
        "orders": orders(shown, now),
        "sections": sections(shown, now),
    }
    found = {
        "total": len(shown),
        **(listed if page is None else _listed(listed, shown, now, page)),
        "preview": preview(shown, lines, now),
        "ahead": None if ahead is None else preview(shown, lines, now, ahead),
        "history": course,
    }
    if page is not None:
        for name in ("preview", "ahead"):
            found[name] = found[name] and _first_held(found[name], page.limit)
    return found


def _first_held(shown: dict[str, Any], limit: int) -> dict[str, Any]:
    """A preview with at most `limit` keys per reason in the `held` of its lines; their `count` stays the number of
    all."""
    lines = [
        {**line, "held": [{**item, "subscriptions": item["subscriptions"][:limit]} for item in line["held"]]}
        for line in shown["lines"]
    ]
    return {**shown, "lines": lines}


def _place(values: Mapping[str, tuple[int, float]], key: str) -> tuple[int, float, str]:
    group, value = values[key]
    return group, float(value), key


def _part_place(item: dict[str, Any]) -> tuple[int, float, str]:
    """The place of a part in its total, by its figure as `least_free`: the least free first, what is left out last."""
    free = item["free_percent"]
    return (1, 0.0, item["key"]) if free is None else (0, float(free), item["key"])


def _listed(whole: dict[str, Any], rows: Sequence[Row], now: int, page: Page) -> dict[str, Any]:
    """The lists of a variant for the subscriptions of one page: `subscriptions` in the order asked for, with
    `next_before`, in `orders` only the ranks of these subscriptions, and in every total of
    `sections` its first `limit` parts (`_part_place`); every figure, `total` too, as in the whole answer."""
    values = {row.key: value[page.sort] for row, value in zip(rows, _rank_values(rows, now), strict=True)}
    found = paging.page(
        whole["subscriptions"], lambda item: _place(values, item["key"]), PLACE, before=page.before, limit=page.limit
    )
    kept = {item["key"] for item in found.rows}

    def cut(part: dict[str, Any]) -> dict[str, Any]:
        parts = part["subscriptions"]
        shown = {
            **part,
            "subscriptions": sorted(parts, key=_part_place)[: page.limit],
        }
        return {**shown, "groups": [cut(group) for group in part["groups"]]} if "groups" in part else shown

    return {
        "subscriptions": found.rows,
        "next_before": found.next_before,
        "orders": {name: [item for item in ranks if item["key"] in kept] for name, ranks in whole["orders"].items()},
        "sections": [cut(section) for section in whole["sections"]],
    }


def _asks(row: Row) -> bool:
    return row.asks


def _waiting(row: Row) -> tuple[int, str]:
    """The place of a subscription that asks the caller to act: the longest waiting first."""
    since = row.asks_since if row.asks_since is not None else None if row.reading is None else row.reading.at
    return (ms_of(EPOCH) if since is None else since), row.key


def part_page(part: Part, rows: Sequence[Row], holds: Mapping[str, Any] | None, now: datetime) -> dict[str, Any]:
    """The answer to `part`: `at`, the page's `entries` with `next_before` and `total`, and the two variants null, as in
    an answer without figures. An entry has the form of its list in the summary; `holds` is `urgency_holds`, None while
    the switch is off."""
    at, forms = ms_of(now), PARTS[part.name]

    def page[T](items: Sequence[T], place: Callable[[T], paging.Key]) -> dict[str, Any]:
        found = paging.page(items, place, forms, before=part.before, limit=part.limit)
        return {"entries": found.rows, **found.extra()}

    if part.name == "urgency_holds":
        orgs = [] if holds is None else holds["orgs"]
        listed = page(orgs, lambda item: (-int(item["held"]), str(item["org_id"])))
    elif part.name == "owner_requests":
        listed = page(list(filter(_asks, rows)), _waiting)
        listed["entries"] = [row.key for row in listed["entries"]]
    else:
        shown = [
            row
            for row in for_fable(rows, part.fable)
            if part.category in (None, row.category) and part.provider in (None, row.provider)
        ]
        if part.name == "parts":
            listed = page(totals(shown, at)["subscriptions"], _part_place)
        else:
            values = {row.key: value[part.sort] for row, value in zip(shown, _rank_values(shown, at), strict=True)}
            listed = page(shown, lambda row: _place(values, row.key))
            listed["entries"] = [subscription(row, at) for row in listed["entries"]]
    return {"at": when(at), "general": None, "fable": None, "part": part.name, **listed}


@dataclass(frozen=True)
class Inputs:
    """What the figures are computed from, read in one transaction (`read`): the rows and, with a span, the prepared
    rows of the course."""

    rows: list[Row]
    course: coursepages.Course | None = None


NO_JIT = "SET LOCAL jit = off"
"""The first statement of `read`: the rule of the releases must run without JIT compilation
(`agent_hub.subscriptions.shared.released_in`), and no other statement of the summary gains from it, so the
transaction runs without it from here on instead of in a savepoint of that one read."""


def read(
    connection: Connection,
    user: UUID,
    query: Query,
    platform: PlatformState | None,
    now: datetime,
    *,
    programs: bool = False,
    one: bool = False,
) -> Inputs:
    """The rows and, with a span, the prepared rows of the course (module docstring): the reads of the
    answer, nothing computed yet (`compute` runs outside the transaction). `programs`: the switch `multi_agent` is on,
    so the caller's own subscription logins of the second agent program are rows too (`program_rows`); off, they are
    read not at all. `one`: the client asked for the one list of both providers (`onelist`), so those logins are rows of
    the caller's records like every other one. The limits of all records are one read: the answer is
    made beside the requests in the hub's one process, so every statement less counts for each of them (ADR-2721 point
    11)."""
    connection.execute(NO_JIT)
    orgs = _granted(connection, user, platform)
    usable = usable_by(connection, user, platform, jit_off=True)
    stored = onelist.records_of(connection, user, programs=programs) if one else owner_records(connection, user)
    logins = family_records(connection, user) if programs and not one else []
    active = limits.active(
        connection,
        [
            *(key for identity in stored for key in access_keys(identity)),
            *(str(shared.id) for shared in usable),
            *(limits.own_key(user, login.family) for login in logins),
        ],
        now,
    )
    rows = subscription_rows(
        _records(connection, user, query, now, platform, stored=stored, active=active),
        _files(connection, orgs, now),
        shared_rows(connection, usable, now, platform, held=limits.states_in(active)),
        program_rows(connection, user, now, platform, found=logins, active=active),
    )
    if query.span is None:
        return Inputs(rows)
    counted = [row for row in rows if not unverifiable(row)]
    course = coursepages.read(connection, user, counted, orgs, lines=lines_of(rows), span=query.span, now=now)
    return Inputs(rows, course)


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


def org_owner_keys(
    connection: Connection, org: UUID, platform: PlatformState | None, now: datetime, *, programs: bool = False
) -> list[str]:
    """The keys of the organization's subscriptions that ask its admins to act (ADR-1892): `owner_keys` over the
    organization's records (`_records` with the organization as owner), with `programs` (the switch `multi_agent` on)
    those of the second agent program alike (`orgowned.asked_records`) - the rule of the tile (`org_requests`) and of
    `owner_requests` of `GET /v1/orgs/{org}/subscriptions`, which the page `/subscriptions/orgs` lists to every admin
    (`org_asking`)."""
    return owner_keys(_org_records(connection, org, platform, now, programs=programs))


def org_asking(
    connection: Connection,
    org: UUID,
    platform: PlatformState | None,
    now: datetime,
    *,
    programs: bool = False,
    found: onelist.Read | None = None,
) -> tuple[list[str], list[str]]:
    """`org_owner_keys` for the organization's list, which checks no signature in its request (ADR-1882, "Built: a limit
    per program" point 7): beside the keys of the subscriptions that ask, the keys of those whose signature check is
    not made yet (`verdict_rule.UNCHECKED`). One of the latter is never among the former: whether it asks is known once
    its check is made. `found`: the organization's records with their rows, when the caller read them already
    (`onelist.read`), so neither is read a second time."""
    rows = _org_records(connection, org, platform, now, programs=programs, check=False, found=found)
    return owner_keys(rows), [row.key for row in rows if row.verdict == verdict_rule.UNCHECKED]


def _org_records(
    connection: Connection,
    org: UUID,
    platform: PlatformState | None,
    now: datetime,
    *,
    programs: bool,
    check: bool = True,
    found: onelist.Read | None = None,
) -> list[Row]:
    """The rows of the organization's own records (`org_owner_keys`), of `found` (`org_asking`) when it is given."""
    query = Query({}, None)
    if found is None:
        stored = orgowned.asked_records(connection, org, programs=programs)
        return subscription_rows(_records(connection, org, query, now, platform, stored=stored, check=check), [])
    stored = [identity for identity in found.identities if programs or identity.kind == SUBSCRIPTION]
    asked = {str(identity.id) for identity in stored}
    listed = [row for row in found.rows if row["id"] in asked]
    rows = _records(
        connection, org, query, now, platform, stored=stored, active=found.active, listed=listed, check=check
    )
    return subscription_rows(rows, [])


def org_requests(
    connection: Connection, user: UUID, platform: PlatformState | None, now: datetime, *, programs: bool = False
) -> int:
    """How many subscriptions of the organizations the caller is an active admin of ask their owner to act (ADR-1892):
    every admin sees the cases of the organization's subscriptions waiting for a login or check (`org_owner_keys`)."""
    orgs = orgowned.admin_orgs(connection, user)
    return sum(len(org_owner_keys(connection, org, platform, now, programs=programs)) for org in orgs)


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
    for it - the order of the rows of a viewer without own records (`subscription_rows`), so both sum alike -, then the
    subscriptions of a further program's family it holds (`_org_programs`), each with the limits of every key it is
    kept under (`limits.states_of`). Of the stored subscriptions only those a list shows (`shared.listed`).
    `devices`: only the subscriptions whose owner's records one of these devices opens
    (`agent_hub.credentials.eligibility.eligible_owners_of`: the rule of `eligible_owners`, which the decision of a
    session's access applies, `agent_hub.models.access._shared`, in one statement for every device) - the
    subscriptions the sessions on these devices may actually run on; None: all of them. For an admin's private
    organization while the switch `admin_private_accesses` is on (`admin`, ADR-1907) also those of the organizations
    its sessions are served for (`shared.admin_orgs_of`), as they are placed on them; never the other way."""
    served = [org, *(UUID(found) for found in admin_orgs_of(connection, [str(org)], on=admin))]
    # the read holds the volume bound itself for an admin's private organization (ADR-1907 section 7a)
    private = str(org) if len(served) > 1 else None
    releases = released_in(connection, [str(found) for found in served], platform, private=private)
    programs = _org_programs(connection, org, served)
    if devices is not None:
        # imported here: only the urgency figure asks for it, and the summary's import graph stays as it was
        from agent_hub.credentials.eligibility import eligible_owners_of  # noqa: PLC0415

        owners = {str(release.owner) for release in releases} | {str(item.owner) for item in programs}
        opened = eligible_owners_of(connection, devices, owners)
        releases = [release for release in releases if UUID(str(release.owner)) in opened]
        # a further record needs a device that keeps those records by ID as well (ADR-1882)
        further = {str(item.owner) for item in programs if not item.primary}
        by_id = eligible_owners_of(connection, records_devices(connection, devices), further) if further else set()
        programs = [item for item in programs if item.owner in (opened if item.primary else by_id)]
    usable = listed(connection, [*(Shared.of(release) for release in releases), *programs])
    keys = {str(item.id): [str(item.id)] for item in usable}
    for item in usable:
        if item.primary:  # only a login of a further program names it (`shared.org_programs`)
            keys[str(item.id)].append(limits.own_key(item.owner, provider_of(item.kind)))
    granted = [found for found in served if platform is not None and platform.operator_subscribed(str(found))]
    files = [file_row(entry) for entry in _files(connection, granted, now)]
    return [*files, *shared_rows(connection, usable, now, platform, held=limits.states_of(connection, keys, now))]


def _org_programs(connection: Connection, org: UUID, served: Sequence[UUID]) -> list[Shared]:
    """The subscriptions of a further program's family of the organizations `served` (`shared.org_programs`) that count
    for the figure of `org` (`org_rows`): one that no device of its organization opens counts as none
    (`Shared.opened`). For an admin's private organization the volume bound is held on what was read
    (`shared.admin_within_bound`, ADR-1907 section 7a): above it only those of `org` itself."""
    found = [item for item in org_programs(connection, [str(holder) for holder in served]) if item.opened]
    others = [item for item in found if item.owner != org]
    if others and not admin_within_bound(connection, str(org), [str(holder) for holder in served], served=len(found)):
        return [item for item in found if item.owner == org]
    return found


def org_figure(rows: Sequence[Row], now: datetime, *, fable: bool, provider: str = PROVIDER) -> OrgFigure | None:
    """The headline of `workspace` (`totals`) over the rows of one program (`provider`: the first one, or the family of
    a further one) as the switch "Fable" counts them (`for_fable`); None when no subscription has a figure."""
    own = [row for row in rows if row.provider == provider]
    shown = [row for row in for_fable(own, fable) if row.category == WORKSPACE]
    headline = totals(shown, ms_of(now))["headline"]
    if headline is None:
        return None
    return OrgFigure(headline["free_percent"], parse_time(headline["measured_at"]), headline["accounts"])


def compute(inputs: Inputs, query: Query, now: datetime) -> dict[str, Any]:
    """`GET /v1/me/subscriptions/summary` from what `read` read (module docstring), with the collector of cycles paused
    (`agent_hub.collector.PAUSE`): a summary builds many small objects that form no cycle - rows, windows, figures -,
    and each collection the allocations trigger walks the objects of the process: about half of the summary's time in a
    test process, more in one that holds more. `compute` runs in the thread of the orders (`orders.py`)."""
    with collector.PAUSE:
        return _compute(inputs, query, now)


def _compute(inputs: Inputs, query: Query, now: datetime) -> dict[str, Any]:
    rows, at = inputs.rows, ms_of(now)
    charts: dict[bool, dict[str, Any] | None] = {False: None, True: None}
    paged: dict[str, Any] | None = None
    if inputs.course is not None:
        charts = {**charts, **coursepages.charts(inputs.course, query.variants)}
        paged = coursepages.answer(inputs.course)
    # the same for both variants: in every answer, also one that computes only one variant (SUB-VARIANT)
    page = query.page
    # a page names the longest waiting ones, the whole answer all of them in the order of the rows
    asking = owner_keys(rows) if page is None else [row.key for row in sorted(filter(_asks, rows), key=_waiting)]
    found: dict[str, Any] = {
        "at": when(at),
        "owner_requests": {"count": len(asking), "subscriptions": asking if page is None else asking[: page.limit]},
        "general": variant(rows, False, at, charts[False], query.ahead, page=page) if False in query.variants else None,
        "fable": variant(rows, True, at, charts[True], query.ahead, page=page) if True in query.variants else None,
    }
    if paged is not None:
        found["history_page"] = paged
    return found
