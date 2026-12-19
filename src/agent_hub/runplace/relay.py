"""The stream relay of a placed run (ADR-1776 section 4; rule E-67: the hub stores no copy of code, ADR-631 option 3).

The exported workspace of a placed `test.run` goes from the session's device (the source) to the device the hub placed
the run's VM on (the target) only through here, as the parts of `agent_runner.runplace.seal`: ciphertext under a data
key only the target can open. The order and the result pass the same way as single values. The hub checks only the
form and the size, opens nothing, and holds every byte only in the memory of its one process (`agent-hub serve`, a
single uvicorn worker), never in a table, a file or a log - the pattern of `agent_hub.central.transfer` and the laptop
bridge's relay.

**Bounded in memory, never waiting.** Each placement holds at most `WINDOW` parts the target has not taken, and the
whole relay at most `TOTAL_BYTES`; a part beyond either is not taken (`put` answers `accepted: false` at once) and the
source sends it again after the target took the earlier ones (`taken`). No call waits for the other end: the source
puts and reads `taken`, the target reads and takes, each call returns in constant time (ADR-1191: no request of the
relay waits, sleeps or loops over a stream). So a transfer of any size is a sequence of short calls, and a slow or
gone receiver can never fill the hub.

**Lost on a restart, sent again from the first part.** A restart of the hub loses what the relay held. The relay's
`epoch` names each life of a placement's stream; a target that reads a part of an epoch the relay no longer knows
gets `lost`, starts its assembly anew, and the source, whose `put` then answers `restart`, sends the transfer again
from part 0. Nothing ran yet: the target starts the command only after the whole workspace opened and the hub
recorded the start once (`agent_hub.runplace.store.started`), so a resent transfer never repeats a command.

**Gone after its end.** `drop` removes a placement's values once it ended (the result was taken, the run was cancelled,
refused or lost); everything else goes `KEEP` after the placement's last call.
"""

from __future__ import annotations

import secrets
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta

PART_CT_BYTES = 12 + 1024 * 1024 + 16
"""The largest sealed part (`agent_runner.runplace.seal.PART_CT_BYTES`)."""
VALUE_BYTES = 192 * 1024
"""The largest order or result (`agent_runner.runplace.seal.ORDER_BYTES`, `RESULT_BYTES`)."""
WINDOW = 8
"""The parts of one placement the relay holds at most before the target took them (8 MiB)."""
TOTAL_BYTES = 256 * 1024 * 1024
"""The bytes the whole relay holds at most: 32 placements with a full window."""
KEEP = timedelta(minutes=15)
"""A placement whose stream saw no call for this long is forgotten (its source and target went away)."""
VALUES = ("order", "result")


@dataclass
class Stream:
    """One placement's values in flight."""

    epoch: str
    touched: datetime
    parts: dict[int, bytes] = field(default_factory=dict)
    taken: int = 0
    """The parts the target took, all of them from part 0 (the next one it reads is `taken`)."""
    values: dict[str, tuple[bytes, str]] = field(default_factory=dict)
    """`order` and `result`, each with the sender's signature."""

    def size(self) -> int:
        return sum(len(part) for part in self.parts.values()) + sum(len(value) for value, _ in self.values.values())


@dataclass(frozen=True)
class Put:
    """The answer to a part: taken into the relay or not, the epoch, and how many parts the target took."""

    accepted: bool
    epoch: str
    taken: int
    restart: bool = False


@dataclass(frozen=True)
class Got:
    """The answer to a read: the part, `pending` (not there yet), or `lost` (the epoch is gone)."""

    part: bytes | None = None
    epoch: str | None = None
    lost: bool = False


