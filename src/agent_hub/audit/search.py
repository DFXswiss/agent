"""What a search over a member's many workgroups has found, small enough for a cursor (`agent_hub.audit.walk`, "Many
workgroups"; ADR-1191).

`Search` names the workgroups by their numbers in the member's own ordered list and keeps those with the newest places,
as many as the text of a cursor holds (`agent_hub.events.paging.CURSOR_MAX`, the contract's bound), and `floor`: no
other workgroup searched can have a row above it. So once all are searched the rows above `floor` are those of the kept
workgroups and the member's own actions, whatever the number of workgroups.

A number says something only within the same list, so `of` is a digest of it: once a right was given or withdrawn, the
search begins anew where the list stands, below the same `bound`, and no row of a workgroup that came in is left out
that is not newer than this bound.

`bound` is the sealed place every page of the search reads down from (`agent_hub.audit.bound`). Only the search a list
begins with needs one: a later one begins below a row the list has shown, where no row is written any more. Whether a
cursor has one follows from its place alone (`LARGEST`: no page has reached a row yet), never from how that place lies
to the bound."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from hashlib import blake2b
from uuid import UUID

from agent_hub.audit.bound import SEALED
from agent_hub.events import paging

MARK = 0
"""The first byte of a packed search: no cursor of JSON begins with it."""
VIEWED = 1
"""The same of a search whose request names an order: the `VIEW` bytes of `Search.view` follow."""
VIEW = 8
DIGEST = 6
"""The bytes of `Search.of`: a chance of 1 in 2^48 that a changed list goes unnoticed."""
LARGEST = (1 << 53) - 1
"""The largest place (`agent_hub.audit.query.SEQ_MAX`)."""


def _number(value: int) -> bytes:
    """A number from 0 on in groups of seven bits, the lowest first, the high bit set on all but the last."""
    found = bytearray()
    while value > 0x7F:
        found.append(value & 0x7F | 0x80)
        value >>= 7
    return bytes([*found, value])


def _numbers(packed: bytes) -> Iterator[int]:
    """The numbers of `_number` in `packed`; `ValueError` when the last one is cut."""
    value = shift = 0
    for byte in packed:
        value |= (byte & 0x7F) << shift
        shift += 7
        if byte <= 0x7F:
            yield value
            value = shift = 0
    if shift:
        raise ValueError("a cut number")


ROOM = paging.CURSOR_MAX * 3 // 4 - 1 - DIGEST - 3 * len(_number(LARGEST))
"""The bytes the kept workgroups may take beside the mark, the digest, the place of the page, `searched` and `floor`;
the sealed bound takes its part of them (`Search.joined`)."""


def digest(wgs: Sequence[UUID]) -> bytes:
    """What `Search.of` holds of the ordered workgroups `wgs`."""
    return blake2b(b"".join(wg.bytes for wg in wgs), digest_size=DIGEST).digest()


@dataclass(frozen=True)
class Search:
    """`searched`: how many workgroups of the list are searched, from the first on. `best`: the number of each one kept
    and the newest place a row of it can have, the newest first."""

    of: bytes
    searched: int = 0
    floor: int = 0
    best: tuple[tuple[int, int], ...] = ()
    bound: bytes = b""
    view: bytes = b""
    """What the cursor names of a request with an order (`agent_hub.audit.query.org_view`), empty without one."""

    def joined(self, places: Iterable[tuple[int, int]], searched: int, most: int) -> Search:
        """With the places of further workgroups, which are searched up to the number `searched` now; at most `most` and
        no more than `ROOM` holds beside the bound are kept."""
        every = [*self.best, *((number, place) for number, place in places if place > self.floor)]
        every.sort(key=lambda entry: -entry[1])
        room = ROOM - len(self.bound) - len(self.view)
        below, kept = [*(place for _number, place in every[1:]), self.floor], 0
        for (number, place), following in zip(every[:most], below, strict=False):
            room -= len(_number(number)) + len(_number(place - following))
            if room < 0:
                break
            kept += 1
        floor = every[kept][1] if kept < len(every) else self.floor
        return replace(self, searched=searched, floor=floor, best=tuple(every[:kept]))

    def packed(self, seq: int) -> bytes:
        """The search with the place `seq` its page goes on below. The places are named by their distance to the next
        lower one, the last one by that to `floor`; the bound comes last, with the place `LARGEST` alone. The `view` of
        an order stands in front, behind a mark of its own."""
        numbers, last = [seq, self.searched, self.floor], self.floor
        for number, place in reversed(self.best):
            numbers += number, place - last
            last = place
        head = bytes([VIEWED]) + self.view if self.view else bytes([MARK])
        return head + self.of + b"".join(map(_number, numbers)) + (self.bound if seq == LARGEST else b"")


def unpacked(packed: bytes) -> tuple[int, Search]:
    """The place and the search of `Search.packed`; `ValueError` for anything it does not write."""
    view = packed[1 : 1 + VIEW] if packed[:1] == bytes([VIEWED]) else b""
    digested, begin = packed[1 + len(view) :][:DIGEST], 1 + len(view) + DIGEST
    end = len(packed) - (SEALED if next(_numbers(packed[begin:]), 0) == LARGEST else 0)
    seq, searched, floor, *kept = _numbers(packed[begin:end])
    best, last = list[tuple[int, int]](), floor
    for number, distance in zip(kept[::2], kept[1::2], strict=True):
        last += distance
        best.append((number, last))
    found = Search(digested, searched, floor, tuple(reversed(best)), packed[end:], view)
    whole = floor < seq <= LARGEST and last <= LARGEST and all(number < searched for number, _place in best)
    if not whole or len(found.bound) != (SEALED if seq == LARGEST else 0) or found.packed(seq) != packed:
        raise ValueError("not a search")
    return seq, found
