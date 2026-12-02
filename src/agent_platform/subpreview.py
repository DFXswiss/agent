"""`subscriptions history --preview`: how "net x% free" recovers over the next 7 days if nothing more is used (ADR-091
section 3d; twin of `web/src/core/subscriptions/preview.ts` and the preview of the chart at the top of "My
subscriptions").

The answer of `subscriptions history` gets `preview`: from now (`from`) to 7 days later (`until`), per category that
holds a subscription and provider (`lines`, as `subscriptions history` names them) its `points` and `milestones`. It
reads `GET /v1/me/subscriptions/history` (the range 24 h) for the newest measurement of each subscription - its reading
and the hub's states as the list shows them now - and counts the subscriptions as `subscriptions history` does: listed
by `subscriptions list`, one only to look at in the category `view`, the token files of the granted organizations for
the holder of the platform role `operator` (a file named like an own subscription is that subscription). The value of a
category at a later time `t` is the page's figure at `t` (`figure` of `subscriptions history`: the mean of the product
of the counted windows of each subscription): a window whose reset has passed is free again, the fuller of the week and
the week of Fable binds at that time (with `--fable`), a subscription the hub counts as exhausted is 0 % until its known
release (`release` of its state; a token file's `until`, for Fable the later of it and `fable.release`) and counts with
its windows from then on, one without a known release - or with one that has passed - stays 0 %; one without a figure
now is left out. The value changes only at the resets of the counted windows and the releases in `(now, now + 7 days]`:
`points` are now, every such moment at which the total changes, and the end; `milestones` name for 50, 75 and 100 %
free the first point that reaches it (`from` when it holds already now, null when not within the 7 days; none for a
category without a figure). A malformed answer of the hub is `response_invalid`.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

# a module, not its names: `subhistory` imports this module, which reads its helpers only when it runs
from agent_platform import subhistory
from agent_platform.account import Account, unverified
from agent_platform.inbox import now_ms, series_window
from agent_platform.subscriptions import overview

PREVIEW_MS = 7 * 86_400_000
"""The length of the preview: 7 days (`PREVIEW_MS` of the web)."""
MARKS = (50, 75, 100)
"""The marks of "net free" whose time the preview names (`MARKS` of the web)."""
REACHED = 1e-9
"""A value that reaches a mark: the figure is a product and a mean of shares, so a mark may be missed by rounding."""


def _record(value: Any) -> dict[str, Any]:
    """A record's sample with the releases of its states (`response_invalid` when it is malformed: `record_sample`
    checks the sample and both states, so they are objects here)."""
    found = subhistory.record_sample(value)
    release, fable_release = (subhistory._ms(value[key].get("release")) for key in ("state", "fable_state"))
    return {**found, "release": release, "fable_release": fable_release}


def _file(value: Any) -> dict[str, Any] | None:
    """A token file's sample with its release (`until` while exhausted, `operatorRow` of the web) and its release for
    Fable (`fileFable`: the later of that and the release of its used-up window); None for a file never read."""
    found = subhistory.file_sample(value)
    if found is None:
        return None
    entry = value["entry"]
    until = subhistory._ms(entry.get("until")) if found["usage"] == "exhausted" else None
    fable = entry.get("fable")
    window = subhistory._ms(fable.get("release")) if isinstance(fable, dict) else None
    releases = [at for at in (until, window) if at is not None]
    exhausted = found["fable_usage"] == "exhausted" and releases
    return {**found, "release": until, "fable_release": max(releases) if exhausted else None}


def _newest(samples: list[dict[str, Any]]) -> dict[str, Any] | None:
    return max(samples, key=lambda sample: sample["at"], default=None)


def _files(account: Account, answer: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The newest sample of each token file of the granted organizations, for the holder of the role only."""
    operator = answer.get("operator")
    if not isinstance(operator, list) or not all(isinstance(org, dict) for org in operator):
        raise unverified("response_invalid")
    platform = account.platform() if operator else None
    if platform is None or not platform.has_role(account.user_id, subhistory.OPERATOR):
        return {}
    found: dict[str, list[dict[str, Any]]] = {}
    for org in operator:
        if not platform.operator_subscriptions.get(str(org.get("org_id")), False):
            continue
        items = org.get("subscriptions")
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            raise unverified("response_invalid")
        for item in items:
            samples = [sample for value in item.get("samples") or [] if (sample := _file(value)) is not None]
            found.setdefault(str(item.get("label")), []).extend(samples)
    return {label: newest for label, samples in found.items() if (newest := _newest(samples)) is not None}


