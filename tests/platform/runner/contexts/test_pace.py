"""The size of the pieces of a checkpoint by the answers to those sent before (`agent_runner.contexts.pace`)."""

from __future__ import annotations

import io
import random

from agent_runner.contexts.archive import LARGE_PIECE_BYTES, PIECE_BYTES, compress_chunks
from agent_runner.contexts.pace import FAST_SECONDS, HOLD_SECONDS, LARGE_SEEN, SLOW_SECONDS, SMALL_SEEN, Pace

MBIT = 1_000_000 / 8


def seconds(size: int, mbit: float) -> float:
    """The transfer of a piece as base64 in JSON."""
    return size * 4 / 3 / (mbit * MBIT)


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


def test_a_new_runner_sends_small_pieces() -> None:
    assert Pace().piece_bytes() == PIECE_BYTES


def test_a_slow_link_never_gets_a_large_piece() -> None:
    pace = Pace()
    for _ in range(100):
        pace.answered(PIECE_BYTES + 28, seconds(PIECE_BYTES, 15))
    assert pace.piece_bytes() == PIECE_BYTES


def test_one_fast_answer_among_slow_ones_proves_the_link() -> None:
    """A busy hub makes single answers slow; the link is as fast as the fastest of them."""
    pace = Pace()
    for _ in range(SMALL_SEEN - 1):
        pace.answered(PIECE_BYTES, 2.0)
    assert pace.piece_bytes() == PIECE_BYTES
    pace.answered(PIECE_BYTES, FAST_SECONDS)
    assert pace.piece_bytes() == LARGE_PIECE_BYTES


def test_a_short_last_piece_proves_nothing() -> None:
    pace = Pace()
    pace.answered(PIECE_BYTES - 1, 0.001)
    assert pace.piece_bytes() == PIECE_BYTES


def test_slow_large_pieces_bring_the_small_ones_back_for_a_while() -> None:
    clock = Clock()
    pace = Pace(clock)
    pace.answered(PIECE_BYTES, 0.01)
    for _ in range(LARGE_SEEN - 1):
        pace.answered(LARGE_PIECE_BYTES, SLOW_SECONDS + 0.1)
    assert pace.piece_bytes() == LARGE_PIECE_BYTES
    pace.answered(LARGE_PIECE_BYTES, SLOW_SECONDS + 0.1)
    assert pace.piece_bytes() == PIECE_BYTES
    pace.answered(PIECE_BYTES, 0.01)
    assert pace.piece_bytes() == PIECE_BYTES
    clock.now = HOLD_SECONDS
    assert pace.piece_bytes() == LARGE_PIECE_BYTES


def test_an_archive_is_cut_into_the_size_asked_for() -> None:
    pieces: list[bytes] = []
    noise = random.Random(3).randbytes(2 * LARGE_PIECE_BYTES)
    compress_chunks(io.BytesIO(noise), lambda _i, piece: pieces.append(piece), LARGE_PIECE_BYTES)
    assert [len(piece) for piece in pieces[:-1]] == [LARGE_PIECE_BYTES] * 2
