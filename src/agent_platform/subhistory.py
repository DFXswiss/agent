"""`subscriptions history`: the course of "net x% free" of every provider (SUB-HISTORY, ADR-091 section 3c; twin of
`web/src/core/subscriptions/history.ts` and the chart at the top of "My subscriptions").

`subscriptions history [--range 24h|7d|30d|90d] [--fable]` reads `GET /v1/me/subscriptions/history` for the range (the
steps of the web: 24 h in 5 minutes, 7 days in 30 minutes, 30 days in 2 hours, 90 days in 6 hours; the window ends with
the step that holds now) and computes, as the web does, per step, category and provider the mean of the one figure of
the subscriptions listed by `subscriptions list` (`net` of the page: per subscription the product of the shares left of
its counted windows - 5 hours and week, with `--fable` 5 hours and the fuller of the week and the week of Fable -, 0 %
while the hub's state counts it as not usable; one without a measurement and an unreadable one count in no total). The
categories are those of the page: `workspace` ("DFX Workspace", every subscription sessions may use) and `view` ("View
only", use "measure only"), each with its own total and its own gaps. A subscription counts in a step with its newest
measurement up to the step's end, whatever its age, as on the page (the hub also gives the newest one before the range);
a step in which no subscription was measured - none in the step and none at most `STALE_MS` before its end - is `null`
(a gap). The token files of the organizations the verified platform log grants the operator's subscriptions count for
the holder of the platform role `operator` (a file named like an own subscription - its record's own name, the primary
one's sealed name - is that subscription, as on the page). The answer: the range, its span and step, and per category
that holds a subscription and provider (`lines`) its points `{at, free_percent}` (the start of the step). A malformed
answer of the hub is `response_invalid`.

`--preview` (ADR-091 section 3d, twin of `web/src/core/subscriptions/preview.ts` and the preview of the chart) adds
`preview`: from now (`from`) to 7 days later (`until`), per line how its total recovers if nothing more is used - the
page's figure at each later time from the newest measurement of each subscription (its reading and the hub's states as
the list shows them): a window whose reset has passed is free again, the fuller of the week and the week of Fable binds
at that time, an exhausted subscription is 0 % until its known release (`release` of the hub's state; of a token file
its `until`, for Fable the later of it and `fable.release`) and counts with its windows from then on, one without a
known release stays 0 %. Its `points` are now, every reset or release at which the total changes, and the end; its
`milestones` name for 50, 75 and 100 % free the first point that reaches it (`from` when it holds already now, null
when not within the 7 days).
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.modelaccess import parsed_time
from agent_platform.subscriptions import overview
from agent_runner.crypto.encoding import format_time

RANGES = {"24h": (86_400, 300), "7d": (604_800, 1_800), "30d": (2_592_000, 7_200), "90d": (7_776_000, 21_600)}
"""Per range its length and step in seconds: those of the web (`RANGES` of `web/src/core/monitoring/series.ts`)."""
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
PREVIEW_MS = 7 * 86_400_000
"""The length of the preview: 7 days (`PREVIEW_MS` of `web/src/core/subscriptions/preview.ts`)."""
MARKS = (50, 75, 100)
"""The marks of "net free" whose time the preview names (`MARKS` of the web)."""


def now_ms() -> int:
    return int(time.time() * 1000)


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
    """The hub's state of a sample and the release of an exhausted one (None when unknown)."""
    if not isinstance(value, dict) or not isinstance(value.get("usable"), bool):
        raise unverified("response_invalid")
    return ("usable", None) if value["usable"] else ("exhausted", _ms(value.get("release")))


def _measured(
    at: int,
    unreadable: bool,
    windows: list[Any],
    *,
    usage: tuple[str | None, int | None],
    fable: tuple[str | None, int | None],
    fable_windows: Any,
) -> dict[str, Any]:
    return {
        "at": at,
        "unreadable": unreadable,
        "windows": windows,
        "usage": usage[0],
        "release": usage[1],
        "fable_usage": fable[0],
        "fable_release": fable[1],
        "fable_windows": fable_windows,
    }


def record_sample(value: object) -> dict[str, Any]:
    """One sample of a subscription record as the figure needs it (`response_invalid` when it is malformed)."""
    if not isinstance(value, dict) or not isinstance(value.get("reading"), dict):
        raise unverified("response_invalid")
    at, reading = _ms(value.get("at")), value["reading"]
    if at is None or not isinstance(reading.get("unreadable"), bool):
        raise unverified("response_invalid")
    windows = _windows(reading.get("windows"))
    usage, fable = _state(value.get("state")), _state(value.get("fable_state"))
    return _measured(at, reading["unreadable"], windows, usage=usage, fable=fable, fable_windows=None)


