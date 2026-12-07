"""`subscriptions history`: the course of "net x% free" per category and provider (SUB-HISTORY, ADR-091 §3c; twin of
`web/src/core/subscriptions/history.ts` and the chart at the top of "My subscriptions").

`subscriptions history [--range 1h|5h|24h|7d|30d|90d] [--fable] [--preview]` reads `GET /v1/me/subscriptions/history`
for the range (steps of the web: 1, 5, 24 h in 5 min, 7 days in 30 min, 30 days in 2 h, 90 days in 6 h; the window ends
with the step that holds now) page by page (`read_pages`) and computes, as the web does, per step, category and provider
the mean of the one figure of the subscriptions listed by `subscriptions list`, its `shared` ones included (ADR-703),
(`net` of the page: per subscription the product of the shares left of its counted windows - 5 hours and week, with
`--fable` 5 hours and the fuller of the week and the week of Fable -, 0 % while the hub's state counts it as not usable;
one without a measurement, an unreadable one and one whose record does not verify - `unverifiable`, ADR-082 section 9.14
- count in no total).
The categories are those of the page: `workspace` ("DFX Workspace", every subscription sessions may use)
and `view` ("View only", use "measure only"), each with its own total and its own gaps. A subscription counts in a step
with its newest measurement up to the step's end, whatever its age, as on the page (the hub also gives the newest one
before the range); a step in which no subscription was measured - none in the step and none at most `STALE_MS` before
its end, now for the step that holds now - is `null` (a gap); a record used up until a release that has passed by then
counts as usable again, as the page's list computes it. The token files of the organizations the verified platform log
grants the operator's subscriptions count for the holder of the platform role `operator` (a file named like an own
subscription - its record's own name, the primary one's sealed name - is that subscription, as on the page). The
answer: the range, its span and step, `shared_truncated` of `subscriptions list` (the lines count at most the hub's
bound of subscriptions of other owners, ADR-703), and per category that holds a subscription and provider (`lines`)
its points
`{at, free_percent}` (the start of the step); with `--preview` also `preview`, how each line recovers over the next 7
days without further use (ADR-091 §3d, `agent_platform.subpreview`), from the same read. A malformed answer of the hub
is `response_invalid`.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

from agent_platform import subpreview
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.inbox import now_ms
from agent_platform.modelaccess import parsed_time
from agent_platform.subscriptions import overview, shared_entries
from agent_runner.crypto.encoding import format_time

RANGES = {
    "1h": (3_600, 300),
    "5h": (18_000, 300),
    "24h": (86_400, 300),
    "7d": (604_800, 1_800),
    "30d": (2_592_000, 7_200),
    "90d": (7_776_000, 21_600),
}
"""Per range its length and step in seconds: those of the web (`HISTORY_RANGES` of
`web/src/core/subscriptions/history.ts`). Not those of `monitoring --range`, whose window the hub answers
(`agent_hub.monitoring.read.RANGES`): its 1 h reads the raw samples in 15-second steps and it has no 5 h, while every
range here is read in the hub's 5-minute buckets at least."""
DEFAULT_RANGE = "24h"
STALE_MS = 30 * 60 * 1000
"""How old the newest measurement may be at the end of a step for the step to have a point (two rounds of 15 min)."""
OPERATOR = "operator"
WHOLE = ("five_hour", "seven_day", "fullest")
PROVIDER = ("claude", "Claude")
"""Every subscription the platform measures is one of Claude (`PROVIDERS` of the web)."""
WORKSPACE, VIEW = "workspace", "view"
CATEGORIES = (WORKSPACE, VIEW)
"""The categories of the page (`CATEGORIES` of the web): what sessions may use, what is only to look at."""
FIRST = "start"
"""The `cursor` of the first page of the history (`agent_hub.subscriptions.history.FIRST`)."""
MAX_PAGES = 256
"""Pages of one read at most: a page of 4 MiB holds at least two records of below 2 MiB but the last, of the user's at
most 200 own subscriptions and 100 shared ones (ADR-703), so at most 151 pages."""


