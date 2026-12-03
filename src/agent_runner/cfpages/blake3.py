"""BLAKE3 (unkeyed hash, 32 bytes) for the asset keys of Cloudflare Pages (ADR-524 section 4).

Cloudflare Pages names every uploaded asset by `blake3(base64(content) + extension)` - the first 32 hex digits - and
looks it up by the same key when it serves the deployment (wrangler's `hashFile`); a wrong key uploads fine and is
never served. The runner has no BLAKE3 library, so this is the reference algorithm of the BLAKE3 paper (section 5,
`reference_impl.rs`) in plain Python: the compression function, chunks of 1024 bytes in blocks of 64 and the binary
tree of chaining values. `digest(data)` is `blake3(data).digest()`; the module `blake3` is used instead when it is
installed (the same function, faster). Tests compare both with the official test vectors.
"""

from __future__ import annotations

import importlib
import struct
from collections.abc import Callable

IV = (0x6A09E667, 0xBB67AE85, 0x3C6EF372, 0xA54FF53A, 0x510E527F, 0x9B05688C, 0x1F83D9AB, 0x5BE0CD19)
PERMUTATION = (2, 6, 3, 10, 7, 0, 4, 13, 1, 11, 12, 5, 9, 14, 15, 8)
CHUNK_START, CHUNK_END, PARENT, ROOT = 1, 2, 4, 8
BLOCK_LEN = 64
CHUNK_LEN = 1024
MASK = 0xFFFFFFFF
_WORDS = struct.Struct("<16I")
_OUT = struct.Struct("<8I")


def _g(state: list[int], a: int, b: int, c: int, d: int, x: int, y: int) -> None:  # noqa: PLR0917 - G of the paper
    sa, sb, sc, sd = state[a], state[b], state[c], state[d]
    sa = (sa + sb + x) & MASK
    sd ^= sa
    sd = ((sd >> 16) | (sd << 16)) & MASK
    sc = (sc + sd) & MASK
    sb ^= sc
    sb = ((sb >> 12) | (sb << 20)) & MASK
    sa = (sa + sb + y) & MASK
    sd ^= sa
    sd = ((sd >> 8) | (sd << 24)) & MASK
    sc = (sc + sd) & MASK
    sb ^= sc
    sb = ((sb >> 7) | (sb << 25)) & MASK
    state[a], state[b], state[c], state[d] = sa, sb, sc, sd


def compress(cv: tuple[int, ...], words: tuple[int, ...], counter: int, block_len: int, flags: int) -> list[int]:
    """The 16 words of the compression function (the first 8 are the next chaining value)."""
    state = [*cv, IV[0], IV[1], IV[2], IV[3], counter & MASK, (counter >> 32) & MASK, block_len, flags]
    m = list(words)
    for round_index in range(7):
        _g(state, 0, 4, 8, 12, m[0], m[1])
        _g(state, 1, 5, 9, 13, m[2], m[3])
        _g(state, 2, 6, 10, 14, m[4], m[5])
        _g(state, 3, 7, 11, 15, m[6], m[7])
        _g(state, 0, 5, 10, 15, m[8], m[9])
        _g(state, 1, 6, 11, 12, m[10], m[11])
        _g(state, 2, 7, 8, 13, m[12], m[13])
        _g(state, 3, 4, 9, 14, m[14], m[15])
        if round_index < 6:
            m = [m[index] for index in PERMUTATION]
    for index in range(8):
        state[index] ^= state[index + 8]
        state[index + 8] ^= cv[index]
    return state


def _chunk(data: bytes | memoryview, counter: int, last_flags: int) -> tuple[int, ...]:
    """The chaining value of one chunk (at most `CHUNK_LEN` bytes, at least one block, also an empty one)."""
    cv: tuple[int, ...] = IV
    blocks = max(1, -(-len(data) // BLOCK_LEN))
    for index in range(blocks):
        block = bytes(data[index * BLOCK_LEN : (index + 1) * BLOCK_LEN])
        flags = (CHUNK_START if index == 0 else 0) | (CHUNK_END | last_flags if index == blocks - 1 else 0)
        cv = tuple(compress(cv, _WORDS.unpack(block.ljust(BLOCK_LEN, b"\0")), counter, len(block), flags)[:8])
    return cv


def _parent(left: tuple[int, ...], right: tuple[int, ...], flags: int) -> tuple[int, ...]:
    return tuple(compress(IV, (*left, *right), 0, BLOCK_LEN, PARENT | flags)[:8])


def reference(data: bytes) -> bytes:
    """The 32-byte BLAKE3 hash of `data` (module docstring)."""
    view = memoryview(data)
    chunks = max(1, -(-len(data) // CHUNK_LEN))
    if chunks == 1:
        return _OUT.pack(*_chunk(view, 0, ROOT))
    stack: list[tuple[int, ...]] = []
    for index in range(chunks - 1):
        cv = _chunk(view[index * CHUNK_LEN : (index + 1) * CHUNK_LEN], index, 0)
        done = index + 1
        while done & 1 == 0:
            cv = _parent(stack.pop(), cv, 0)
            done >>= 1
        stack.append(cv)
    cv = _chunk(view[(chunks - 1) * CHUNK_LEN :], chunks - 1, 0)
    while len(stack) > 1:
        cv = _parent(stack.pop(), cv, 0)
    return _OUT.pack(*_parent(stack.pop(), cv, ROOT))


def _native() -> Callable[[bytes], bytes] | None:
    """`blake3.blake3(data).digest` when the module `blake3` is installed, else None (imported by name: it is
    optional and has no type stubs)."""
    try:
        hasher = importlib.import_module("blake3").blake3
    except ImportError:
        return None
    return lambda data: bytes(hasher(data).digest())


digest: Callable[[bytes], bytes] = _native() or reference
"""The BLAKE3 hash in use (module docstring)."""