class Relay:
    """Values in flight, by placement (module docstring). Thread-safe: the routes run in worker threads."""

    def __init__(self, *, window: int = WINDOW, total: int = TOTAL_BYTES, keep: timedelta = KEEP) -> None:
        self._lock = threading.Lock()
        self._streams: dict[str, Stream] = {}
        self.window, self.total, self.keep = window, total, keep

    # -- internal --------------------------------------------------------------------------------------------------

    def _prune(self, now: datetime) -> None:
        for key in [key for key, stream in self._streams.items() if now - stream.touched > self.keep]:
            del self._streams[key]

    def _held(self) -> int:
        return sum(stream.size() for stream in self._streams.values())

    def _stream(self, placement: str, now: datetime) -> Stream:
        found = self._streams.get(placement)
        if found is None:
            found = self._streams[placement] = Stream(epoch=secrets.token_hex(8), touched=now)
        found.touched = now
        return found

    # -- the parts -------------------------------------------------------------------------------------------------

    def put(self, placement: str, index: int, part: bytes, now: datetime, *, epoch: str | None) -> Put:
        """The source's part `index`. `epoch` is the one the source's earlier puts were answered with (None for its
        first): a different one means the relay lost the stream - the answer is `restart` and the source sends from
        part 0. A part the target took already is answered as accepted without being held again (a repetition after a
        lost answer); one beyond the window or the relay's bound is not taken."""
        if not 0 <= index or len(part) > PART_CT_BYTES or not part:
            raise ValueError("part_invalid")
        with self._lock:
            self._prune(now)
            known = self._streams.get(placement)
            stream = self._stream(placement, now)
            if epoch is not None and (known is None or known.epoch != epoch):
                return Put(accepted=False, epoch=stream.epoch, taken=stream.taken, restart=True)
            if index < stream.taken:
                return Put(accepted=True, epoch=stream.epoch, taken=stream.taken)
            held = stream.parts.get(index)
            grows = len(part) - (0 if held is None else len(held))
            if index >= stream.taken + self.window or self._held() + grows > self.total:
                return Put(accepted=False, epoch=stream.epoch, taken=stream.taken)
            stream.parts[index] = part
            return Put(accepted=True, epoch=stream.epoch, taken=stream.taken)

    def get(self, placement: str, index: int, now: datetime, *, epoch: str | None) -> Got:
        """Part `index` for the target without taking it; `lost` when the target read an earlier epoch (the relay was
        restarted or forgot the stream), pending (no part) while the source has not put it yet."""
        with self._lock:
            self._prune(now)
            stream = self._streams.get(placement)
            if stream is None:
                return Got(lost=epoch is not None)
            stream.touched = now
            if epoch is not None and epoch != stream.epoch:
                return Got(epoch=stream.epoch, lost=True)
            return Got(part=stream.parts.get(index), epoch=stream.epoch)

    def take(self, placement: str, through: int, now: datetime, *, epoch: str) -> int:
        """The target stored every part below `through`: they leave the relay. Returns `taken` (unchanged for an
        older epoch or a smaller number, so a repetition changes nothing)."""
        with self._lock:
            stream = self._streams.get(placement)
            if stream is None or stream.epoch != epoch:
                return 0
            stream.touched = now
            if through > stream.taken:
                for index in [index for index in stream.parts if index < through]:
                    del stream.parts[index]
                stream.taken = through
            return stream.taken

    def restart(self, placement: str, now: datetime) -> str:
        """The target begins the transfer anew (after `lost`, or a restart of its own): a new epoch, nothing held."""
        with self._lock:
            old = self._streams.pop(placement, None)
            stream = self._stream(placement, now)
            if old is not None:
                stream.values = old.values
            return stream.epoch

    # -- the order and the result ----------------------------------------------------------------------------------

    def put_value(self, placement: str, kind: str, sealed: bytes, sig: str, now: datetime) -> bool:
        """The order (from the source) or the result (from the target); the same again replaces it. False when the
        relay's bound is reached (the sender asks again)."""
        if kind not in VALUES or not sealed or len(sealed) > VALUE_BYTES:
            raise ValueError("value_invalid")
        with self._lock:
            self._prune(now)
            stream = self._stream(placement, now)
            held = stream.values.get(kind)
            grows = len(sealed) - (0 if held is None else len(held[0]))
            if self._held() + grows > self.total:
                return False
            stream.values[kind] = (sealed, sig)
            return True

    def get_value(self, placement: str, kind: str, now: datetime) -> tuple[bytes, str] | None:
        with self._lock:
            self._prune(now)
            stream = self._streams.get(placement)
            if stream is None:
                return None
            stream.touched = now
            return stream.values.get(kind)

    def drop(self, placement: str) -> bool:
        """Forget a placement that ended; True when the relay held something of it."""
        with self._lock:
            return self._streams.pop(placement, None) is not None

    # -- for tests and the operator's look -------------------------------------------------------------------------

    def held_bytes(self) -> int:
        with self._lock:
            return self._held()

    def streams(self) -> int:
        with self._lock:
            return len(self._streams)

    def clear(self) -> None:
        """Forget everything, as a restart of the hub does (tests)."""
        with self._lock:
            self._streams.clear()


RELAY = Relay()
"""The hub process's relay of placed runs."""