def _ms(value: object) -> int | None:
    found = parsed_time(value)
    return None if found is None else int(found.timestamp() * 1000)


def _text(ms: int) -> str:
    return format_time(datetime.fromtimestamp(ms / 1000, UTC))


def is_fable(window: str) -> bool:
    return window.startswith("weekly:") and "fable" in window[len("weekly:") :].lower()


def _windows(value: object) -> list[tuple[str, float, int | None]]:
    if not isinstance(value, list):
        raise unverified("response_invalid")
    found = []
    for item in value:
        if not isinstance(item, dict) or not isinstance(item.get("window"), str):
            raise unverified("response_invalid")
        used = item.get("used_percent")
        if isinstance(used, bool) or not isinstance(used, int | float):
            raise unverified("response_invalid")
        found.append((item["window"], float(used), _ms(item.get("resets_at"))))
    return found


def _state(value: object) -> tuple[str, int | None]:
    """The hub's state of a record and the release of a used-up one (None when unknown)."""
    if not isinstance(value, dict) or not isinstance(value.get("usable"), bool):
        raise unverified("response_invalid")
    return ("usable", None) if value["usable"] else ("exhausted", _ms(value.get("release")))


def _measured(
    at: int,
    unreadable: bool,
    windows: list[Any],
    *,
    usage: str | None,
    fable: str | None,
    fable_windows: Any,
    releases: tuple[int | None, int | None] = (None, None),
) -> dict[str, Any]:
    return {
        "at": at,
        "unreadable": unreadable,
        "windows": windows,
        "usage": usage,
        "fable_usage": fable,
        "fable_windows": fable_windows,
        "release": releases[0],
        "fable_release": releases[1],
    }


def record_sample(value: object) -> dict[str, Any]:
    """One sample of a subscription record as the figure needs it (`response_invalid` when it is malformed)."""
    if not isinstance(value, dict) or not isinstance(value.get("reading"), dict):
        raise unverified("response_invalid")
    at, reading = _ms(value.get("at")), value["reading"]
    if at is None or not isinstance(reading.get("unreadable"), bool):
        raise unverified("response_invalid")
    windows = _windows(reading.get("windows"))
    (usage, release), (fable, fable_release) = _state(value.get("state")), _state(value.get("fable_state"))
    return _measured(
        at,
        reading["unreadable"],
        windows,
        usage=usage,
        fable=fable,
        fable_windows=None,
        releases=(release, fable_release),
    )


def file_sample(value: object) -> dict[str, Any] | None:
    """One sample of a token file as the web's row of it (`operatorRow`, `fileFable`), with its entry from each later
    reset of its windows on (`later`: the hub computes the entry at the time of the request); None for a file never
    read."""
    entry = value.get("entry") if isinstance(value, dict) else None
    at = _ms(value.get("at")) if isinstance(value, dict) else None
    if at is None or not isinstance(entry, dict) or not isinstance(entry.get("readable"), bool):
        raise unverified("response_invalid")
    if entry.get("fetched_at") is None:
        return None
    later = value.get("later") or [] if isinstance(value, dict) else []
    if not isinstance(later, list) or not all(isinstance(item, dict) for item in later):
        raise unverified("response_invalid")
    found = _file_entry(at, entry)
    found["later"] = sorted((_later(at, item) for item in later), key=lambda item: item[0])
    return found


