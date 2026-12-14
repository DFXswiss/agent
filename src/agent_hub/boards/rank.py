"""The rank of a task (ADR-906 section 3; work package WM-05): its position in the one order of its organization.

A rank is a text of the base-36 digits `0-9a-z`, compared byte by byte (the column's collation "C"), at most `MAX`
characters long and never ending in `0`: between any two ranks there is then always another one, the midpoint of
`between`, which is what a move takes - moving one task changes one task.

- **Heads.** A rank of eight characters, seven base-36 digits and the digit `i`, is a head (`head`); the migration gives
  the existing tasks of an organization the heads `STEP`, `2 * STEP`, ... in the order of their creation.
- **The rank of a new task** comes from one sequence of the hub, `hub.task_rank_seq` (`inserted`, its SQL twin
  `hub.rank_insert` of the trigger `task_rank_assign`): a head, and beyond the seven digits a head behind `TIER`s of
  `z`, so every new rank is greater than every rank of that form taken before it. It needs no lock: two inserts never
  take the same value. A rank of that form written from outside - a restore, a statement with an explicit rank -
  moves the sequence above it (the trigger `task_rank_assign`, `number`), so the next new rank is above it as well.
- **The ranks of a new task's form are fixed boundaries** (`ceiling`, `floor`, `limit`): a new rank that is not
  committed yet is invisible to a move, which therefore never takes a rank at or above the next rank of that form
  above the lower end of its gap. A moved task stands right after its lower neighbour and below every rank of that
  form above it, so a new task - committed or still in flight - stands after every task that stood before it when it
  took its value, and an older task stands after it only when it was moved behind it or behind a task created later.
  "At the end" means right
  after the last task the mover sees; a create that commits later sorts after the moved task.
- **A spread.** A rank longer than `MAX` is never stored: when the midpoint of a gap would be longer, the hub gives a
  run of neighbours new ranks spread evenly over a wider gap (`spread`; `agent_hub.boards.ranks`), which keeps their
  order - only moved tasks strictly between two neighbouring ranks of a new task's form (`floor`, `ceiling`), never a
  task that holds such a rank and never across one.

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


def number(value: str) -> int | None:
    """The value of the sequence whose rank `value` is (`inserted`), None for a rank of any other form
    (`hub.rank_value`, its SQL twin, which the trigger `task_rank_assign` uses to keep the sequence above every such
    rank stored)."""
    if not insert_form(value) or len(value) > MAX or not FORM.fullmatch(value):
        return None
    tier = len(value) // len(TIER) - 1
    return int(tier * HEADS + _head_number(value[-len(TIER) : -1]))


def ceiling(low: str) -> str | None:
    """The smallest rank of a new task's form (`inserted` of any value, of any tier) above `low` ("" for the start of
    all ranks), None above the last one. A move and a spread never take a rank at or above it (`limit`): every rank of
    that form is a fixed boundary no move crosses, whether a task holds it, holds it in a transaction not committed yet,
    or nobody does."""
    for tier in range(MAX // len(TIER)):
        prefix = TIER * tier
        if not low.startswith(prefix):  # `low` is below the whole tier (the prefix is all `z`)
            return prefix + head(0)
        rest = low[len(prefix) :]
        found = _head_number(rest)
        if head(found) > rest:
            return prefix + head(found)
        if found + 1 < HEADS:
            return prefix + head(found + 1)
    return None


def floor(low: str) -> str:
    """The greatest rank of a new task's form at or below `low`, "" when there is none: the lower boundary of the band
    `low` lies in. A spread re-ranks only tasks strictly between `floor` and `ceiling` of its gap's lower end."""
    if number(low) is not None:
        return low
    above = ceiling(low)
    last = INSERTS if above is None else int(number(above) or 0)
    return "" if last == 0 else inserted(int(last) - 1)


def limit(low: str, high: str | None) -> str:
    """The upper end of the gap above `low` that a move may take ranks from: `high` (None: no task above), but never at
    or above `ceiling(low)` - so a moved task stays below every rank of a new task's form above `low`, a new task's
    insert that has not committed yet included, and a create that commits later sorts after a move "to the end"."""
    top = ceiling(low)
    candidates = [value for value in (high, top) if value is not None]
    return min(candidates) if candidates else "z" * MAX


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
