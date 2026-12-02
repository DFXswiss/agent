"""`subscriptions history --preview`: how "net x% free" recovers over the next 7 days if nothing more is used (ADR-091
section 3d; twin of `web/src/core/subscriptions/preview.ts` and the preview of the chart at the top of "My
subscriptions").

The answer of `subscriptions history` gets `preview`: from now (`from`) to 7 days later (`until`), per category that
holds a subscription and provider (`lines`, as `subscriptions history` names them) its `points` and `milestones`. It is
computed from the same answer of `GET /v1/me/subscriptions/history` and the same list as the course (`parsed`,
`rows_of` and `members` of `subscriptions history`: the subscriptions of `subscriptions list`, the token files of the
granted organizations for the holder of the platform role `operator`, a file named like an own subscription that
subscription), from the newest measurement of each subscription - its reading and the hub's states as the list shows
them now, with the releases (`release` of a record's state; a token file's `until`, for Fable the later of it and
`fable.release`). The value of a category at a later time `t` is the page's figure at `t` (`figure` of `subscriptions
history`: the mean of the product of the counted windows of each subscription): a window whose reset has passed is free
again, the fuller of the week and the week of Fable binds at that time (with `--fable`), a subscription the hub counts
as exhausted is 0 % until its known release and counts with its windows from then on, one without a known release - or
with one that has passed - or without a counted window stays 0 %; one without a figure now is left out. The value
changes only at the resets of the counted windows and the releases in `(now, now + 7 days]`: `points` are now, every
such moment at which the total changes, and the end; `milestones` name for 50, 75 and 100 % free the first point that
reaches it (`from` when it holds already now, null when not within the 7 days; none for a category without a figure).
"""

from __future__ import annotations

from typing import Any

# a module, not its names: `subhistory` imports this module, which reads its helpers only when it runs
from agent_platform import subhistory
from agent_platform.account import Account

PREVIEW_MS = 7 * 86_400_000
"""The length of the preview: 7 days (`PREVIEW_MS` of the web)."""
MARKS = (50, 75, 100)
"""The marks of "net free" whose time the preview names (`MARKS` of the web)."""
REACHED = 1e-9
"""A value that reaches a mark: the figure is a product and a mean of shares, so a mark may be missed by rounding."""


def _record(value: Any) -> dict[str, Any]:
    """A record's sample with the releases of its states (`record_sample` checks the sample and both states, so they
    are objects here)."""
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


def _counted(sample: dict[str, Any], fable: bool) -> list[tuple[str, float, int | None]]:
    """The windows of a sample that make its figure (as `figure` counts them): the 5 hours and the week (a token file
    its one window), with `fable` also the week of Fable (a token file its Fable window)."""
    windows = sample["windows"] if not fable or sample["fable_windows"] is None else sample["fable_windows"]
    return [found for found in windows if found[0] in subhistory.WHOLE or (fable and subhistory.is_fable(found[0]))]


def released(sample: dict[str, Any], fable: bool, now: int, at: int) -> dict[str, Any]:
    """The sample as it counts at `at` if nothing more is used after `now` (`releasedAt` of the web): exhausted with a
    known release in `(now, at]` and a counted window, it is usable from its release on; else as it is (one without a
    counted window has no product to count with and stays at its 0 %)."""
    key = "fable_usage" if fable else "usage"
    release = sample["fable_release" if fable else "release"]
    if sample[key] != "exhausted" or release is None or not now < release <= at or not _counted(sample, fable):
        return sample
    return {**sample, key: "usable"}


def changes(samples: list[dict[str, Any]], fable: bool, now: int) -> list[int]:
    """The moments in `(now, now + PREVIEW_MS]` at which a figure can change (`changes` of the web): the resets of the
    counted windows and the releases of the exhausted subscriptions, ascending, each once."""
    found: set[int | None] = set()
    for sample in samples:
        if sample["fable_usage" if fable else "usage"] == "exhausted":
            found.add(sample["fable_release" if fable else "release"])
        found.update(resets for _name, _used, resets in _counted(sample, fable))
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


def preview(
    account: Account,
    answer: dict[str, Any],
    entries: list[dict[str, Any]],
    *,
    window: tuple[int, int],
    fable: bool,
    now: int,
) -> dict[str, Any]:
    """The `preview` of `subscriptions history --preview` from the answer and the list the course was computed from
    (`window`: the step and start of the read; module docstring)."""
    step, since = window
    records, files = subhistory.parsed(account, answer, step, since, record=_record, file=_file)
    rows = subhistory.rows_of(entries, records, files)
    lines = []
    provider, name = subhistory.PROVIDER
    for category in subhistory.CATEGORIES:
        if found := subhistory.members(rows, category):
            # the newest measurement of each subscription: what the list shows now
            newest = [
                last
                for _entry, own, named in found
                if (last := subhistory.sample_at(own, now + 1) or subhistory.sample_at(named, now + 1)) is not None
            ]
            lines.append({"category": category, "provider": provider, "name": name, **line(newest, fable, now)})
    text = subhistory._text
    return {"from": text(now), "until": text(now + PREVIEW_MS), "lines": lines}