def _later(at: int, item: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    start, entry = _ms(item.get("from")), item.get("entry")
    if start is None or not isinstance(entry, dict) or not isinstance(entry.get("readable"), bool):
        raise unverified("response_invalid")
    return start, _file_entry(at, entry)


def at_time(sample: dict[str, Any] | None, at: int) -> dict[str, Any] | None:
    """A sample as it counts at `at`: a token file with the newest of its later entries from before `at` (`entryAt` of
    the web), anything else as it is."""
    if sample is None:
        return None
    later = [found for start, found in sample.get("later", []) if start <= at]
    return later[-1] if later else sample


def _file_entry(at: int, entry: dict[str, Any]) -> dict[str, Any]:
    state = entry.get("state")
    counted = state in ("usable", "exhausted")
    usage = state if counted else "other"
    used = entry.get("used_percent")
    windows = [] if used is None else [("fullest", float(used), _ms(entry.get("resets_at")))]
    fable = entry.get("fable")
    if not isinstance(fable, dict):
        return _measured(at, not entry["readable"], windows, usage=usage, fable=None, fable_windows=[])
    exhausted = state == "exhausted" or fable.get("release") is not None
    fable_state = "other" if not counted else "exhausted" if exhausted else "usable"
    fable_used = fable.get("used_percent")
    fable_windows = [] if fable_used is None else [("fullest", float(fable_used), _ms(fable.get("resets_at")))]
    return _measured(at, not entry["readable"], windows, usage=usage, fable=fable_state, fable_windows=fable_windows)


def figure(sample: dict[str, Any] | None, fable: bool, now: int) -> float | None:
    """The one figure of a subscription by its sample at `now` (`accountFree` after `forFable` of the web); None for an
    unreadable one (the page counts it in no total)."""
    if sample is None or sample["unreadable"]:
        return None
    usage = sample["fable_usage"] if fable else sample["usage"]
    release = sample["fable_release"] if fable else sample["release"]
    # a record used up until a release that has passed by `now` is usable again (`stateAt` of the web: the hub's list
    # computes the state at the time it is read); a token file keeps its snapshot's state, as the page shows it
    if usage == "exhausted" and release is not None and release <= now:
        usage = "usable"
    if usage == "exhausted":
        return 0.0
    if usage is None:
        return None
    windows = sample["windows"] if not fable or sample["fable_windows"] is None else sample["fable_windows"]
    seen: dict[str, float] = {}
    for name, used, resets in windows:
        if (name in WHOLE or (fable and is_fable(name))) and name not in seen:
            seen[name] = 100.0 if resets is not None and resets <= now else max(0.0, 100.0 - used)
    if not seen:
        return None
    if usage != "usable":
        return 0.0
    # the week and the week of Fable are one period, the week of Fable a cap inside the week (2026-12-02): only the
    # fuller of them is a factor (`factors` of the web), so the Fable figure is never freer than the general one
    weeks = [name for name in seen if name == "seven_day" or is_fable(name)]
    week = min(weeks, key=lambda name: seen[name], default=None)
    product = 1.0
    for name, free in seen.items():
        if name not in weeks or name == week:
            product *= free / 100
    return product * 100


def sample_at(samples: list[dict[str, Any]], end: int) -> dict[str, Any] | None:
    """The newest sample before `end`, whatever its age (the page counts the newest reading of every subscription)."""
    found = None
    for sample in samples:
        if sample["at"] >= end:
            break
        found = sample
    return found


def fresh(sample: dict[str, Any] | None, start: int, end: int) -> bool:
    """A sample in the step or at most `STALE_MS` old at its end: the subscription was being measured then."""
    return sample is not None and (sample["at"] >= start or end - sample["at"] <= STALE_MS)


def _record_name(entry: dict[str, Any]) -> str | None:
    """The name a token file is matched by, as the web names the row: the record's own (the primary one's sealed name,
    not `own sessions`); None for a record that does not open or has none."""
    name = entry.get("record_name") if entry.get("primary") else entry.get("name")
    return name if isinstance(name, str) else None


def _view_only(entry: dict[str, Any]) -> bool:
    use = entry.get("use")
    return isinstance(use, dict) and use.get("pool") is False and not use.get("orgs")


def _files(account: Account, answer: dict[str, Any], step: int, since: int) -> dict[str, list[dict[str, Any]]]:
    """The token files of the granted organizations for the holder of the role, per label the newest per step (each
    sample also with the releases only the preview counts, `subpreview.file_sample`)."""
    operator = answer.get("operator")
    if not isinstance(operator, list) or not all(isinstance(org, dict) for org in operator):
        raise unverified("response_invalid")
    if not operator:
        return {}
    platform = account.platform()
    if not platform.has_role(account.user_id, OPERATOR):
        return {}
    newest: dict[str, dict[int, dict[str, Any]]] = {}
    for org in operator:
        if not platform.operator_subscriptions.get(str(org.get("org_id")), False):
            continue
        items = org.get("subscriptions")
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            raise unverified("response_invalid")
        for item in items:
            steps = newest.setdefault(str(item.get("label")), {})
            for value in item.get("samples") or []:
                sample = subpreview.file_sample(value)
                if sample is None:
                    continue
                index = (sample["at"] - since) // (step * 1000)
                if steps.get(index, {"at": -1})["at"] < sample["at"]:
                    steps[index] = sample
    return {label: sorted(steps.values(), key=lambda item: item["at"]) for label, steps in newest.items()}


def parsed(
    account: Account, answer: dict[str, Any], step: int, since: int
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]]]:
    """The samples of the answer, oldest first: per record (`record_sample`) - the own ones and those of other owners
    the user's sessions may use (`shared`, ADR-703; none from an older hub) - and per token file (`_files`)."""
    shared = _shared_rows(answer)
    records = {
        str(item.get("id")): sorted(map(record_sample, item.get("samples") or []), key=lambda found: found["at"])
        for item in [*answer["subscriptions"], *shared]
        if isinstance(item, dict)
    }
    return records, _files(account, answer, step, since)


