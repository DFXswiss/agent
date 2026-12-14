"""The rank of a task (ADR-906 section 3; work package WM-05): its position in the one order of its organization.

A rank is a text of the base-36 digits `0-9a-z`, compared byte by byte (the column's collation "C"), at most `MAX`
characters long and never ending in `0`: between any two ranks there is then always another one, the midpoint of
`between`, which is what a move takes - moving one task changes one task.

- **The rank of a new task** is a head (`head`, its SQL twin `hub.rank_head`): ten base-36 digits and the digit `i`, the
  value being the moment of the task's insert in microseconds since 1970 (the database's clock, read under the row of
  the organization's task counter that every create locks), raised to one above the organization's last such value
  when the clock has not passed it (`hub.task_counter.rank_last`; the trigger `task_rank_assign`). The source is the
  organization's own row: no rank depends on another organization, and its value is a time, never a count - two tasks
  of a reader tell the reader when they were created, as their rows do, and nothing of how many tasks other workgroups
  or organizations created in between. The row is exported and restored with the organization, and a head written from
  outside - a restore, a statement with an explicit rank - raises it (`number`), so the next new task stands after it.
  From `HEADS` on (the year 2085) no new task gets a rank (`task_rank_exhausted`).
- **Heads are fixed boundaries** (`ceiling`, `floor`, `limit`): a head that is not committed yet is invisible to a move,
  which therefore never takes a rank at or above the next head above the lower end of its gap. A moved task stands
  right after its lower neighbour and below every head above it, so a new task - committed or still in flight -
  stands after every task that stood before it when it took its value, and an older task stands after it only when it
  was moved behind it or behind a task created later. "At the end" means right after the last task the mover sees; a
  create that commits later sorts after the moved task.
- **A spread.** A rank longer than `MAX` is never stored: when the midpoint of a gap would be longer, the hub shifts a
  run of neighbours by one fixed distance (`SHIFT`, with ranks read as numbers of `MAX` digits: `value`, `text`;
  `agent_hub.boards.ranks`), which keeps their order and opens the gap - only moved tasks strictly between two
  neighbouring heads (`floor`, `ceiling`), never a task that holds a head and never across one. The distance between
  two ranks changes by `SHIFT` or not at all, so it tells nobody how many tasks stand between them.

The module is pure: no database, no clock.
"""

from __future__ import annotations

import re

DIGITS = "0123456789abcdefghijklmnopqrstuvwxyz"
BASE = len(DIGITS)
HEAD_DIGITS = 10
HEADS = int(BASE**HEAD_DIGITS)
"""The number of heads: ten base-36 digits, microseconds since 1970 until the year 2085."""
SUFFIX = "i"
MAX = 40
"""The longest rank: the CHECK `task_rank_form` of `hub.task.rank`, the contract `task_rank` and this module."""
FORM = re.compile(r"[0-9a-z]{0,39}[1-9a-z]")
"""The form of a rank: the CHECK `task_rank_form` (at most `MAX` characters, never ending in `0`)."""
HEAD = re.compile(r"[0-9a-z]{10}i")
"""The form of a head: the rank of a new task."""
SHIFT = BASE ** (MAX - 24)
"""The distance a spread shifts its run of neighbours by (`agent_hub.boards.ranks`), in units of the last of `MAX`
digits (`value`): a gap at least this wide has a midpoint of at most 25 digits, which leaves room for its salt and many
moves more into it."""


def head(number: int) -> str:
    """The head of `number` (0 <= number < `HEADS`): ten base-36 digits and `SUFFIX` (`hub.rank_head`). `ValueError`
    beyond (the trigger refuses such an insert with the constraint name `task_rank_exhausted`)."""
    if not 0 <= number < HEADS:
        raise ValueError("no rank left for a new task")
    digits = []
    rest = number
    for _ in range(HEAD_DIGITS):
        rest, digit = divmod(rest, BASE)
        digits.append(DIGITS[digit])
    return "".join(reversed(digits)) + SUFFIX


def _head_number(rank: str) -> int:
    """The number of the first ten digits of a rank (a shorter rank read with zeros after it)."""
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


def insert_form(value: str) -> bool:
    """Whether `value` has the form of a new task's rank: a head."""
    return HEAD.fullmatch(value) is not None


def number(value: str) -> int | None:
    """The value whose head `value` is, None for a rank of any other form (`hub.rank_value`, its SQL twin, with which
    the trigger `task_rank_assign` raises the organization's last value to a head written from outside)."""
    return _head_number(value) if insert_form(value) else None


def ceiling(low: str) -> str | None:
    """The smallest head above `low` ("" for the start of all ranks), None above the last one. A move and a spread
    never take a rank at or above it (`limit`): every head is a fixed boundary no move crosses, whether a task holds
    it, holds it in a transaction not committed yet, or nobody does."""
    found = _head_number(low)
    if low >= HEAD_DIGITS * "z" + SUFFIX:
        return None
    return head(found) if head(found) > low else head(found + 1)


