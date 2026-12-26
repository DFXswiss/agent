"""Git's smart HTTP fetch, protocol version 2, as GitHub serves it at ``POST <web>/<owner>/<name>.git/git-upload-pack``
(HOT-58): the double answers a fetch with ``done`` from its object store.

`parse_fetch(body)` reads the request: ``command=fetch``, capabilities, a delimiter, then arguments; it returns the
``want`` SHAs and refuses a request without ``done`` (the double does not negotiate) or with another command.
`requested_format(body)` is the ``object-format`` capability the request names (``sha1`` when it names none, as git
assumes). `pack(objects, wants)` is a pack (version 2) of every object reachable from the wanted commits - commits,
trees and blobs, each stored whole (zlib, no deltas), and of the wanted blobs themselves - with the trailer of the store's object format (the SHA-1 or
SHA-256 of everything before it). `answer(pack_bytes)` frames it as GitHub does:
``packfile``, side band 1 in pieces of at most `BAND_MAX` bytes, a flush packet. `error(text)` is an ``ERR`` line,
GitHub's answer to a ``want`` it does not serve (``not our ref``).
"""

from __future__ import annotations

import hashlib
import zlib

from agent_doubles.github.objects import SHA1, SHA256, ObjectStore, tree_payload

TYPE_CODES = {"commit": 1, "tree": 2, "blob": 3}
BAND_MAX = 65515
"""The longest side-band payload: 65520 bytes of a pkt-line minus the length and the band byte."""


class FetchError(ValueError):
    """A request the double does not answer with a pack."""


def pkt(data: bytes) -> bytes:
    return b"%04x" % (len(data) + 4) + data


def lines(body: bytes) -> list[bytes | None]:
    """The pkt-lines of `body` without their line end; None stands for a flush or delimiter packet."""
    out: list[bytes | None] = []
    position = 0
    while position < len(body):
        try:
            length = int(body[position : position + 4], 16)
        except ValueError:
            raise FetchError("invalid pkt-line") from None
        if length < 4:
            out.append(None)
            position += 4
            continue
        if position + length > len(body):
            raise FetchError("truncated pkt-line")
        out.append(body[position + 4 : position + length].rstrip(b"\n"))
        position += length
    return out


def parse_fetch(body: bytes) -> list[str]:
    """The wanted objects of a v2 fetch request with ``done`` (module docstring)."""
    found = lines(body)
    if not found or found[0] != b"command=fetch":
        raise FetchError("only command=fetch is served")
    wants = [line[5:].decode() for line in found if line is not None and line.startswith(b"want ")]
    if b"done" not in found or not wants:
        raise FetchError("a fetch needs want and done")
    return wants


def requested_format(body: bytes) -> str:
    """The object format a fetch request names (module docstring)."""
    for line in lines(body):
        if line is not None and line.startswith(b"object-format="):
            return line.removeprefix(b"object-format=").decode("ascii", "replace")
    return SHA1


def _payload(objects: ObjectStore, sha: str, kind: str) -> bytes:
    if kind == "blob":
        return objects.blob(sha)
    if kind == "tree":
        return tree_payload(objects.tree(sha))
    return objects.commit(sha).payload()


def reachable(objects: ObjectStore, wants: list[str]) -> list[tuple[str, str]]:
    """`(sha, kind)` of every object reachable from the commits and blobs `wants`, each once, in the order found."""
    seen: dict[str, str] = {}
    todo: list[tuple[str, str]] = [(sha, objects.kind(sha) or "commit") for sha in reversed(wants)]
    while todo:
        sha, kind = todo.pop()
        if sha in seen:
            continue
        seen[sha] = kind
        if kind == "commit":
            commit = objects.commit(sha)
            todo.extend((parent, "commit") for parent in commit.parents)
            todo.append((commit.tree, "tree"))
        elif kind == "tree":
            todo.extend((entry.sha, entry.kind) for entry in reversed(objects.tree(sha)))
    return list(seen.items())


def _header(kind: str, size: int) -> bytes:
    byte = (TYPE_CODES[kind] << 4) | (size & 0x0F)
    size >>= 4
    out = bytearray()
    while size:
        out.append(byte | 0x80)
        byte, size = size & 0x7F, size >> 7
    out.append(byte)
    return bytes(out)


def pack(objects: ObjectStore, wants: list[str]) -> bytes:
    """A version 2 pack of everything reachable from `wants` (module docstring)."""
    found = reachable(objects, wants)
    body = bytearray(b"PACK" + (2).to_bytes(4, "big") + len(found).to_bytes(4, "big"))
    for sha, kind in found:
        data = _payload(objects, sha, kind)
        body += _header(kind, len(data)) + zlib.compress(data)
    if objects.object_format == SHA256:
        return bytes(body) + hashlib.sha256(body).digest()
    return bytes(body) + hashlib.sha1(body, usedforsecurity=False).digest()


def answer(data: bytes) -> bytes:
    """The fetch answer carrying the pack `data` (module docstring)."""
    pieces = [pkt(b"\x01" + data[start : start + BAND_MAX]) for start in range(0, len(data), BAND_MAX)]
    return pkt(b"packfile\n") + b"".join(pieces) + b"0000"


def error(text: str) -> bytes:
    return pkt(f"ERR {text}\n".encode())
