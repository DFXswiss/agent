"""Git's smart HTTP protocol as GitHub serves it below ``<web>/<owner>/<name>.git/``: the fetch and the listing of refs,
protocol version 2, at ``POST git-upload-pack`` (HOT-58), and the push at ``GET info/refs?service=git-receive-pack`` and
``POST git-receive-pack`` (ADR-370 addendum of 2026-12-26). The double answers from its object store.

`parse_fetch(body)` reads the request: ``command=fetch``, capabilities, a delimiter, then arguments; it returns the
``want`` SHAs and refuses a request without ``done`` (the double does not negotiate) or with another command.
`requested_format(body)` is the ``object-format`` capability the request names (``sha1`` when it names none, as git
assumes), `limits(body)` its ``deepen`` and ``filter``, `ref_prefixes(body)` the prefixes of a ``command=ls-refs``.
`pack(objects, wants)` is a pack (version 2) of every object reachable from the wanted commits - commits,
trees and blobs, each stored whole (zlib, no deltas), and of the wanted blobs themselves - with the trailer of the
store's object format (the SHA-1 or SHA-256 of everything before it); with a depth only that many commits of each
history, with a filter without the trees and blobs it leaves out unless they are wanted by name.
`answer(pack_bytes)` frames it as GitHub does:
``packfile``, side band 1 in pieces of at most `BAND_MAX` bytes, a flush packet. `error(text)` is an ``ERR`` line,
GitHub's answer to a ``want`` it does not serve (``not our ref``).

A push: `offer(refs, format)` is the answer of ``info/refs``, `parse_push(body)` reads the commands and the pack,
`unpack(objects, pack)` stores its objects (whole ones only: the runner sends no deltas) and `report(results)` is the
answer: ``unpack ok`` and ``ok`` or ``ng <reason>`` per ref.
"""

from __future__ import annotations

import hashlib
import zlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from agent_doubles.github.objects import (
    SHA1,
    SHA256,
    SIGNATURE_HEADERS,
    Commit,
    ObjectStore,
    Signature,
    TreeEntry,
    tree_payload,
)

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


@dataclass(frozen=True)
class Limits:
    """What a fetch leaves out: commits beyond `depth`, and the objects of its `filter`."""

    depth: int | None = None
    filter: str | None = None


def limits(body: bytes) -> Limits:
    """The ``deepen`` and ``filter`` of a fetch request; a filter GitHub refuses is a `FetchError`."""
    depth, kept = None, None
    for line in lines(body):
        if line is not None and line.startswith(b"deepen "):
            depth = int(line[7:])
        elif line is not None and line.startswith(b"filter "):
            kept = line[7:].decode()
            if kept not in {"tree:0", "blob:none"}:
                raise FetchError(f"filter {kept} is not served")
    return Limits(depth, kept)


def ref_prefixes(body: bytes) -> list[str] | None:
    """The prefixes of a ``command=ls-refs`` request; None for another command."""
    found = lines(body)
    if not found or found[0] != b"command=ls-refs":
        return None
    return [line[11:].decode() for line in found if line is not None and line.startswith(b"ref-prefix ")]


def listed(refs: Mapping[str, str], head: str, prefixes: Sequence[str]) -> bytes:
    """The answer of ``ls-refs``: ``HEAD`` (the branch `head`) and `refs` by name, those that start with a prefix."""
    named = [(name, refs[name], "") for name in sorted(refs)]
    if head in refs:
        named.insert(0, ("HEAD", refs[head], f" symref-target:{head}"))
    found = [pkt(f"{sha} {name}{more}\n".encode()) for name, sha, more in named if name.startswith(tuple(prefixes))]
    return b"".join(found) + b"0000"


def _payload(objects: ObjectStore, sha: str, kind: str) -> bytes:
    if kind == "blob":
        return objects.blob(sha)
    if kind == "tree":
        return tree_payload(objects.tree(sha))
    return objects.commit(sha).payload()


def shallow(objects: ObjectStore, wants: list[str], depth: int | None) -> tuple[set[str], list[str]]:
    """The commits a fetch of `wants` with `depth` sends, and those of them whose parents it leaves out."""
    found: dict[str, int] = {}
    todo = [(sha, 1) for sha in wants if objects.kind(sha) == "commit"]
    while todo:
        sha, level = todo.pop(0)
        if sha in found:
            continue
        found[sha] = level
        if depth is None or level < depth:
            todo.extend((parent, level + 1) for parent in objects.commit(sha).parents)
    cut = [sha for sha in found if any(parent not in found for parent in objects.commit(sha).parents)]
    return set(found), cut


def reachable(objects: ObjectStore, wants: list[str], kept: Limits = Limits()) -> list[tuple[str, str]]:
    """`(sha, kind)` of every object reachable from the objects `wants` within `kept`, each once, in the order
    found."""
    seen: dict[str, str] = {}
    commits, _cut = shallow(objects, wants, kept.depth)
    left_out = {None: set(), "blob:none": {"blob"}, "tree:0": {"tree", "blob"}}[kept.filter]
    todo: list[tuple[str, str]] = [(sha, objects.kind(sha) or "commit") for sha in reversed(wants)]
    while todo:
        sha, kind = todo.pop()
        if sha in seen or (kind == "commit" and sha not in commits) or (kind in left_out and sha not in wants):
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


