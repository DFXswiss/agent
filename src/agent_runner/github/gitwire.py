"""Git's wire format for the runner's Git traffic (HOT-58; ADR-370 addendum of 2026-12-26): a fetch over Git's smart
HTTP protocol, version 2, read as an untrusted stream - written as a Git bundle for `github.bundle` without parsing a
single object, or read object by object (`entries`) -, and the listing of refs, all without the `git` binary. What is
sent (`git-receive-pack`) is `gitsend`.

`fetch_request(wants)` is the body of `POST <web>/<owner>/<name>.git/git-upload-pack` (header `Git-Protocol:
version=2`): `command=fetch`, `object-format=<format>`, a delimiter, `ofs-delta`, `no-progress`, one `want <sha>` per
commit and `done` - the server answers with the whole history of the wanted commits as one pack, no negotiation. The
format is the one of the wanted IDs (`gitobj.object_format`: `sha1` for 40 hex digits, `sha256` for 64; all wants of
one request have one format), as git names it: a server refuses a request whose format is not the repository's. With
`filtered` (`COMMITS_ONLY`, `NO_BLOBS`) the server leaves objects out that are not wanted by name, with `depth` it sends
only that many commits of each history; a server without filters answers with every object.

`refs_request(prefixes)` is the body of `command=ls-refs` (every ref whose name starts with a prefix, with the commit
behind an annotated tag and the target of `HEAD`), `parse_refs(raw)` its answer.

`Answer` reads the response piece by piece (`feed(chunk)`, then `close()`). It accepts exactly what a v2 fetch answer
with `done` is: optional sections before `packfile` (`acknowledgments`, `shallow-info`, `wanted-refs`,
`packfile-uris` - their lines are skipped, a delimiter ends each), then `packfile` and side-band packets: band 1 is
pack data (handed to `write`), band 2 progress (ignored), band 3 a fatal error (`FetchRefused`); a flush packet ends
it. An `ERR` line is a refusal of the server too (for example a commit it does not serve: `not our ref`). Everything
else - a length that is no lower-case hex, shorter than 4 or longer than `MAX_PKT`, data after the end, an answer that
ends early or has no pack - is `WireInvalid`. The pack data is checked on the way (`PackCheck`): it starts with
`PACK`, version 2 or 3, and ends with the hash of the object format (SHA-1, 20 bytes; SHA-256, 32 bytes) of everything
before it. The object count is reported, the objects are not read: `git clone` in the work VM indexes the pack and
checks every object id itself.

`bundle_header(refs)` is the head of a bundle: a v2 bundle (`# v2 git bundle`, one `<sha> <ref>` line per ref, an
empty line) for SHA-1 IDs, a v3 bundle (`# v3 git bundle`, the capability `@object-format=sha256`, the refs, an empty
line) for SHA-256 IDs - git writes and reads SHA-256 bundles only as v3; the pack follows it unchanged. A bundle
without prerequisites is a complete repository: `git clone x.bundle` makes a working tree with the modes of the commit
(executable bits included).

`entries(pack, fmt, limit=)` reads the objects of a pack one by one: every object is unpacked within `limit` bytes over
all of them, a delta (against an earlier object of the same pack, by offset or by ID) is applied, and each object is
given under the ID its content has, so a content GitHub sent under another name is never taken for the wanted one. The
number of objects (`OBJECTS_MAX`), the size of one (`OBJECT_BYTES`) and the width of every number (`NUMBER_BITS`) are
bounded as well. The objects a later delta may need are kept up to `kept` bytes (`BASES_BYTES`); an older one is
unpacked again. A pack in a file is read where it lies
(`mapped`), never whole. `blobs` is the same for a small pack of blobs (`objects.fetch`, which names single blobs as its
wants).
"""

from __future__ import annotations

import mmap
import re
import zlib
from collections import OrderedDict
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from agent_runner.github import gitobj

MAX_PKT = 65520
"""The longest pkt-line Git sends (`LARGE_PACKET_MAX`)."""
SECTIONS = frozenset({b"acknowledgments", b"shallow-info", b"wanted-refs", b"packfile-uris"})
SHA_RE = gitobj.OID_RE
REF_RE = re.compile(r"^(HEAD|refs/heads/[A-Za-z0-9._/-]{1,200})$")
PACK_TRAILERS = {gitobj.SHA1: 20, gitobj.SHA256: 32}
"""The length of a pack's trailer, the hash of everything before it, by object format."""
HEX4 = re.compile(rb"[0-9a-f]{4}")
FLUSH = b"0000"
DELIM = b"0001"
COMMITS_ONLY = "tree:0"
"""The filter of a fetch that leaves out every tree and blob: the commits alone."""
NO_BLOBS = "blob:none"
"""The filter of a fetch that leaves out every blob: the commits and their trees."""
PREFIX_RE = re.compile(r"^[A-Za-z0-9._/@+#=,{}%!&()$'~-]{1,255}$")
"""What a name of a listed ref may start with; any other name is asked over REST."""