def rows_of(
    entries: list[dict[str, Any]], records: dict[str, list[dict[str, Any]]], files: dict[str, list[dict[str, Any]]]
) -> list[tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]]:
    """Every subscription of `subscriptions list` with its own samples and those of the token file named like it, then
    every other token file as a subscription the pool uses (as on the page)."""
    by_name = {label.lower(): samples for label, samples in files.items()}
    names = {name.lower() for entry in entries if (name := _record_name(entry)) is not None}
    rows = []
    for entry in entries:
        if entry.get("status") == "unverifiable":
            continue  # counts in no total, whatever the hub measured of it (ADR-082 section 9.14, ADR-091 section 1)
        name = _record_name(entry)
        rows.append((entry, records.get(entry["id"], []), [] if name is None else by_name.get(name.lower(), [])))
    pool: dict[str, Any] = {"use": {"pool": True, "orgs": []}}
    return rows + [(pool, samples, []) for label, samples in files.items() if label.lower() not in names]


def members(rows: list[tuple[Any, ...]], category: str) -> list[tuple[Any, ...]]:
    """The rows of one category of the page: `view` the ones only to look at, `workspace` every other one."""
    return [row for row in rows if (VIEW if _view_only(row[0]) else WORKSPACE) == category]


def _own_rows(answer: dict[str, Any]) -> list[Any]:
    found = answer.get("subscriptions")
    if not isinstance(found, list):
        raise unverified("response_invalid")
    return found


def read_pages(account: Account, query: dict[str, str]) -> dict[str, Any]:
    """`GET /v1/me/subscriptions/history` page by page (`cursor`, 2026-12-04: the one answer of a user with many
    subscriptions is larger than the signed client accepts): the own records and those of `shared` (ADR-703) of every
    page in order, the token files of the first. The cursors of a hub must grow and end within `MAX_PAGES` pages
    (`response_invalid`). A hub from before knows no `cursor` (`request_invalid`): it is read in one answer, as
    before."""
    target = "/v1/me/subscriptions/history?"
    try:
        answer = account.call("GET", target + urlencode({**query, "cursor": FIRST}))
    except PlatformError as error:
        if error.fields.get("hub_error") != "request_invalid":
            raise
        answer = account.call("GET", target + urlencode(query))
        _own_rows(answer)
        _shared_rows(answer)
        return answer
    found, shared = list(_own_rows(answer)), list(_shared_rows(answer))
    cursor, previous, pages = answer.get("next_cursor"), "", 1
    while cursor is not None:
        if not isinstance(cursor, str) or cursor <= previous or pages >= MAX_PAGES:
            raise unverified("response_invalid")
        page = account.call("GET", target + urlencode({**query, "cursor": cursor}))
        found.extend(_own_rows(page))
        shared.extend(_shared_rows(page))
        previous, cursor, pages = cursor, page.get("next_cursor"), pages + 1
    return {**answer, "subscriptions": found, "shared": shared}