def pack(objects: ObjectStore, wants: list[str], kept: Limits = Limits()) -> bytes:
    """A version 2 pack of everything reachable from `wants` within `kept` (module docstring)."""
    found = reachable(objects, wants, kept)
    body = bytearray(b"PACK" + (2).to_bytes(4, "big") + len(found).to_bytes(4, "big"))
    for sha, kind in found:
        data = _payload(objects, sha, kind)
        body += _header(kind, len(data)) + zlib.compress(data)
    if objects.object_format == SHA256:
        return bytes(body) + hashlib.sha256(body).digest()
    return bytes(body) + hashlib.sha1(body, usedforsecurity=False).digest()


def answer(data: bytes, cut: Sequence[str] | None = None) -> bytes:
    """The fetch answer carrying the pack `data` (module docstring), after the commits `cut` whose parents it leaves out
    (``shallow-info``, sent only for a fetch with a depth)."""
    pieces = [pkt(b"\x01" + data[start : start + BAND_MAX]) for start in range(0, len(data), BAND_MAX)]
    before = b""
    if cut is not None:
        before = pkt(b"shallow-info\n") + b"".join(pkt(f"shallow {sha}\n".encode()) for sha in cut) + b"0001"
    return before + pkt(b"packfile\n") + b"".join(pieces) + b"0000"


def error(text: str) -> bytes:
    return pkt(f"ERR {text}\n".encode())


# -- a push ------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Command:
    """One command of a push: `ref` from `old` to `new` (all zeros: the ref does not exist)."""

    ref: str
    old: str
    new: str

    @property
    def creates(self) -> bool:
        return set(self.old) == {"0"}

    @property
    def deletes(self) -> bool:
        return set(self.new) == {"0"}


def offer(refs: Mapping[str, str], object_format: str) -> bytes:
    """The answer of ``info/refs?service=git-receive-pack`` (module docstring)."""
    offered = f"report-status delete-refs side-band-64k quiet atomic ofs-delta object-format={object_format}"
    named = [f"{refs[name]} {name}" for name in sorted(refs)] or [
        f"{'0' * (64 if object_format == SHA256 else 40)} capabilities^{{}}"
    ]
    first, *rest = named
    found = [pkt(f"{first}\0{offered}\n".encode()), *(pkt(f"{line}\n".encode()) for line in rest)]
    return pkt(b"# service=git-receive-pack\n") + b"0000" + b"".join(found) + b"0000"


def parse_push(body: bytes) -> tuple[list[Command], bytes]:
    """The commands of a push and its pack (empty for one that only deletes)."""
    found: list[Command] = []
    position = 0
    while (length := int(body[position : position + 4], 16)) != 0:
        line = body[position + 4 : position + length]
        old, new, ref = line.split(b"\0", 1)[0].decode().rstrip("\n").split(" ")
        found.append(Command(ref, old, new))
        position += length
    data = body[position + 4 :]
    if not found or all(command.deletes for command in found) != (not data):
        raise FetchError("a push needs commands, and a pack unless every one deletes")
    return found, data


def _signature(line: str) -> Signature:
    who, _, when = line.rpartition("> ")
    name, _, email = who.partition(" <")
    return Signature(name, email, int(when.split(" ")[0]))


def _commit(data: bytes) -> Commit:
    """An unsigned or signed commit object as `Commit` (the `signature` without its header)."""
    head, _, message = data.decode().partition("\n\n")
    fields: dict[str, list[str]] = {}
    name = ""
    for line in head.split("\n"):
        if line.startswith(" "):
            fields[name][-1] += "\n" + line[1:]
            continue
        name, _, value = line.partition(" ")
        fields.setdefault(name, []).append(value)
    signature = next((fields[header][0] for header in SIGNATURE_HEADERS.values() if header in fields), None)
    people = _signature(fields["author"][0]), _signature(fields["committer"][0])
    return Commit(fields["tree"][0], tuple(fields.get("parent", [])), *people, message, signature)


def _tree(data: bytes, width: int) -> list[TreeEntry]:
    found, at = [], 0
    while at < len(data):
        end = data.index(b"\0", at)
        mode, _, name = data[at:end].decode().partition(" ")
        found.append(TreeEntry(name, mode, data[end + 1 : end + 1 + width].hex()))
        at = end + 1 + width
    return found


def unpack(objects: ObjectStore, data: bytes) -> list[str]:
    """Store every object of the pack `data`; their IDs. Blobs come before the trees that name them, trees before
    their parents, as the store demands; the pack may hold them in any order."""
    kinds = {code: kind for kind, code in TYPE_CODES.items()}
    found: dict[str, list[bytes]] = {kind: [] for kind in TYPE_CODES}
    position = 12
    for _ in range(int.from_bytes(data[8:12], "big")):
        code = (data[position] >> 4) & 7
        while data[position] & 0x80:
            position += 1
        engine = zlib.decompressobj()
        found[kinds[code]].append(engine.decompress(data[position + 1 :]))
        position = len(data) - len(engine.unused_data)
    width = 32 if objects.object_format == SHA256 else 20
    stored = [objects.put_blob(content) for content in found["blob"]]
    trees = [_tree(content, width) for content in found["tree"]]
    while trees:
        ready = [tree for tree in trees if all(objects.kind(entry.sha) is not None for entry in tree)]
        if not ready:
            raise FetchError("a tree names an object nobody has")
        stored += [objects.put_tree(tree) for tree in ready]
        trees = [tree for tree in trees if tree not in ready]
    return stored + [objects.put_commit(_commit(content)) for content in found["commit"]]


def report(results: Sequence[tuple[str, str | None]], unpacked: str = "ok") -> bytes:
    """The report of a push: per ref None (``ok``) or why it was refused."""
    found = [f"ok {ref}\n" if reason is None else f"ng {ref} {reason}\n" for ref, reason in results]
    return b"".join(pkt(line.encode()) for line in [f"unpack {unpacked}\n", *found]) + b"0000"