def released(sample: dict[str, Any], fable: bool, now: int, at: int) -> dict[str, Any]:
    """The sample as it counts at `at` if nothing more is used after `now` (`releasedAt` of the web): exhausted with a
    known release in `(now, at]`, it is usable from its release on; else as it is."""
    key = "fable_usage" if fable else "usage"
    release = sample["fable_release" if fable else "release"]
    if sample[key] != "exhausted" or release is None or not now < release <= at:
        return sample
    return {**sample, key: "usable"}


def changes(samples: list[dict[str, Any]], fable: bool, now: int) -> list[int]:
    """The moments in `(now, now + PREVIEW_MS]` at which a figure can change (`changes` of the web): the resets of the
    counted windows and the releases of the exhausted subscriptions, ascending, each once."""

    def counts(name: str) -> bool:
        return name in subhistory.WHOLE or (fable and subhistory.is_fable(name))

    found: set[int | None] = set()
    for sample in samples:
        if sample["fable_usage" if fable else "usage"] == "exhausted":
            found.add(sample["fable_release" if fable else "release"])
        windows = sample["windows"] if not fable or sample["fable_windows"] is None else sample["fable_windows"]
        found.update(resets for name, _used, resets in windows if counts(name))
    return sorted(at for at in found if at is not None and now < at <= now + PREVIEW_MS)


def _mean(samples: list[dict[str, Any]], fable: bool, now: int, at: int) -> float | None:
    """The total of a category at `at` without further use: the mean of the figures of its subscriptions."""
    figures = [
        found
        for sample in samples
        if (found := subhistory.figure(released(sample, fable, now, at), fable, at)) is not None
    ]
    return sum(figures) / len(figures) if figures else None


def line(samples: list[dict[str, Any]], fable: bool, now: int) -> dict[str, Any]:
    """The preview of one category from the newest sample of each of its subscriptions (module docstring)."""
    end = now + PREVIEW_MS
    moments = [now, *(at for at in changes(samples, fable, now) if at < end), end]
    points: list[tuple[int, float | None]] = []
    for index, moment in enumerate(moments):
        value = _mean(samples, fable, now, moment)
        if 0 < index < len(moments) - 1 and value == points[-1][1]:
            continue
        points.append((moment, value))
    figures = [(moment, value) for moment, value in points if value is not None]
    text = subhistory._text
    milestones = [
        {"mark": mark, "at": next((text(moment) for moment, value in figures if value >= mark - REACHED), None)}
        for mark in MARKS
    ]
    return {
        "points": [{"at": text(moment), "free_percent": value} for moment, value in points],
        "milestones": milestones if figures else [],
    }


def preview(account: Account, fable: bool) -> dict[str, Any]:
    """The `preview` of `subscriptions history --preview` (module docstring)."""
    now = now_ms()
    since, until, step = series_window("24h", now)
    text = subhistory._text
    query = urlencode({"since": text(since), "until": text(until), "step": str(step)})
    answer = account.call("GET", f"/v1/me/subscriptions/history?{query}")
    if not isinstance(answer.get("subscriptions"), list):
        raise unverified("response_invalid")
    records = {
        str(item.get("id")): newest
        for item in answer["subscriptions"]
        if isinstance(item, dict) and (newest := _newest([_record(value) for value in item.get("samples") or []]))
    }
    files = _files(account, answer)
    entries = overview(account)["subscriptions"] if records or files else []
    by_name = {label.lower(): sample for label, sample in files.items()}
    names = {name.lower() for entry in entries if (name := subhistory._record_name(entry)) is not None}
    rows: list[tuple[dict[str, Any], dict[str, Any] | None]] = []
    for entry in entries:
        name = subhistory._record_name(entry)
        rows.append((entry, records.get(entry["id"]) or (None if name is None else by_name.get(name.lower()))))
    pool: dict[str, Any] = {"use": {"pool": True, "orgs": []}}
    rows += [(pool, sample) for label, sample in files.items() if label.lower() not in names]
    lines = []
    category_of = {True: subhistory.VIEW, False: subhistory.WORKSPACE}
    for category in subhistory.CATEGORIES:
        members = [row for row in rows if category_of[subhistory._view_only(row[0])] == category]
        if members:
            samples = [sample for _entry, sample in members if sample is not None]
            provider, name = subhistory.PROVIDER
            lines.append({"category": category, "provider": provider, "name": name, **line(samples, fable, now)})
    return {"from": text(now), "until": text(now + PREVIEW_MS), "lines": lines}