def floor(low: str) -> str:
    """The greatest head at or below `low`, "" when there is none: the lower boundary of the band `low` lies in. A
    spread re-ranks only tasks strictly between `floor` and `ceiling` of its gap's lower end."""
    above = ceiling(low)
    last = HEADS if above is None else _head_number(above)
    return "" if last == 0 else head(last - 1)


def limit(low: str, high: str | None) -> str:
    """The upper end of the gap above `low` that a move may take ranks from: `high` (None: no task above), but never at
    or above `ceiling(low)` - so a moved task stays below every head above `low`, a new task's insert that has not
    committed yet included, and a create that commits later sorts after a move "to the end"."""
    top = ceiling(low)
    candidates = [value for value in (high, top) if value is not None]
    return min(candidates) if candidates else "z" * MAX


def clear(values: list[str], high: str) -> list[str]:
    """`values` (ascending, below `high`) with each head moved up inside its gap, to the next value or `high`: a move
    never takes a rank a new task can hold (module docstring). The order is kept."""
    found: list[str] = []
    for index, value in enumerate(values):
        upper = values[index + 1] if index + 1 < len(values) else high
        moved = value
        while insert_form(moved):
            moved = between(moved, upper)
        found.append(moved)
    return found


def spread(low: str, high: str | None, count: int) -> list[str]:
    """`count` ranks in ascending order, spread evenly over the gap between `low` and `high` (`between`)."""
    if count <= 0:
        return []
    middle = between(low, high)
    left = (count - 1) // 2
    return [*spread(low, middle, left), middle, *spread(middle, high, count - 1 - left)]


_HEAD_UNIT = int(BASE ** (MAX - HEAD_DIGITS))
_HEAD_OFFSET = DIGITS.index(SUFFIX) * int(BASE ** (MAX - HEAD_DIGITS - 1))
"""A head's `value` is its number times `_HEAD_UNIT` plus `_HEAD_OFFSET` (the digit `i` after the ten digits)."""


def _heads_between(above: int, below: int) -> int:
    """The number of heads whose `value` lies strictly between `above` and `below`."""
    first = max((above - _HEAD_OFFSET) // _HEAD_UNIT + 1, 0)
    last = min(-(-(below - _HEAD_OFFSET) // _HEAD_UNIT) - 1, HEADS - 1)
    return max(last - first + 1, 0)


def room(low: str, high: str) -> int:
    """The number of ranks strictly between `low` and `high` (`low < high`) that are no head: every value of `MAX`
    digits is exactly one rank (`text`), so it is the values between them less the heads among them."""
    above, below = value(low), value(high)
    return max(below - above - 1, 0) - _heads_between(above, below)


def place(low: str, high: str, count: int) -> list[str] | None:
    """`count` ranks strictly between `low` and `high`, ascending, at most `MAX` long and none a head - or None exactly
    when there are fewer than `count` such ranks (`room`). The gap is cut into `count + 1` equal parts by value; rank
    `i` is the shortest rank from the start of part `i + 1` up to the start of the next, so the ranks are as short as
    the gap allows and depend on nothing but `low`, `high` and `count`. Where the midpoints of `spread` take a prefix
    of `high` that leaves no room above it, this still finds every rank there is; where a part holds only a head, the
    ranks are the first `count` ranks above `low`."""
    if room(low, high) < count:
        return None
    above, below = value(low), value(high)
    starts = [above + (index + 1) * (below - above) // (count + 1) for index in range(count)] + [below]
    found = [_shortest(starts[index], starts[index + 1]) for index in range(count)]
    if all(found):
        return [str(rank) for rank in found]
    first: list[str] = []
    candidate = above
    while len(first) < count:
        candidate += 1
        if not insert_form(text(candidate)):
            first.append(text(candidate))
    return first


def _shortest(start: int, end: int) -> str | None:
    """The shortest rank that is no head with a value from `start` (> 0) up to `end` (excluded), None when the values
    between are all heads (at most one: heads lie `_HEAD_UNIT` apart)."""
    for length in range(1, MAX + 1):
        unit = BASE ** (MAX - length)
        found = -(-start // unit) * unit
        if found < end and not insert_form(text(found)):
            return text(found)
    return text(start + 1) if start + 1 < end else None


def value(rank: str) -> int:
    """`rank` as a number of `MAX` base-36 digits (zeros appended; "" is 0): ranks compare as these numbers do."""
    return int(rank.ljust(MAX, "0"), BASE)


def text(number: int) -> str:
    """The rank whose `value` is `number` (0 <= number < BASE**MAX): its `MAX` digits without the zeros at the end."""
    digits = []
    rest = number
    for _ in range(MAX):
        rest, digit = divmod(rest, BASE)
        digits.append(DIGITS[digit])
    return "".join(reversed(digits)).rstrip("0")


def valid(rank: object) -> bool:
    """Whether `rank` has the form of a stored rank (`FORM`)."""
    return isinstance(rank, str) and FORM.fullmatch(rank) is not None