class WireInvalid(Exception):
    """The answer is not a v2 fetch answer with a valid pack."""


class FetchRefused(Exception):
    """The server refused the fetch (`ERR` line or side band 3); `message` is its text, printable ASCII only."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def pkt(data: bytes) -> bytes:
    """One pkt-line: four hex digits of the length (itself included), then the data."""
    return b"%04x" % (len(data) + 4) + data


def fetch_request(wants: Sequence[str], *, filtered: str | None = None, depth: int | None = None) -> bytes:
    """The body of a v2 fetch of `wants` (full SHAs of one object format) with their whole history, or the last `depth`
    commits of it, without the objects `filtered` leaves out (module docstring)."""
    if not wants or any(SHA_RE.fullmatch(want) is None for want in wants):
        raise ValueError("wants must be full lower-case SHAs")
    formats = {gitobj.object_format(want) for want in wants}
    if len(formats) != 1:
        raise ValueError("wants must have one object format")
    named = pkt(f"object-format={formats.pop()}\n".encode())
    lines = [pkt(b"command=fetch\n"), named, DELIM, pkt(b"ofs-delta\n"), pkt(b"no-progress\n")]
    lines += [pkt(f"want {want}\n".encode()) for want in dict.fromkeys(wants)]
    lines += [] if depth is None else [pkt(f"deepen {depth}\n".encode())]
    lines += [] if filtered is None else [pkt(f"filter {filtered}\n".encode())]
    return b"".join([*lines, pkt(b"done\n"), FLUSH])


def refs_request(prefixes: Sequence[str], fmt: str = gitobj.SHA1) -> bytes:
    """The body of a v2 `ls-refs` of the refs that start with one of `prefixes` (module docstring)."""
    if not prefixes or any(PREFIX_RE.fullmatch(prefix) is None for prefix in prefixes):
        raise ValueError("ref prefixes")
    head = [pkt(b"command=ls-refs\n"), pkt(f"object-format={fmt}\n".encode()), DELIM]
    named = [pkt(f"ref-prefix {prefix}\n".encode()) for prefix in dict.fromkeys(prefixes)]
    return b"".join([*head, pkt(b"peel\n"), pkt(b"symrefs\n"), *named, FLUSH])


@dataclass(frozen=True)
class Ref:
    """One listed ref: the object it names, the object behind it when that is an annotated tag (`peeled`), and the ref
    a symbolic one (`HEAD`) stands for."""

    sha: str
    peeled: str | None = None
    target: str | None = None


def pkt_lines(raw: bytes) -> Iterator[bytes]:
    """The lines of a whole pkt-line answer that ends with a flush packet, without their line ends."""
    at = 0
    while True:
        head = raw[at : at + 4]
        if HEX4.fullmatch(head) is None:
            raise WireInvalid("pkt length is no hex")
        length = int(head, 16)
        if length == 0:
            if at + 4 != len(raw):
                raise WireInvalid("data after the end")
            return
        if length < 4 or length > MAX_PKT or at + length > len(raw):
            raise WireInvalid("pkt length out of range")
        yield raw[at + 4 : at + length].removesuffix(b"\n")
        at += length


def parse_refs(raw: bytes) -> dict[str, Ref]:
    """The refs of an `ls-refs` answer by name (module docstring). An `ERR` line ends the answer: no packet follows."""
    found: dict[str, Ref] = {}
    for line in pkt_lines(raw):
        if line.startswith(b"ERR "):
            raise FetchRefused(printable(line[4:]))
        sha, *rest = line.decode("utf-8", "replace").split(" ")
        if not rest or SHA_RE.fullmatch(sha) is None:
            raise WireInvalid("no line of a ref")
        named = {key: value for key, _, value in (item.partition(":") for item in rest[1:])}
        peeled = named.get("peeled")
        if peeled is not None and SHA_RE.fullmatch(peeled) is None:
            raise WireInvalid("no line of a ref")
        found[rest[0]] = Ref(sha, peeled, named.get("symref-target"))
    return found


def bundle_header(refs: Sequence[tuple[str, str]]) -> bytes:
    """The head of a bundle naming `refs` (`(sha, name)`, at least one, all of one object format; module docstring)."""
    if not refs:
        raise ValueError("a bundle names at least one ref")
    for sha, name in refs:
        if SHA_RE.fullmatch(sha) is None or REF_RE.fullmatch(name) is None:
            raise ValueError("invalid bundle ref")
    formats = {gitobj.object_format(sha) for sha, _name in refs}
    if len(formats) != 1:
        raise ValueError("bundle refs of more than one object format")
    named = b"".join(f"{sha} {name}\n".encode() for sha, name in refs)
    if formats.pop() == gitobj.SHA256:
        return b"# v3 git bundle\n@object-format=sha256\n" + named + b"\n"
    return b"# v2 git bundle\n" + named + b"\n"


def printable(raw: bytes) -> str:
    text = raw.decode("ascii", "replace").strip()
    return "".join(char if " " <= char <= "~" else "?" for char in text)[:200] or "refused"


class PackCheck:
    """The checks of the pack data passed through it (module docstring); `write` gets every byte unchanged; `fmt` is
    the object format of the repository, whose hash the trailer is."""

    def __init__(self, write: Callable[[bytes], object], fmt: str = gitobj.SHA1) -> None:
        self._write = write
        self._digest = gitobj.hasher(fmt)
        self._trailer = PACK_TRAILERS[fmt]
        self._head = b""
        self._tail = b""
        self.size = 0
        self.objects: int | None = None

    def feed(self, data: bytes) -> None:
        if self.objects is None:
            self._head += data
            if len(self._head) < 12:
                return
            if self._head[:4] != b"PACK" or int.from_bytes(self._head[4:8], "big") not in (2, 3):
                raise WireInvalid("not a pack")
            self.objects = int.from_bytes(self._head[8:12], "big")
            data, self._head = self._head, b""
        self.size += len(data)
        self._write(data)
        joined = self._tail + data
        self._digest.update(joined[: -self._trailer])
        self._tail = joined[-self._trailer :]

    def close(self) -> None:
        if self.objects is None or len(self._tail) != self._trailer or self._digest.digest() != self._tail:
            raise WireInvalid("the pack is incomplete or its checksum does not match")


class Answer:
    """A v2 fetch answer read piece by piece (module docstring); `fmt`: the object format of its pack."""

    def __init__(self, write: Callable[[bytes], object], fmt: str = gitobj.SHA1) -> None:
        self.pack = PackCheck(write, fmt)
        self._buffer = b""
        self._state = "sections"  # sections -> skip (a section's lines) -> packfile -> done

    def feed(self, chunk: bytes) -> None:
        """Read every complete pkt-line of the buffered data; the rest is kept once per call, so many tiny packets
        cost linear time, not quadratic."""
        buffer = self._buffer + chunk
        position = 0
        try:
            while len(buffer) - position >= 4:
                head = buffer[position : position + 4]
                if HEX4.fullmatch(head) is None:
                    raise WireInvalid("pkt length is no hex")
                length = int(head, 16)
                if length in (0, 1, 2):
                    position += 4
                    self._special(length)
                    continue
                if length < 4 or length > MAX_PKT:
                    raise WireInvalid("pkt length out of range")
                if len(buffer) - position < length:
                    break
                self._line(buffer[position + 4 : position + length])
                position += length
        finally:
            self._buffer = buffer[position:]

    def _special(self, length: int) -> None:
        if self._state == "done":
            raise WireInvalid("data after the end")
        if length == 0 and self._state == "packfile":
            self._state = "done"
            return
        if length == 1 and self._state == "skip":
            self._state = "sections"  # the delimiter after a section
            return
        raise WireInvalid("unexpected special packet")

    def _line(self, data: bytes) -> None:
        if self._state == "done":
            raise WireInvalid("data after the end")
        if data.startswith(b"ERR "):
            raise FetchRefused(printable(data[4:]))
        if self._state == "packfile":
            band, payload = data[:1], data[1:]
            if band == b"\x01":
                self.pack.feed(payload)
            elif band == b"\x03":
                raise FetchRefused(printable(payload))
            elif band != b"\x02":
                raise WireInvalid("unknown side band")
            return
        name = data.rstrip(b"\n")
        if name == b"packfile":
            self._state = "packfile"
        elif self._state == "sections" and name in SECTIONS:
            self._state = "skip"
        elif self._state != "skip":
            raise WireInvalid("unexpected line before the pack")

    def close(self) -> None:
        if self._buffer or self._state != "done":
            raise WireInvalid("the answer ended early")
        self.pack.close()


PIECE = 64 * 1024
CHUNK = 1024 * 1024
COMMIT, TREE, BLOB, TAG, OFS_DELTA, REF_DELTA = 1, 2, 3, 4, 6, 7
KINDS = {COMMIT: "commit", TREE: "tree", BLOB: "blob", TAG: "tag"}
"""The type codes of a pack's entries and the names of the objects."""
BASES_BYTES = 64 * 1024 * 1024
"""How much of a pack's objects is kept unpacked for the deltas that follow (`entries`)."""
AGAIN = 4
"""How many times the limit of a pack's objects may be unpacked again for deltas whose base was no longer kept."""
OBJECTS_MAX = 2_000_000
"""The most objects of a pack that are read (`entries`): empty ones cost no byte of its limit, but memory each."""
OBJECT_BYTES = 1024 * 1024 * 1024
"""The largest single object of a pack: it is made in memory, however high the limit over all objects is."""
NUMBER_BITS = 63
"""The widest number in a pack, as `git` reads it: a size or a distance beyond it is none, and each further byte would
make the number longer."""


