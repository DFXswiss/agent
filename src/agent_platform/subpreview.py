"""`subscriptions history --preview`: how "net x% free" recovers over the next 7 days if nothing more is used (ADR-091
section 3d; twin of `web/src/core/subscriptions/preview.ts` with its default length and of the milestones below the
chart at the top of "My subscriptions"). The chart's own preview runs as far after now as its range reaches before it,
so "now" is the middle of its axis; this answer has no axis to centre and keeps the 7 days of the milestones, whatever
`--range` is (a written exception of `docs/platform/agent-parity.md`).

The answer of `subscriptions history` gets `preview`: from now (`from`) to 7 days later (`until`), per category that
holds a subscription and provider (`lines`, as `subscriptions history` names them) its `points` and `milestones`. It is
computed from the rows of the course (`rows_of` and `members` of `subscriptions history`: the subscriptions of
`subscriptions list`, the token files of the granted organizations for the holder of the platform role `operator`, a
file named like an own subscription that subscription; one read, one check of the role), from the newest measurement of
each subscription as it counts now (`at_time`) - its reading and the hub's states as the list shows them, with the
releases (`release` of a record's state, as `figure` counts it; a token file's `until`, for Fable the later of it and
`fable.release`, which only the preview counts: `file_sample` here). The value of a category at a later time `t` is the
page's figure at `t` (`figure` of `subscriptions history`: the mean of the product of the counted windows of each
subscription): a window whose reset has passed is free again, the fuller of the week and the week of Fable binds at that
time (with `--fable`), a subscription the hub counts as exhausted is 0 % until its known release and counts with its
windows from then on (a record's release that has passed already counts so now, as in the course), one without a known
release or without a counted window stays 0 %; one without a figure now is left out.
The value changes only at the resets of the counted windows and the releases in `(now, now + 7 days]`: `points` are
now, every such moment at which the total changes, and the end; `milestones` name for 50, 75 and 100 % free the first
point that reaches it (`from` when it holds already now, null when not within the 7 days; none for a category without a
figure).
"""

from __future__ import annotations

from typing import Any

# a module, not its names: `subhistory` imports this module, which reads its helpers only when it runs
from agent_platform import subhistory

PREVIEW_MS = 7 * 86_400_000
"""The length of the preview: 7 days (`PREVIEW_MS` of the web)."""
MARKS = (50, 75, 100)
"""The marks of "net free" whose time the preview names (`MARKS` of the web)."""
REACHED = 1e-9
"""A value that reaches a mark: the figure is a product and a mean of shares, so a mark may be missed by rounding."""


def _until(found: dict[str, Any], entry: dict[str, Any]) -> dict[str, Any]:
    """A token file's entry with the releases only the preview counts: `until` while exhausted (`operatorRow` of the
    web) and for Fable the later of it and the release of its used-up window (`fileFable`). The course keeps a token
    file's snapshot state (`figure`), so they are not its `release` keys."""
    until = subhistory._ms(entry.get("until")) if found["usage"] == "exhausted" else None
    fable = entry.get("fable")
    window = subhistory._ms(fable.get("release")) if isinstance(fable, dict) else None
    releases = [at for at in (until, window) if at is not None]
    exhausted = found["fable_usage"] == "exhausted" and releases
    return {**found, "until": until, "fable_until": max(releases) if exhausted else None}


def file_sample(value: Any) -> dict[str, Any] | None:
    """A token file's sample (`subhistory.file_sample`, which checks it and its later entries) with the preview's
    releases (`_until`) on its entry and on each later one; None for a file never read."""
    found = subhistory.file_sample(value)
    if found is None:
        return None
    # `file_sample` checked every later item (`from` a time, `entry` an object) and sorted them by `from`, as here
    items = value.get("later") or []
    raw = sorted(((subhistory._ms(item["from"]) or 0, item["entry"]) for item in items), key=lambda x: x[0])
    later = [(start, _until(entry, item)) for (start, entry), (_start, item) in zip(found["later"], raw, strict=True)]
    return {**_until(found, value["entry"]), "later": later}


def _counted(sample: dict[str, Any], fable: bool) -> list[tuple[str, float, int | None]]:
    """The windows of a sample that make its figure (as `figure` counts them): the 5 hours and the week (a token file
    its one window), with `fable` also the week of Fable (a token file its Fable window)."""
    windows = sample["windows"] if not fable or sample["fable_windows"] is None else sample["fable_windows"]
    return [found for found in windows if found[0] in subhistory.WHOLE or (fable and subhistory.is_fable(found[0]))]


def released(sample: dict[str, Any], fable: bool, now: int, at: int) -> dict[str, Any]:
    """The sample as it counts at `at` if nothing more is used after `now` (`releasedAt` of the web). A record's release
    (`release`) is counted by `figure` itself: usable from it on. A token file's (`until`, only the preview's) is
    counted here when it lies in `(now, at]`. One without a counted window has no product to count with after a later
    release: it stays at its 0 % (its release dropped), so it never drops out of the mean while nothing resets; a
    record's release that has passed by now stays, so it counts as in the course now (usable, without a figure)."""
    key, prefix = ("fable_usage", "fable_") if fable else ("usage", "")
    if sample[key] != "exhausted":
        return sample
    if not _counted(sample, fable):
        release = sample[f"{prefix}release"]
        if release is not None and release <= now:
            return sample
        return {**sample, f"{prefix}release": None, f"{prefix}until": None}
    until = sample.get(f"{prefix}until")
    return {**sample, key: "usable"} if until is not None and now < until <= at else sample


def _releases(sample: dict[str, Any], fable: bool) -> list[int | None]:
    prefix = "fable_" if fable else ""
    return [sample[f"{prefix}release"], sample.get(f"{prefix}until")]


def changes(samples: list[dict[str, Any]], fable: bool, now: int) -> list[int]:
    """The moments in `(now, now + PREVIEW_MS]` at which a figure can change (`changes` of the web): the resets of the
    counted windows and the releases of the exhausted subscriptions, ascending, each once."""
    found: set[int | None] = set()
    for sample in samples:
        if sample["fable_usage" if fable else "usage"] == "exhausted":
            found.update(_releases(sample, fable))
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


def _now(own: list[dict[str, Any]], named: list[dict[str, Any]], now: int) -> dict[str, Any] | None:
    """The newest measurement of a subscription as it counts now - its own, else that of the token file named like it,
    a token file with its entry of now (`at_time`): what the list shows now; None without one."""
    return subhistory.at_time(subhistory.sample_at(own, now + 1) or subhistory.sample_at(named, now + 1), now)


def preview(rows: list[tuple[Any, ...]], *, fable: bool, now: int) -> dict[str, Any]:
    """The `preview` of `subscriptions history --preview` from the rows the course was computed from (`rows_of`;
    module docstring)."""
    lines = []
    provider, name = subhistory.PROVIDER
    for category in subhistory.CATEGORIES:
        if found := subhistory.members(rows, category):
            newest = [sample for _entry, own, named in found if (sample := _now(own, named, now)) is not None]
            lines.append({"category": category, "provider": provider, "name": name, **line(newest, fable, now)})
    text = subhistory._text
    return {"from": text(now), "until": text(now + PREVIEW_MS), "lines": lines}
