"""The pack a runner sends with one commit of a session, read strictly before `git` sees it (ADR-5951).

`read(data)` accepts a pack of version 2 whose objects are whole - no delta, no tag -, with exactly one commit, and
gives every object under the ID its content has, with what the commit and the trees name. Everything a pack states
about sizes is checked against bounds before memory is used for it: at most `OBJECTS` objects, at most `CONTENT_BYTES`
of content in all, and each object exactly as long as its entry says. So a pack that unpacks to far more than it
weighs is refused here, whatever `git` would do with it.
"""

from __future__ import annotations

import hashlib
import zlib
from dataclasses import dataclass, field

COMMIT, TREE, BLOB = "commit", "tree", "blob"
KINDS = {1: COMMIT, 2: TREE, 3: BLOB}
OBJECTS = 100_000
CONTENT_BYTES = 96 * 1024 * 1024
"""The most content of one pack; the runner sends at most 64 MiB (`gitsend.CONTENT_LIMIT`) and the commit."""
PACK_BYTES = CONTENT_BYTES + 4 * 1024 * 1024
"""The most bytes of the pack itself: content that does not compress, and the heads of its entries."""
PIECE = 64 * 1024
TRAILER = 20
DIRECTORY = b"40000"
SUBMODULE = b"160000"
MODES = frozenset({DIRECTORY, SUBMODULE, b"100644", b"100755", b"120000"})


class PackInvalid(Exception):
    """The body is no pack of one commit the mirror takes."""


@dataclass
class Pack:
    """What a pack holds and names."""

    commit: str = ""
    parents: tuple[str, ...] = ()
    held: dict[str, str] = field(default_factory=dict)
    """The kind of every object of the pack by its ID."""
    named: dict[str, str] = field(default_factory=dict)
    """The kind of every tree and blob its objects name, by its ID; the parents stand in `parents`, and the commit of a
    submodule belongs to another repository."""

    def name(self, sha: str, kind: str) -> None:
        if self.named.setdefault(sha, kind) != kind:
            raise PackInvalid("an object named as two kinds")


def read(data: bytes) -> Pack:
    """The pack `data` (module docstring), or `PackInvalid`."""
    end = len(data) - TRAILER
    if end < 12 or data[:8] != b"PACK\x00\x00\x00\x02":
        raise PackInvalid("no pack")
    if hashlib.sha1(memoryview(data)[:end], usedforsecurity=False).digest() != data[end:]:
        raise PackInvalid("checksum")
    count, at, left, found = int.from_bytes(data[8:12], "big"), 12, CONTENT_BYTES, Pack()
    if count > OBJECTS:
        raise PackInvalid("too many objects")
    for _ in range(count):
        kind, size, at = _head(data, at, end)
        left -= size
        if left < 0:
            raise PackInvalid("too much content")
        content, at = _content(data, at, end, size)
        digest = hashlib.sha1(f"{kind} {size}\0".encode("ascii"), usedforsecurity=False)
        digest.update(content)
        sha = digest.hexdigest()
        found.held[sha] = kind
        if kind == COMMIT:
            if found.commit:
                raise PackInvalid("more than one commit")
            found.commit = sha
            _commit(content, found)
        elif kind == TREE:
            _tree(content, found)
    if at != end or not found.commit:
        raise PackInvalid("end")
    return found


def _head(data: bytes, at: int, end: int) -> tuple[str, int, int]:
    """The kind and the size of the entry at `at`, and where its content starts."""
    size = shift = code = 0
    while True:
        if at >= end or shift > 32:
            raise PackInvalid("entry")
        byte = data[at]
        at += 1
        if shift == 0:
            code, size, shift = (byte >> 4) & 7, byte & 15, 4
        else:
            size |= (byte & 0x7F) << shift
            shift += 7
        if not byte & 0x80:
            break
    if code not in KINDS:
        raise PackInvalid("kind")
    return KINDS[code], size, at


def _content(data: bytes, at: int, end: int, size: int) -> tuple[bytes, int]:
    """The content of exactly `size` bytes whose compressed form starts at `at`, and where that form ends."""
    engine, out = zlib.decompressobj(), bytearray()
    while not engine.eof:
        piece = data[at : min(at + PIECE, end)]
        if not piece:
            raise PackInvalid("entry ends early")
        try:
            out += engine.decompress(piece, size + 1 - len(out))
        except zlib.error:
            raise PackInvalid("compression") from None
        if len(out) > size:
            break
        at += len(piece) - len(engine.unconsumed_tail) - len(engine.unused_data)
    if len(out) != size:
        raise PackInvalid("size")
    return bytes(out), at


def _commit(content: bytes, found: Pack) -> None:
    """The tree and the parents the commit `content` names."""
    lines = content.partition(b"\n\n")[0].split(b"\n")
    found.name(_oid(lines[0], b"tree "), TREE)
    parents = []
    for line in lines[1:]:
        if not line.startswith(b"parent "):
            break
        parents.append(_oid(line, b"parent "))
    found.parents = tuple(parents)


def _oid(line: bytes, label: bytes) -> str:
    text = line.removeprefix(label).decode("ascii", "replace")
    if not line.startswith(label) or len(text) != 40 or set(text) - set("0123456789abcdef"):
        raise PackInvalid("commit")
    return text


def _tree(content: bytes, found: Pack) -> None:
    """The files and subtrees the tree `content` names."""
    at = 0
    while at < len(content):
        close = content.find(b"\0", at)
        mode, blank, name = content[at : max(close, at)].partition(b" ")
        at = close + 21
        if close < 0 or not blank or not name or mode not in MODES or at > len(content):
            raise PackInvalid("tree")
        if mode != SUBMODULE:
            found.name(content[close + 1 : at].hex(), TREE if mode == DIRECTORY else BLOB)