def file_sample(value: object) -> dict[str, Any] | None:
    """One sample of a token file as the web's row of it (`operatorRow`, `fileFable`); None for a file never read."""
    entry = value.get("entry") if isinstance(value, dict) else None
    at = _ms(value.get("at")) if isinstance(value, dict) else None
    if at is None or not isinstance(entry, dict) or not isinstance(entry.get("readable"), bool):
        raise unverified("response_invalid")
    if entry.get("fetched_at") is None:
        return None
    state = entry.get("state")
    counted = state in ("usable", "exhausted")
    until = _ms(entry.get("until")) if state == "exhausted" else None
    usage = (state if counted else "other", until)
    used = entry.get("used_percent")
    windows = [] if used is None else [("fullest", float(used), _ms(entry.get("resets_at")))]
    fable = entry.get("fable")
    if not isinstance(fable, dict):
        return _measured(at, not entry["readable"], windows, usage=usage, fable=(None, None), fable_windows=[])
    exhausted = state == "exhausted" or fable.get("release") is not None
    fable_state = "other" if not counted else "exhausted" if exhausted else "usable"
    # released when the later of the file's own release and the release of its used-up window ends (`fileFable`)
    releases = [found for found in (until, _ms(fable.get("release"))) if found is not None]
    fable_release = max(releases) if fable_state == "exhausted" and releases else None
    fable_used = fable.get("used_percent")
    fable_windows = [] if fable_used is None else [("fullest", float(fable_used), _ms(fable.get("resets_at")))]
    return _measured(
        at,
        not entry["readable"],
        windows,
        usage=usage,
        fable=(fable_state, fable_release),
        fable_windows=fable_windows,
    )


def counted_windows(sample: dict[str, Any], fable: bool) -> list[tuple[str, float, int | None]]:
    """The windows whose shares left make the figure (`countedWindows` after `forFable` of the web): the 5 hours and
    the week (a token file its one window), with `fable` also the week of Fable (a token file its Fable window)."""
    windows = sample["windows"] if not fable or sample["fable_windows"] is None else sample["fable_windows"]
    return [found for found in windows if found[0] in WHOLE or (fable and is_fable(found[0]))]


def figure(sample: dict[str, Any] | None, fable: bool, now: int) -> float | None:
    """The one figure of a subscription by its sample at `now` (`accountFree` after `forFable` of the web); None for an
    unreadable one (the page counts it in no total)."""
    if sample is None or sample["unreadable"]:
        return None
    usage = sample["fable_usage"] if fable else sample["usage"]
    if usage == "exhausted":
        return 0.0
    if usage is None:
        return None
    seen: dict[str, float] = {}
    for name, used, resets in counted_windows(sample, fable):
        if name not in seen:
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
    """The token files of the granted organizations for the holder of the role, per label the newest per step."""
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
                sample = file_sample(value)
                if sample is None:
                    continue
                index = (sample["at"] - since) // (step * 1000)
                if steps.get(index, {"at": -1})["at"] < sample["at"]:
                    steps[index] = sample
    return {label: sorted(steps.values(), key=lambda item: item["at"]) for label, steps in newest.items()}


def released(sample: dict[str, Any], fable: bool, now: int, at: int) -> dict[str, Any]:
    """The sample as it counts at `at` when nothing more is used after `now` (`releasedAt` of the web): exhausted with a
    known release in `(now, at]`, it is usable from its release on; else as it is."""
    key = "fable_usage" if fable else "usage"
    release = sample["fable_release" if fable else "release"]
    if sample[key] != "exhausted" or release is None or not now < release <= at:
        return sample
    return {**sample, key: "usable"}


def changes(samples: list[dict[str, Any]], fable: bool, now: int) -> list[int]:
    """The moments in `(now, now + PREVIEW_MS]` at which a figure can change (`changes` of the web): the resets of the
    counted windows and the releases of the exhausted subscriptions, ascending, each once."""
    found: set[int | None] = set()
    for sample in samples:
        if sample["fable_usage" if fable else "usage"] == "exhausted":
            found.add(sample["fable_release" if fable else "release"])
        found.update(resets for _name, _used, resets in counted_windows(sample, fable))
    return sorted(at for at in found if at is not None and now < at <= now + PREVIEW_MS)


def _mean(samples: list[dict[str, Any]], fable: bool, now: int, at: int) -> float | None:
    """The total of a category at `at` without further use: the mean of the figures of its subscriptions."""
    figures = [found for sample in samples if (found := figure(released(sample, fable, now, at), fable, at)) is not None]
    return sum(figures) / len(figures) if figures else None


