"""The rank of a task (ADR-906 section 3; work package WM-05): its position in the one order of its organization.

A rank is a text of the base-36 digits `0-9a-z`, compared byte by byte (the column's collation "C"), at most `MAX`
characters long and never ending in `0`: between any two ranks there is then always another one, the midpoint of
`between`, which is what a move takes - moving one task changes one task.

- **Heads.** A rank of eight characters, seven base-36 digits and the digit `i`, is a head (`head`); the migration gives
  the existing tasks of an organization the heads `STEP`, `2 * STEP`, ... in the order of their creation.
- **The rank of a new task** comes from one sequence of the hub, `hub.task_rank_seq` (`inserted`, its SQL twin
  `hub.rank_insert` of the trigger `task_rank_assign`): a head, and beyond the seven digits a head behind `TIER`s of
  `z`, so every new rank is greater than every earlier one of every organization. It needs no lock: two inserts never
  take the same value, and a task inserted later stands after every task inserted before it.
- **A move never takes the form of a new task's rank** (`insert_form`, `clear`): a new rank that is not committed yet
  is invisible to a move, which therefore must not take a value a new task can hold. And no move goes beyond the
  rank the next new task takes (`bound`), so a new task still stands after every moved one.
- **A spread.** A rank longer than `MAX` is never stored: when the midpoint of a gap would be longer, the hub gives a
  run of neighbours new ranks spread evenly over a wider gap (`spread`; `agent_hub.boards.ranks`), which keeps their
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
TIER = "z" * (HEAD_DIGITS + 1)
"""The prefix of a new task's rank for each `HEADS` values of the sequence it passes; greater than every head."""
INSERTS = MAX // len(TIER) * HEADS
"""The values of the sequence that give a new task a rank: five tiers of `HEADS` (a rank of at most `MAX`)."""
INSERT_STEP = BASE
"""The increment of the sequence `hub.task_rank_seq`: room for a move between two tasks created one after the other."""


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


def inserted(number: int) -> str:
    """The rank of a new task from the value `number` of the sequence `hub.task_rank_seq` (`hub.rank_insert`): the head
    of `number`, behind one `TIER` per `HEADS` it passes. `ValueError` from `INSERTS` on (the trigger refuses such an
    insert with the constraint name `task_rank_exhausted`)."""
    if not 0 <= number < INSERTS:
        raise ValueError("no rank left for a new task")
    tier, rest = divmod(number, HEADS)
    return str(TIER * int(tier) + head(int(rest)))


def insert_form(value: str) -> bool:
    """Whether `value` has the form of a new task's rank (`inserted`): whole tiers of `z`, then a head."""
    return len(value) % len(TIER) == 0 and value.endswith(SUFFIX) and value[: -len(TIER)] == "z" * (len(value) - 8)


def bound(following: int) -> str:
    """The rank the next new task takes, `following` the next value of the sequence: every move stays below it. Once
    the sequence passed `INSERTS` no new task takes a rank any more, and the bound is the greatest text of the form."""
    return inserted(following) if following < INSERTS else "z" * MAX


def clear(values: list[str], high: str) -> list[str]:
    """`values` (ascending, below `high`) with each value of a new task's form moved up inside its gap, to the next
    value or `high`: a move never takes a rank a new task can hold (module docstring). The order is kept."""
    found: list[str] = []
    for index, value in enumerate(values):
        upper = values[index + 1] if index + 1 < len(values) else high
        moved = value
        while insert_form(moved):
            moved = between(moved, upper)
        found.append(moved)
    return found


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
