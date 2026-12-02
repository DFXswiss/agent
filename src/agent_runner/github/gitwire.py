"""Git's wire format for `github.bundle` (HOT-58): a fetch over Git's smart HTTP protocol, version 2, read as an
untrusted stream and written as a Git bundle, without the `git` binary and without parsing a single object.

`fetch_request(wants)` is the body of `POST <web>/<owner>/<name>.git/git-upload-pack` (header `Git-Protocol:
version=2`): `command=fetch`, `object-format=sha1`, a delimiter, `ofs-delta`, `no-progress`, one `want <sha>` per
commit and `done` - the server answers with the whole history of the wanted commits as one pack, no negotiation.

`Answer` reads the response piece by piece (`feed(chunk)`, then `close()`). It accepts exactly what a v2 fetch answer
with `done` is: optional sections before `packfile` (`acknowledgments`, `shallow-info`, `wanted-refs`,
`packfile-uris` - their lines are skipped, a delimiter ends each), then `packfile` and side-band packets: band 1 is
pack data (handed to `write`), band 2 progress (ignored), band 3 a fatal error (`FetchRefused`); a flush packet ends
it. An `ERR` line is a refusal of the server too (for example a commit it does not serve: `not our ref`). Everything
else - a length that is no lower-case hex, shorter than 4 or longer than `MAX_PKT`, data after the end, an answer that
ends early or has no pack - is `WireInvalid`. The pack data is checked on the way (`PackCheck`): it starts with
`PACK`, version 2 or 3, and ends with the SHA-1 of everything before it. The object count is reported, the objects are
not read: `git clone` in the work VM indexes the pack and checks every object id itself.

`bundle_header(refs)` is the head of a v2 bundle (`# v2 git bundle`, one `<sha> <ref>` line per ref, an empty line);
the pack follows it unchanged. A bundle without prerequisites is a complete repository: `git clone x.bundle` makes a
working tree with the modes of the commit (executable bits included).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Sequence

MAX_PKT = 65520
"""The longest pkt-line Git sends (`LARGE_PACKET_MAX`)."""
SECTIONS = frozenset({b"acknowledgments", b"shallow-info", b"wanted-refs", b"packfile-uris"})
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
REF_RE = re.compile(r"^(HEAD|refs/heads/[A-Za-z0-9._/-]{1,200})$")
PACK_TRAILER = 20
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
    """The body of a v2 fetch of `wants` (full SHAs) with their whole history (module docstring)."""
    if not wants or any(SHA_RE.fullmatch(want) is None for want in wants):
        raise ValueError("wants must be full lower-case SHAs")
    lines = [pkt(b"command=fetch\n"), pkt(b"object-format=sha1\n"), DELIM, pkt(b"ofs-delta\n"), pkt(b"no-progress\n")]
    lines += [pkt(f"want {want}\n".encode()) for want in dict.fromkeys(wants)]
    return b"".join([*lines, pkt(b"done\n"), FLUSH])


def bundle_header(refs: Sequence[tuple[str, str]]) -> bytes:
    """The head of a v2 bundle naming `refs` (`(sha, name)`, at least one)."""
    if not refs:
        raise ValueError("a bundle names at least one ref")
    for sha, name in refs:
        if SHA_RE.fullmatch(sha) is None or REF_RE.fullmatch(name) is None:
            raise ValueError("invalid bundle ref")
    return b"# v2 git bundle\n" + b"".join(f"{sha} {name}\n".encode() for sha, name in refs) + b"\n"


def _printable(raw: bytes) -> str:
    text = raw.decode("ascii", "replace").strip()
    return "".join(char if " " <= char <= "~" else "?" for char in text)[:200] or "refused"


class PackCheck:
    """The checks of the pack data passed through it (module docstring); `write` gets every byte unchanged."""

    def __init__(self, write: Callable[[bytes], object]) -> None:
        self._write = write
        self._digest = hashlib.sha1(usedforsecurity=False)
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
        self._digest.update(joined[:-PACK_TRAILER])
        self._tail = joined[-PACK_TRAILER:]

    def close(self) -> None:
        if self.objects is None or len(self._tail) != PACK_TRAILER or self._digest.digest() != self._tail:
            raise WireInvalid("the pack is incomplete or its checksum does not match")


class Answer:
    """A v2 fetch answer read piece by piece (module docstring)."""

    def __init__(self, write: Callable[[bytes], object]) -> None:
        self.pack = PackCheck(write)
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