def preview(samples: list[dict[str, Any]], fable: bool, now: int) -> dict[str, Any]:
    """The preview of one category (`preview` and `milestones` of the web, ADR-091 section 3d): from the newest sample
    of each of its subscriptions, its total now, at every moment it changes and at the end of the 7 days (`points`),
    and when it reaches 50 %, 75 % and 100 % free (`milestones`: `at` the time, `from` of the preview when it holds
    already now, null when not within the 7 days; none for a category without a figure)."""
    end = now + PREVIEW_MS
    moments = [now, *(at for at in changes(samples, fable, now) if at < end), end]
    points: list[tuple[int, float | None]] = []
    for index, moment in enumerate(moments):
        value = _mean(samples, fable, now, moment)
        if 0 < index < len(moments) - 1 and value == points[-1][1]:
            continue
        points.append((moment, value))
    figures = [(moment, value) for moment, value in points if value is not None]
    milestones = [
        {"mark": mark, "at": next((_text(moment) for moment, value in figures if value >= mark - 1e-9), None)}
        for mark in MARKS
    ]
    return {
        "points": [{"at": _text(moment), "free_percent": value} for moment, value in points],
        "milestones": milestones if figures else [],
    }


def history(account: Account, range_id: str, fable: bool, ahead: bool) -> dict[str, Any]:
    """`subscriptions history` (module docstring)."""
    if range_id not in RANGES:
        raise PlatformError("invalid_argument", reason="range")
    seconds, step = RANGES[range_id]
    now = now_ms()
    until = (now // (step * 1000) + 1) * step * 1000
    since = until - seconds * 1000
    query = urlencode({"since": _text(since), "until": _text(until), "step": str(step)})
    answer = account.call("GET", f"/v1/me/subscriptions/history?{query}")
    if not isinstance(answer.get("subscriptions"), list):
        raise unverified("response_invalid")
    records = {
        str(item.get("id")): sorted(map(record_sample, item.get("samples") or []), key=lambda found: found["at"])
        for item in answer["subscriptions"]
        if isinstance(item, dict)
    }
    files = _files(account, answer, step, since)
    entries = overview(account)["subscriptions"] if records or files else []
    by_name = {label.lower(): samples for label, samples in files.items()}
    names = {name.lower() for entry in entries if (name := _record_name(entry)) is not None}
    rows = []
    for entry in entries:
        name = _record_name(entry)
        rows.append((entry, records.get(entry["id"], []), [] if name is None else by_name.get(name.lower(), [])))
    pool: dict[str, Any] = {"use": {"pool": True, "orgs": []}}
    rows += [(pool, samples, []) for label, samples in files.items() if label.lower() not in names]
    lines, foreseen = [], []
    for category in CATEGORIES:
        members = [row for row in rows if (VIEW if _view_only(row[0]) else WORKSPACE) == category]
        if members:
            points = [
                _point(members, start, start + step * 1000, fable, now) for start in range(since, until, step * 1000)
            ]
            line = {"category": category, "provider": PROVIDER[0], "name": PROVIDER[1]}
            lines.append({**line, "points": points})
            # the newest measurement of each subscription: its reading and states as the list shows them now
            newest = [
                last for _entry, own, named in members if (last := sample_at(own, now + 1) or sample_at(named, now + 1))
            ]
            foreseen.append({**line, **preview(newest, fable, now)})
    span = {"since": _text(since), "until": _text(until), "step": step}
    result: dict[str, Any] = {"range": range_id, **span, "fable": fable, "lines": lines}
    if ahead:
        result["preview"] = {"from": _text(now), "until": _text(now + PREVIEW_MS), "lines": foreseen}
    return result


def _point(rows: list[tuple[Any, ...]], start: int, end: int, fable: bool, now: int) -> dict[str, Any]:
    """The total of one category in the step `[start, end)`: the mean of the figures of its subscriptions with their
    newest measurement, null when none of them was measured recently."""
    counted, measuring = [], False
    for _entry, own, named in rows:
        sample = sample_at(own, end) or sample_at(named, end)
        measuring = measuring or fresh(sample, start, end)
        found = figure(sample, fable, min(end, now))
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
        'the course of "net free" per provider over 24 hours, 7, 30 or 90 days and, with --preview, its recovery over'
        ' the next 7 days (the chart of "My subscriptions")',
        example="agent-platform subscriptions history --range 7d --preview",
        words="verlauf netto frei kurve diagramm zeitraum abos history course net free chart range subscriptions"
        " vorschau erholung preview recovery milestones",
    )
    sub.add_argument("--range", default=DEFAULT_RANGE, help="24h (default), 7d, 30d or 90d")
    sub.add_argument("--fable", action="store_true", help="only what is left for Fable (the switch of the page)")
    sub.add_argument(
        "--preview",
        action="store_true",
        help="also the next 7 days without further use: the steps of each line and when it is 50, 75 and 100 %% free",
    )
