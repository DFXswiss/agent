"""Git's wire format for `github.bundle` (HOT-58): a fetch over Git's smart HTTP protocol, version 2, read as an
untrusted stream and written as a Git bundle, without the `git` binary and without parsing a single object.

`fetch_request(wants)` is the body of `POST <web>/<owner>/<name>.git/git-upload-pack` (header `Git-Protocol:
version=2`): `command=fetch`, `object-format=<format>`, a delimiter, `ofs-delta`, `no-progress`, one `want <sha>` per
commit and `done` - the server answers with the whole history of the wanted commits as one pack, no negotiation. The
format is the one of the wanted IDs (`gitobj.object_format`: `sha1` for 40 hex digits, `sha256` for 64; all wants of
one request have one format), as git names it: a server refuses a request whose format is not the repository's.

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

`blobs(pack, fmt, limit=)` reads the contents of a small pack of blobs (`objects.fetch`, which names single blobs as
its wants): every object is unpacked within `limit` bytes over all of them, a delta (against an earlier object of the
same pack, by offset or by ID) is applied, and each blob is returned under the ID its content has, so a content GitHub
sent under another name is never taken for the wanted one.
"""

from __future__ import annotations

import re
import zlib
from collections.abc import Callable, Sequence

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


def fetch_request(wants: Sequence[str]) -> bytes:
    """The body of a v2 fetch of `wants` (full SHAs of one object format) with their whole history (module
    docstring)."""
    if not wants or any(SHA_RE.fullmatch(want) is None for want in wants):
        raise ValueError("wants must be full lower-case SHAs")
    formats = {gitobj.object_format(want) for want in wants}
    if len(formats) != 1:
        raise ValueError("wants must have one object format")
    named = pkt(f"object-format={formats.pop()}\n".encode())
    lines = [pkt(b"command=fetch\n"), named, DELIM, pkt(b"ofs-delta\n"), pkt(b"no-progress\n")]
    lines += [pkt(f"want {want}\n".encode()) for want in dict.fromkeys(wants)]
    return b"".join([*lines, pkt(b"done\n"), FLUSH])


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


def _printable(raw: bytes) -> str:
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
            raise FetchRefused(_printable(data[4:]))
        if self._state == "packfile":
            band, payload = data[:1], data[1:]
            if band == b"\x01":
                self.pack.feed(payload)
            elif band == b"\x03":
                raise FetchRefused(_printable(payload))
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
BLOB, OFS_DELTA, REF_DELTA = 3, 6, 7
"""The type codes of a pack's entries `blobs` reads; 1 (commit), 2 (tree) and 4 (tag) are passed over."""


class _Pack:
    """A cursor over the complete, checked pack `data` (`PackCheck`); every read beyond its end is `WireInvalid`."""

    def __init__(self, data: bytes, limit: int) -> None:
        self.data = memoryview(data)
        self.at = 12
        self.left = limit

    def byte(self) -> int:
        if self.at >= len(self.data):
            raise WireInvalid("the pack ends inside an object")
        self.at += 1
        return self.data[self.at - 1]

    def head(self) -> tuple[int, int]:
        """The type and the unpacked size of the next entry."""
        found = self.byte()
        kind, size, shift = (found >> 4) & 7, found & 15, 4
        while found & 0x80:
            found = self.byte()
            size |= (found & 0x7F) << shift
            shift += 7
        return kind, size

    def offset(self) -> int:
        """The distance of an `OFS_DELTA` entry to its base."""
        found = self.byte()
        value = found & 0x7F
        while found & 0x80:
            found = self.byte()
            value = ((value + 1) << 7) | (found & 0x7F)
        return value

    def oid(self, length: int) -> str:
        return bytes(self.byte() for _ in range(length)).hex()

    def take(self, size: int) -> None:
        """Count `size` unpacked bytes against the limit, before they are made."""
        self.left -= size
        if self.left < 0:
            raise WireInvalid("the objects of the pack are too large")

    def inflate(self, size: int) -> bytes:
        self.take(size)
        engine, out = zlib.decompressobj(), bytearray()
        while not engine.eof:
            piece = self.data[self.at : self.at + PIECE]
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
            value |= (found & 0x7F) << shift
            shift += 7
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


def blobs(pack: bytes, fmt: str = gitobj.SHA1, *, limit: int) -> dict[str, bytes]:
    """The blobs of a pack `PackCheck` accepted, by ID (module docstring); `WireInvalid` for a malformed one."""
    reader = _Pack(pack[: -PACK_TRAILERS[fmt]], limit)
    contents: dict[int, tuple[int, bytes]] = {}
    places: dict[str, int] = {}
    for _ in range(int.from_bytes(pack[8:12], "big")):
        start = reader.at
        kind, size = reader.head()
        base: int | None = None
        if kind == OFS_DELTA:
            base = start - reader.offset()
        elif kind == REF_DELTA:
            base = places.get(reader.oid(PACK_TRAILERS[fmt]), -1)
        data = reader.inflate(size)
        if base is not None:
            if base not in contents:
                raise WireInvalid("a delta without its base")
            kind, before = contents[base]
            data = _delta(before, data, reader)
        contents[start] = (kind, data)
        if kind == BLOB:
            places[gitobj.blob_sha(data, fmt)] = start
    if reader.at != len(reader.data):
        raise WireInvalid("data after the last object")
    return {sha: contents[start][1] for sha, start in places.items()}
