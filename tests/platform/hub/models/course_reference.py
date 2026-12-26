"""The course of "net free" computed from every stored sample, the reference the prepared rows are compared with
(ADR-2721): per line and step the mean of its rows' figures at the step's end - now for the step that holds now -, each
row with the newest sample that counts for it before that time (`summary.Series.before`, `summary.FileSeries.before`)
and the figure that sample gives then (`summary.sample_free`); null where no row of the line has a fresh measurement
and for a step that starts after now. The hub computed the course this way in the request until ADR-2721; no code of
the hub does it any more."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from agent_hub.crypto.encoding import format_time
from agent_hub.subscriptions import history, summary


@dataclass(frozen=True)
class Course:
    """The samples that count, each list oldest first: per record its own, per label those of its devices."""

    records: dict[str, list[summary.RecordSample]]
    files: dict[str, list[summary.FileSample]]


class Source:
    """The samples of one row: a token file's, a record's own, else those of the token file named like it."""

    def __init__(self, own: Any, file: summary.FileSeries | None) -> None:
        self.own = own
        self.file = file
        self.kept: dict[bool, tuple[int, int, float | None]] = {}
        self.marks: dict[int, list[int]] = {}

    def before(self, end: int) -> summary.Sample | None:
        found: summary.Sample | None = None if self.own is None else self.own.before(end)
        return self.file.before(end) if found is None and self.file is not None else found

    def free(self, sample: summary.Sample, at: int, fable: bool) -> float | None:
        """`summary.sample_free`, computed again only where the sample or the thresholds passed changed."""
        marks = self.marks.setdefault(id(sample), [])
        if not marks:
            marks.extend(summary.thresholds(sample) or [0])
        passed = bisect_right(marks, at)
        kept = self.kept.get(fable)
        if kept is None or kept[:2] != (id(sample), passed):
            kept = self.kept[fable] = (id(sample), passed, summary.sample_free(sample, at, fable))
        return kept[2]


def sources(course: Course, rows: Sequence[summary.Row]) -> list[Source]:
    files = {label: summary.FileSeries(samples) for label, samples in course.files.items()}
    by_key: dict[str, summary.FileSeries] = {}
    for label, series in files.items():
        by_key.setdefault(summary.name_key(label), series)
    found = []
    for row in rows:
        if row.source == "operator":
            found.append(Source(None, files.get(row.key.removeprefix("operator:"))))
        else:
            named = None if row.name is None else by_key.get(row.name)
            found.append(Source(summary.Series(course.records.get(row.key, [])), named))
    return found


def _fresh(sample: summary.Sample | None, start: int, end: int) -> bool:
    """A measurement of the step `[start, end)` or at most `summary.STALE_MS` old at its end; a token file's sample of
    a device that never read it measures nothing."""
    if sample is None or (isinstance(sample, summary.FileSample) and sample.entry["fetched_at"] is None):
        return False
    return sample.at >= start or end - sample.at <= summary.STALE_MS


def course_charts(
    course: Course, rows: Sequence[summary.Row], lines: Sequence[tuple[str, str]], span: history.Query, now: int
) -> dict[bool, dict[str, Any]]:
    """The course of `rows` (rows that verify) per variant of the switch "Fable" (module docstring)."""
    found = sources(course, rows)
    until, step = summary.ms_of(span.until), span.step * 1000
    x: list[str | None] = []
    values: dict[bool, list[list[float | None]]] = {fable: [[] for _ in lines] for fable in (False, True)}
    for start in range(summary.ms_of(span.since), until, step):
        at = min(start + step, now)
        samples = [source.before(at) for source in found]
        x.append(summary.when(start))
        for index, line in enumerate(lines):
            members = [
                (source, sample)
                for row, source, sample in zip(rows, found, samples, strict=True)
                if (row.category, row.provider) == line and sample is not None
            ]
            measured = start <= now and any(_fresh(sample, start, at) for _source, sample in members)
            for fable, made in values.items():
                parts = [source.free(sample, at, fable) for source, sample in members] if measured else []
                counted = [part for part in parts if part is not None]
                made[index].append(sum(counted) / len(counted) if counted else None)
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
