"""The hub's own figures as the alert rules read them: the text of `agent_hub.prom`, and the arithmetic of the rules.

The rules `agent-hub-*` are written over the metrics of `agent_hub.prom` (`agent_hub.storage.textfile`), so the hub
reads the same text and evaluates the same series (`parse`). `increase` and `quantile` are the functions `increase()`
and `histogram_quantile()` of the rules: a counter that is lower than before started again with its process, so the new
value itself is the growth, and the growth between the samples is extended to the window as far as the samples reach.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass

Labels = tuple[tuple[str, str], ...]
"""The labels of a series, sorted by name."""
Series = Mapping[Labels, float]
Samples = Sequence[tuple[float, float]]
"""Unix time and value, oldest first."""

TIMESTAMP = "agent_hub_textfile_timestamp_seconds"
_LABEL = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)="((?:[^"\\]|\\.)*)"')
_ESCAPED = re.compile(r"\\(.)")


def labels_of(values: Mapping[str, str]) -> Labels:
    """The labels `values` in the order of their names."""
    return tuple(sorted(values.items()))


def _unescaped(text: str) -> str:
    return _ESCAPED.sub(lambda found: "\n" if found[1] == "n" else found[1], text)


@dataclass(frozen=True)
class Figures:
    """One measured text: when it was measured, the metrics it names (`# TYPE`), the wanted series, and the metrics
    whose other part, counted by another process, is not known now (`incomplete`)."""

    at: float
    named: frozenset[str]
    series: Mapping[str, Series]
    incomplete: frozenset[str] = frozenset()

    def of(self, metric: str) -> Series:
        """The series of `metric`; none when the text has no line of it."""
        return self.series.get(metric, {})


def parse(text: str, wanted: Collection[str], timestamp: str = TIMESTAMP) -> Figures | None:
    """The figures of the text format `text`, with the series of the sample names `wanted` only; None for a text that
    does not name its time (the metric `timestamp`)."""
    at: float | None = None
    named: set[str] = set()
    series: dict[str, dict[Labels, float]] = {}
    for line in text.splitlines():
        if line.startswith("#"):
            words = line.split(" ", 3)
            if len(words) == 4 and words[1] == "TYPE":
                named.add(words[2])
            continue
        head, _, value = line.rpartition(" ")
        name, _, inner = head.partition("{")
        if name == timestamp:
            at = float(value)
        elif name in wanted:
            labels = labels_of({key: _unescaped(text) for key, text in _LABEL.findall(inner)})
            series.setdefault(name, {})[labels] = float(value)
    return None if at is None else Figures(at, frozenset(named), series)


_PICKS: Mapping[str, Callable[[Iterable[float]], float]] = {"max": max, "min": min, "sum": sum}


def grouped(series: Series, by: Sequence[str], pick: str = "max") -> dict[Labels, float]:
    """The largest (`max`), smallest (`min`) or summed (`sum`) value per combination of the labels `by`."""
    found: dict[Labels, list[float]] = {}
    for labels, value in series.items():
        found.setdefault(tuple(item for item in labels if item[0] in by), []).append(value)
    return {labels: _PICKS[pick](values) for labels, values in found.items()}


def increase(samples: Samples, end: float, window: float) -> float | None:
    """The growth of a counter in the `window` seconds up to `end`, None with fewer than two samples in it."""
    start = end - window
    inside = [(at, value) for at, value in samples if start < at <= end]
    if len(inside) < 2:
        return None
    grown, before = 0.0, inside[0][1]
    for _, value in inside[1:]:
        grown += value - before if value >= before else value
        before = value
    first, last = inside[0][0], inside[-1][0]
    covered = last - first
    between = covered / (len(inside) - 1)
    ahead, behind = first - start, end - last
    if ahead >= between * 1.1:
        ahead = between / 2
    if grown > 0:  # a counter is never below zero, so it cannot have grown before it was zero
        ahead = min(ahead, covered * inside[0][1] / grown)
    if behind >= between * 1.1:
        behind = between / 2
    return grown * (covered + ahead + behind) / covered


def quantile(share: float, buckets: Iterable[tuple[float, float]]) -> float | None:
    """The value below which `share` of the observations of the cumulative `buckets` (upper bound, count) lie, linear
    within its bucket; None without an observation. In the open last bucket it is the largest bound that has an end."""
    ordered = sorted(buckets)
    if len(ordered) < 2 or ordered[-1][0] != math.inf or ordered[-1][1] <= 0:
        return None
    rank = share * ordered[-1][1]
    lower, below = 0.0, 0.0
    for bound, count in ordered:
        if count >= rank:
            break
        lower, below = bound, count
    if bound == math.inf:
        return lower
    return lower + (bound - lower) * (rank - below) / (count - below)
