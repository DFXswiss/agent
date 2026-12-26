"""The figures of a report (`evals/harness/README.md`, "How two reports are compared"): pure functions."""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from itertools import accumulate
from typing import NamedTuple

Z95 = 1.959963984540054
"""The two-sided 95 % quantile of the normal distribution."""
DRAWS = 10_000
SEED = 20261226
"""Fixed, so the same trials always give the same interval."""
MIN_CASES = 10
"""Fewer cases than this give no interval and no verdict: drawn again, a handful shows no more than itself."""
MIN_TRIALS = 3
"""Fewer counted trials of a case than this do not tell its rate from chance, so it does not enter a difference."""
NONE_SHOWN = "no difference shown"
Rate = tuple[int, int]
"""`(passed, counted)`."""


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


def _again(rate: Rate) -> list[tuple[float, float]]:
    """Every rate a case can show when its trials are drawn again with replacement, each with its probability."""
    passed, total = rate
    share = passed / total
    return [
        (number / total, math.comb(total, number) * share**number * (1 - share) ** (total - number))
        for number in range(total + 1)
    ]


def bootstrap(cases: Sequence[tuple[Rate, ...]], seed: int = SEED, draws: int = DRAWS) -> Interval:
    """The percentile interval (95 %) of the mean over `cases`, each its rate, or its rate and the one that is taken
    away from it. The cases are drawn again with replacement, because the figure must hold beyond their choice, and in
    each drawn case its trials, because a case gives another rate the next time. Drawing a case and then its trials is
    one draw from the mixture of what every case can show."""
    if not cases:
        raise ValueError("no case to draw from")
    values, weights = [], []
    for rate, *other in cases:
        for value, weight in _again(rate):
            for less, share in _again(other[0]) if other else [(0.0, 1.0)]:
                values.append(value - less)
                weights.append(weight * share)
    bounds, source = list(accumulate(weights)), random.Random(seed)
    means = sorted(mean(source.choices(values, cum_weights=bounds, k=len(cases))) for _ in range(draws))
    return Interval(means[math.floor(0.025 * (draws - 1))], means[math.ceil(0.975 * (draws - 1))])


def verdict(difference: Interval) -> str:
    """`worse`, `better` or `NONE_SHOWN`, decided by the interval of the difference to the baseline alone."""
    if difference.high < 0:
        return "worse"
    return "better" if difference.low > 0 else NONE_SHOWN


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