def _widened(value: int) -> int:
    """`value`, a number that is being read, within `NUMBER_BITS`."""
    if value >> NUMBER_BITS:
        raise WireInvalid("a number of the pack is too large")
    return value


def _shifted(shift: int) -> int:
    """The place of the next seven bits; beyond `NUMBER_BITS` also a number of zeros is refused."""
    if shift > NUMBER_BITS:
        raise WireInvalid("a number of the pack is too long")
    return shift + 7


class _Pack:
    """A cursor over the complete, checked pack `data` (`PackCheck`); every read beyond its end is `WireInvalid`."""

    def __init__(self, data: memoryview, limit: int, end: int) -> None:
        self.data = data
        self.at = 12
        self.left = limit
        self.end = end
        """Where the objects end: before the trailer."""

    def byte(self) -> int:
        if self.at >= self.end:
            raise WireInvalid("the pack ends inside an object")
        self.at += 1
        return self.data[self.at - 1 : self.at][0]

    def head(self) -> tuple[int, int]:
        """The type and the unpacked size of the next entry."""
        found = self.byte()
        kind, size, shift = (found >> 4) & 7, found & 15, 4
        while found & 0x80:
            found = self.byte()
            size = _widened(size | (found & 0x7F) << shift)
            shift = _shifted(shift)
        return kind, size

    def offset(self) -> int:
        """The distance of an `OFS_DELTA` entry to its base."""
        found = self.byte()
        value = found & 0x7F
        while found & 0x80:
            found = self.byte()
            value = _widened(((value + 1) << 7) | (found & 0x7F))
        return value

    def oid(self, length: int) -> str:
        return bytes(self.byte() for _ in range(length)).hex()

    def take(self, size: int) -> None:
        """Count `size` unpacked bytes against the limit, before they are made."""
        self.left -= size
        if self.left < 0 or size > OBJECT_BYTES:
            raise WireInvalid("the objects of the pack are too large")

    def inflate(self, size: int) -> bytes:
        self.take(size)
        engine, out = zlib.decompressobj(), bytearray()
        while not engine.eof:
            piece = self.data[self.at : min(self.at + PIECE, self.end)]
            if not piece:
                raise WireInvalid("the pack ends inside an object")
            try:
                out += engine.decompress(piece, size + 1 - len(out))
            except zlib.error:
                raise WireInvalid("an object of the pack does not unpack") from None
            if len(out) > size:
                break
            self.at += len(piece) - len(engine.unconsumed_tail) - len(engine.unused_data)
        if len(out) != size:
            raise WireInvalid("an object of the pack has another size")
        return bytes(out)


