"""The figures of a report (`evals/harness/README.md`, "How two reports are compared"): pure functions."""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from typing import NamedTuple

Z95 = 1.959963984540054
"""The two-sided 95 % quantile of the normal distribution."""
DRAWS = 10_000
SEED = 20261226
"""Fixed, so the same trials always give the same interval."""


class Interval(NamedTuple):
    low: float
    high: float


def wilson(passed: int, total: int) -> Interval:
    """The Wilson score interval (95 %) of `passed` out of `total`."""
    if not 0 <= passed <= total or total == 0:
        raise ValueError(f"no rate of {passed} out of {total}")
    rate, square = passed / total, Z95 * Z95
    scale = 1 + square / total
    middle = (rate + square / (2 * total)) / scale
    half = Z95 * math.sqrt(rate * (1 - rate) / total + square / (4 * total * total)) / scale
    return Interval(max(0.0, middle - half), min(1.0, middle + half))


def mean(values: Sequence[float]) -> float:
    return math.fsum(values) / len(values)


def bootstrap(values: Sequence[float], seed: int = SEED, draws: int = DRAWS) -> Interval:
    """The percentile interval (95 %) of the mean of `values`, one value per case: the cases are drawn again with
    replacement, because it is the choice of the cases that the figure must hold beyond."""
    if not values:
        raise ValueError("no case to draw from")
    source = random.Random(seed)
    means = sorted(mean(source.choices(values, k=len(values))) for _ in range(draws))
    return Interval(means[math.floor(0.025 * (draws - 1))], means[math.ceil(0.975 * (draws - 1))])


def verdict(difference: Interval) -> str:
    """`worse`, `better` or `no difference shown`, decided by the interval of the difference to the baseline alone."""
    if difference.high < 0:
        return "worse"
    return "better" if difference.low > 0 else "no difference shown"


def kappa(pairs: Sequence[tuple[str, str]]) -> float | None:
    """Cohen's kappa of two raters over the same items; None when chance alone would agree on every one."""
    if not pairs:
        raise ValueError("no pair of answers")
    total = len(pairs)
    observed = sum(left == right for left, right in pairs) / total
    names = {name for pair in pairs for name in pair}
    chance = math.fsum(
        sum(left == name for left, _ in pairs) * sum(right == name for _, right in pairs) / total**2 for name in names
    )
    return None if math.isclose(chance, 1.0) else (observed - chance) / (1 - chance)