def _shared_rows(page: dict[str, Any]) -> list[Any]:
    """`shared` of a page (ADR-703: each page holds the shared records of its part; none from an older hub)."""
    found = page.get("shared", [])
    if not isinstance(found, list):
        raise unverified("response_invalid")
    return found


def history(account: Account, range_id: str, fable: bool, ahead: bool) -> dict[str, Any]:
    """`subscriptions history` (module docstring)."""
    if range_id not in RANGES:
        raise PlatformError("invalid_argument", reason="range")
    seconds, step = RANGES[range_id]
    now = now_ms()
    # the window ends with the step that holds now, as the web's `historyWindow`
    until = (now // (step * 1000) + 1) * step * 1000
    since = until - seconds * 1000
    answer = read_pages(account, {"since": _text(since), "until": _text(until), "step": str(step)})
    records, files = parsed(account, answer, step, since)
    empty: dict[str, Any] = {"subscriptions": [], "shared": [], "shared_truncated": False}
    listed = overview(account, named=False) if records or files else empty
    # the subscriptions of other owners the user's sessions may use count in `workspace`, as on the page (ADR-703)
    entries = [*listed["subscriptions"], *shared_entries(listed)]
    rows = rows_of(entries, records, files)
    lines = []
    for category in CATEGORIES:
        if found := members(rows, category):
            points = [
                _point(found, start, start + step * 1000, fable, now) for start in range(since, until, step * 1000)
            ]
            lines.append({"category": category, "provider": PROVIDER[0], "name": PROVIDER[1], "points": points})
    span = {"since": _text(since), "until": _text(until), "step": step}
    # the lines count at most the hub's bound of shared subscriptions: said as `list` says it (ADR-086 section 2)
    shared_truncated = listed["shared_truncated"]
    result: dict[str, Any] = {
        "range": range_id,
        **span,
        "fable": fable,
        "lines": lines,
        "shared_truncated": shared_truncated,
    }
    if ahead:
        # the preview of the next 7 days from the same rows (ADR-091 section 3d, `subpreview`)
        result["preview"] = subpreview.preview(rows, fable=fable, now=now)
    return result


def _point(rows: list[tuple[Any, ...]], start: int, end: int, fable: bool, now: int) -> dict[str, Any]:
    """The total of one category in the step `[start, end)`: the mean of the figures of its subscriptions with their
    newest measurement, null when none of them was measured recently."""
    counted, measuring = [], False
    # the step that holds now ends in the future: it is computed, and its age measured, at now
    at = min(end, now)
    for _entry, own, named in rows:
        sample = sample_at(own, at) or sample_at(named, at)
        measuring = measuring or fresh(sample, start, at)
        found = figure(at_time(sample, at), fable, at)
        if found is not None:
            counted.append(found)
    return {"at": _text(start), "free_percent": sum(counted) / len(counted) if counted and measuring else None}


def _history(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    return history(account, args.range, args.fable, args.preview)


def register(tree: Tree) -> None:
    group = tree.group("subscriptions", "Claude subscriptions logged in on a platform device")
    sub = tree.command(
        group,
        "history",
        _history,
        'the course of "net free" per category and provider over 1, 5, 24 hours, 7, 30 or 90 days (the chart of'
        ' "My subscriptions")',
        example="agent-platform subscriptions history --range 7d",
        words="verlauf netto frei kurve diagramm zeitraum abos history course net free chart range subscriptions",
    )
    sub.add_argument("--range", default=DEFAULT_RANGE, help="1h, 5h, 24h (default), 7d, 30d or 90d")
    sub.add_argument("--fable", action="store_true", help="only what is left for Fable (the switch of the page)")
    sub.add_argument(
        "--preview",
        action="store_true",
        help="also the next 7 days without further use: the steps of each line and when it is 50, 75 and 100 %% free",
    )