def _delta(base: bytes, delta: bytes, pack: _Pack) -> bytes:
    """The object the delta `delta` makes of `base`."""
    at = 0

    def number() -> int:
        nonlocal at
        value = shift = 0
        while True:
            found = delta[at]
            at += 1
            value = _widened(value | (found & 0x7F) << shift)
            shift = _shifted(shift)
            if not found & 0x80:
                return value

    out = bytearray()
    try:
        if number() != len(base):
            raise WireInvalid("a delta of another base")
        size = number()
        pack.take(size)
        while at < len(delta):
            code = delta[at]
            at += 1
            if code & 0x80:
                parts = []
                for bit in range(7):
                    parts.append(delta[at] if code & (1 << bit) else 0)
                    at += 1 if code & (1 << bit) else 0
                start = int.from_bytes(bytes(parts[:4]), "little")
                length = int.from_bytes(bytes(parts[4:]), "little") or 0x10000
                piece = base[start : start + length]
            else:
                length = code
                piece = delta[at : at + length]
                at += length
            if not length or len(piece) != length or len(out) + length > size:
                raise WireInvalid("a delta outside its objects")
            out += piece
    except IndexError:
        raise WireInvalid("a delta ends early") from None
    if len(out) != size:
        raise WireInvalid("a delta of another size")
    return bytes(out)


