"""The course of "net free" computed from every stored sample, the reference the prepared rows are compared with
(ADR-2721): per line and step the mean of its rows' figures at the step's end - now for the step that holds now -, each
row with the newest sample that counts for it before that time (`summary.Series.before`) and the figure that sample
gives then (`summary.sample_free`); null where no row of the line has a fresh measurement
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
    """The samples that count per record, each list oldest first."""

    records: dict[str, list[summary.RecordSample]]


class Source:
    """The samples of one row."""

    def __init__(self, samples: Sequence[summary.RecordSample]) -> None:
        self.series = summary.Series(samples)
        self.kept: dict[bool, tuple[int, int, float | None]] = {}
        self.marks: dict[int, list[int]] = {}

    def free(self, sample: summary.RecordSample, at: int, fable: bool) -> float | None:
        """`summary.sample_free`, computed again only where the sample or the thresholds passed changed."""
        marks = self.marks.setdefault(id(sample), [])
        if not marks:
            marks.extend(summary.thresholds(sample) or [0])
        passed = bisect_right(marks, at)
        kept = self.kept.get(fable)
        if kept is None or kept[:2] != (id(sample), passed):
            kept = self.kept[fable] = (id(sample), passed, summary.sample_free(sample, at, fable))
        return kept[2]


def _fresh(sample: summary.RecordSample, start: int, end: int) -> bool:
    """A measurement of the step `[start, end)` or at most `summary.STALE_MS` old at its end."""
    return sample.at >= start or end - sample.at <= summary.STALE_MS


def course_charts(
    course: Course, rows: Sequence[summary.Row], lines: Sequence[tuple[str, str]], span: history.Query, now: int
) -> dict[bool, dict[str, Any]]:
    """The course of `rows` (rows that verify) per variant of the switch "Fable" (module docstring)."""
    found = [Source(course.records.get(row.key, [])) for row in rows]
    until, step = summary.ms_of(span.until), span.step * 1000
    x: list[str | None] = []
    values: dict[bool, list[list[float | None]]] = {fable: [[] for _ in lines] for fable in (False, True)}
    for start in range(summary.ms_of(span.since), until, step):
        at = min(start + step, now)
        samples = [source.series.before(at) for source in found]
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
