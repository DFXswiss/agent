"""The rank of a task (ADR-906 section 3; work package WM-05): its position in the one order of its organization.

A rank is a text of the base-36 digits `0-9a-z`, compared byte by byte (the column's collation "C"), at most `MAX`
characters long and never ending in `0`: between any two ranks there is then always another one, the midpoint of
`between`, which is what a move takes - moving one task changes one task.

- **Heads.** A rank of eight characters, seven base-36 digits and the digit `i`, is a head (`head`); the migration gives
  the existing tasks of an organization the heads `STEP`, `2 * STEP`, ... in the order of their creation, and a new
  task, or a task moved to the end, takes the next head after the last rank (`after`), so the ends of the order never
  grow longer. Seven digits hold `HEADS // STEP` (about 60 million) such steps per organization; beyond them `after`
  takes the midpoint towards the end of all ranks. The SQL twin `hub.rank_after` of the trigger `task_rank_assign`
  answers the same as `after` (a test compares both over `contracts/vectors/rank/ranks.json`).
- **A spread.** A rank longer than `MAX` is never stored: when the midpoint of a gap would be longer, the hub gives a
  run of neighbours new ranks spread evenly over a wider gap (`spread`; `agent_hub.boards.store`), which keeps their
  order.

The module is pure: no database, no clock.
"""

from __future__ import annotations

import re

DIGITS = "0123456789abcdefghijklmnopqrstuvwxyz"
BASE = len(DIGITS)
HEAD_DIGITS = 7
HEADS = BASE**HEAD_DIGITS
"""The number of heads: seven base-36 digits."""
STEP = BASE**2
"""The distance of two neighbouring heads the hub gives: room for many moves between them without longer ranks."""
SUFFIX = "i"
MAX = 40
"""The longest rank: the CHECK `task_rank_form` of `hub.task.rank`, the contract `task_rank` and this module."""
FORM = re.compile(r"[0-9a-z]{0,39}[1-9a-z]")
"""The form of a rank: the CHECK `task_rank_form` (at most `MAX` characters, never ending in `0`)."""


def head(number: int) -> str:
    """The head of `number` (0 <= number < `HEADS`): seven base-36 digits and `SUFFIX` (`hub.rank_head`)."""
    digits = []
    rest = number
    for _ in range(HEAD_DIGITS):
        rest, digit = divmod(rest, BASE)
        digits.append(DIGITS[digit])
    return "".join(reversed(digits)) + SUFFIX


def _head_number(rank: str) -> int:
    """The number of the first seven digits of a rank (a shorter rank read with zeros after it)."""
    value = 0
    for char in rank[:HEAD_DIGITS].ljust(HEAD_DIGITS, "0"):
        value = value * BASE + DIGITS.index(char)
    return value


def between(low: str, high: str | None) -> str:
    """The midpoint of the gap above `low` ("" for the start of all ranks) and below `high` (None for the end of all
    ranks); `low < high`, neither ends in `0`. The answer ends in no `0` either, so a gap never closes."""
    if high is not None:
        common = 0
        while common < len(high) and (low[common] if common < len(low) else "0") == high[common]:
            common += 1
        if common:
            return high[:common] + between(low[common:], high[common:])
    first = DIGITS.index(low[0]) if low else 0
    last = DIGITS.index(high[0]) if high is not None else BASE
    if last - first > 1:
        return DIGITS[(first + last) // 2]
    if high is not None and len(high) > 1:
        return high[:1]
    return DIGITS[first] + between(low[1:], None)


def after(last: str | None) -> str:
    """The rank after `last`, the last rank of an organization (None: it has none): the next head (module
    docstring), else the midpoint towards the end of all ranks (`hub.rank_after`)."""
    if last is None:
        return head(STEP)
    number = (_head_number(last) // STEP + 1) * STEP
    return head(number) if number < HEADS else between(last, None)


def before(first: str) -> str:
    """The rank before `first`, the first rank of an organization: the head before it, else the midpoint towards the
    start of all ranks."""
    number = _head_number(first)
    return head((number - 1) // STEP * STEP) if number > 0 else between("", first)


def spread(low: str, high: str | None, count: int) -> list[str]:
    """`count` ranks in ascending order, spread evenly over the gap between `low` and `high` (`between`)."""
    if count <= 0:
        return []
    middle = between(low, high)
    left = (count - 1) // 2
    return [*spread(low, middle, left), middle, *spread(middle, high, count - 1 - left)]


def valid(rank: object) -> bool:
    """Whether `rank` has the form of a stored rank (`FORM`)."""
    return isinstance(rank, str) and FORM.fullmatch(rank) is not None