class _Bases:
    """The unpacked objects of a pack by position (`entries`), the least recently used dropped beyond `most` bytes."""

    def __init__(self, again: _Pack, trailer: int, most: int) -> None:
        self.most = most
        self.kept: OrderedDict[int, tuple[int, bytes]] = OrderedDict()
        self.places: dict[str, int] = {}
        self.size = 0
        self._again = again
        self._trailer = trailer

    def keep(self, start: int, kind: int, data: bytes) -> None:
        self.kept[start] = (kind, data)
        self.size += len(data)
        while self.size > self.most and len(self.kept) > 1:
            self.size -= len(self.kept.popitem(last=False)[1][1])

    def base(self, reader: _Pack, start: int, kind: int) -> int | None:
        """The position of the base of the entry at `start` whose head `reader` just read; None for a whole object."""
        if kind == OFS_DELTA:
            found = start - reader.offset()
        elif kind == REF_DELTA:
            found = self.places.get(reader.oid(self._trailer), -1)
        elif kind in KINDS:
            return None
        else:
            raise WireInvalid("an entry of an unknown type")
        if found < 12 or found >= start:
            raise WireInvalid("a delta without its base")
        return found

    def at(self, start: int) -> tuple[int, bytes]:
        """The object at `start`, an entry read before: kept, or unpacked again with the deltas that lead to it."""
        reader, deltas = self._again, []
        place = start
        while place not in self.kept:
            reader.at = place
            kind, size = reader.head()
            before = self.base(reader, place, kind)
            data = reader.inflate(size)
            if before is None:
                self.keep(place, kind, data)
                break
            deltas.append((place, data))
            place = before
        kind, data = self.kept[place]
        self.kept.move_to_end(place)
        for made, delta in reversed(deltas):
            data = _delta(data, delta, reader)
            self.keep(made, kind, data)
        return kind, data


def entries(
    pack: memoryview, fmt: str = gitobj.SHA1, *, limit: int, kept: int | None = None
) -> Iterator[tuple[str, str, bytes]]:
    """`(sha, kind, content)` of every object of a pack `PackCheck` accepted, in its order (module docstring);
    `WireInvalid` for a malformed one. `kept`: how many bytes stay unpacked for later deltas (`BASES_BYTES`)."""
    trailer = PACK_TRAILERS[fmt]
    end = len(pack) - trailer
    reader = _Pack(pack, limit, end)
    found = _Bases(_Pack(pack, AGAIN * limit, end), trailer, BASES_BYTES if kept is None else kept)
    count = int.from_bytes(bytes(pack[8:12]), "big")
    if count > OBJECTS_MAX:
        raise WireInvalid("the pack has too many objects")
    for _ in range(count):
        start = reader.at
        kind, size = reader.head()
        base = found.base(reader, start, kind)
        data = reader.inflate(size)
        if base is not None:
            kind, before = found.at(base)
            data = _delta(before, data, reader)
        name = KINDS[kind]
        sha = gitobj.object_sha(name, data, fmt)
        found.keep(start, kind, data)
        found.places[sha] = start
        yield sha, name, data
    if reader.at != end:
        raise WireInvalid("data after the last object")


def unframed(answer: BinaryIO, target: BinaryIO, fmt: str = gitobj.SHA1) -> int:
    """Write the pack of the fetch answer `answer` to `target`, checked (`Answer`); the number of its objects."""
    reader = Answer(target.write, fmt)
    while chunk := answer.read(CHUNK):
        reader.feed(chunk)
    reader.close()
    return reader.pack.objects or 0


def mapped(path: Path) -> memoryview:
    """The pack in the file `path`, for `entries`; the file may be removed while it is read."""
    with path.open("rb") as source:
        return memoryview(mmap.mmap(source.fileno(), 0, access=mmap.ACCESS_READ))


def blobs(pack: bytes, fmt: str = gitobj.SHA1, *, limit: int) -> dict[str, bytes]:
    """The blobs of a pack `PackCheck` accepted, by ID (module docstring); `WireInvalid` for a malformed one."""
    return {sha: data for sha, kind, data in entries(memoryview(pack), fmt, limit=limit) if kind == "blob"}
